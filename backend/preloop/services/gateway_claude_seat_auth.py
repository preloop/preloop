"""Claude seat tokens on the Anthropic gateway (org managed settings delivery).

A Claude Team or Enterprise admin can set ``env.ANTHROPIC_BASE_URL`` in the
organization's managed settings on claude.ai. Every seat's Claude Code then
calls Preloop's ``/anthropic/v1`` routes with its own subscription OAuth
access token as the bearer (``sk-ant-oat...``, beta ``oauth-2025-04-20``)
and no Preloop key. Claude Code reports the effective policy sources in
``/status`` and the fetch outcome in ``claude doctor``.

This module turns such a bearer into a gateway identity:

1. Only bearers with the seat-token prefix are considered, and only when
   some account has an enabled :class:`ClaudeOrgConnection`; otherwise the
   caller falls through to the existing key checks unchanged.
2. The token is resolved with Anthropic's OAuth profile endpoint, the same
   call Claude Code makes, which names the seat's account and organization.
   Results are cached by a digest of the token (never the token itself).
3. The organization must be connected to a Preloop account; the binding key
   of that connection supplies the account and governance, and the
   seat's email becomes the gateway subject (linked to a Preloop member with
   the same email).
4. The seat token rides on the auth context so the Anthropic passthrough
   forwards it upstream. Traffic stays on the seat's own subscription.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Optional, TYPE_CHECKING

import httpx

from preloop.services.model_gateway_errors import ModelGatewayAPIError

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from preloop.services.model_gateway_auth import ModelGatewayAuthContext
    from preloop.services.gateway_upstream_identity import GatewaySubjectRef

logger = logging.getLogger(__name__)

#: Value of ``ModelGatewayAuthContext.auth_method`` for a seat token.
AUTH_METHOD_CLAUDE_SEAT = "claude_seat"

#: Prefix of a Claude subscription OAuth access token.
SEAT_TOKEN_PREFIX = "sk-ant-oat"

#: Anthropic's OAuth profile endpoint (what Claude Code calls for ``/status``).
PROFILE_URL = "https://api.anthropic.com/api/oauth/profile"
OAUTH_BETA = "oauth-2025-04-20"

#: No real access token is anywhere near this long; refuse to hash or relay.
MAX_SEAT_TOKEN_BYTES = 4096

POSITIVE_TTL_SECONDS = 300.0
NEGATIVE_TTL_SECONDS = 60.0
CACHE_MAX_ENTRIES = 4096
PROFILE_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class SeatProfile:
    """Who a seat token belongs to, per Anthropic's profile endpoint.

    Attributes:
        account_uuid: The Claude account UUID (stable per person).
        email: The account email, lowercased; may be empty.
        organization_uuid: The Claude organization UUID, lowercased.
    """

    account_uuid: str
    email: str
    organization_uuid: str


class SeatTokenRejectedError(Exception):
    """Anthropic did not accept the seat token, or it named no organization."""


ProfileFetcher = Callable[[str], SeatProfile]

#: Header the managed settings make every seat send (via
#: ``ANTHROPIC_CUSTOM_HEADERS``); its value names and signs one connection.
CONNECTION_HEADER = "x-preloop-claude-org"

#: Upper bound on Anthropic profile lookups running at once in a process.
MAX_CONCURRENT_LOOKUPS = 8
_lookup_slots = threading.BoundedSemaphore(MAX_CONCURRENT_LOOKUPS)


def _connection_signature(connection_id: uuid.UUID) -> str:
    from preloop.config import settings

    message = f"claude-org-connection:{connection_id}".encode("utf-8")
    return hmac.new(
        settings.security.secret_key.encode("utf-8"), message, hashlib.sha256
    ).hexdigest()


def connection_header_value(connection_id: uuid.UUID) -> str:
    """Return the header value that names and signs one connection.

    Derived from the server secret, so it is not stored and can be shown to
    the account admin again; deleting the connection retires it.

    Args:
        connection_id: The connection id.

    Returns:
        ``<connection id>.<signature>``.
    """
    return f"{connection_id}.{_connection_signature(connection_id)}"


def parse_connection_header(value: str) -> Optional[uuid.UUID]:
    """Return the connection id a header value signs, or ``None``.

    Args:
        value: The header value from the request.

    Returns:
        The connection id when the signature matches.
    """
    raw_id, _, signature = value.strip().partition(".")
    try:
        connection_id = uuid.UUID(raw_id)
    except ValueError:
        return None
    expected = _connection_signature(connection_id)
    # compare_digest raises on non-ASCII str; headers may carry latin-1 text.
    if not signature.isascii() or not hmac.compare_digest(signature, expected):
        return None
    return connection_id


def looks_like_seat_token(token: str) -> bool:
    """Whether ``token`` has the Claude subscription OAuth token prefix.

    Args:
        token: The bearer from the request.

    Returns:
        ``True`` for a token that may be a Claude seat token.
    """
    return token.startswith(SEAT_TOKEN_PREFIX)


#: Per-process key for :func:`token_digest`. The cache lives in one process,
#: so a digest never needs to match across processes or restarts.
_DIGEST_KEY = secrets.token_bytes(32)


def token_digest(token: str) -> str:
    """Return a keyed digest used as a cache key.

    HMAC-SHA256 under a random per-process key keeps the token out of the
    cache and prevents checking a guessed token against its digest offline.

    Args:
        token: The seat token.

    Returns:
        Hex digest of the token.
    """
    # codeql[py/weak-sensitive-data-hashing] Ephemeral keyed cache id, not password storage
    return hmac.new(_DIGEST_KEY, token.encode("utf-8"), hashlib.sha256).hexdigest()


def parse_profile(payload: Any) -> SeatProfile:
    """Extract the seat identity from a profile response body.

    Args:
        payload: Decoded JSON body of ``GET /api/oauth/profile``.

    Returns:
        The parsed profile.

    Raises:
        SeatTokenRejectedError: The body names no account or organization.
    """
    if not isinstance(payload, dict):
        raise SeatTokenRejectedError("profile_malformed")
    account = payload.get("account")
    organization = payload.get("organization")
    if not isinstance(account, dict) or not isinstance(organization, dict):
        raise SeatTokenRejectedError("no_organization")
    account_uuid = account.get("uuid")
    org_uuid = organization.get("uuid")
    if not isinstance(account_uuid, str) or not account_uuid:
        raise SeatTokenRejectedError("profile_malformed")
    if not isinstance(org_uuid, str) or not org_uuid:
        raise SeatTokenRejectedError("no_organization")
    email = account.get("email") or account.get("email_address") or ""
    return SeatProfile(
        account_uuid=account_uuid,
        email=str(email).strip().lower(),
        organization_uuid=org_uuid.strip().lower(),
    )


def fetch_profile(token: str) -> SeatProfile:
    """Ask Anthropic who ``token`` belongs to.

    Args:
        token: The seat token.

    Returns:
        The seat's profile.

    Raises:
        SeatTokenRejectedError: Anthropic answered 401 or 403.
        ModelGatewayAPIError: 503 when Anthropic could not be asked.
    """
    try:
        response = httpx.get(
            PROFILE_URL,
            headers={
                "authorization": f"Bearer {token}",
                "anthropic-beta": OAUTH_BETA,
                "accept": "application/json",
            },
            timeout=PROFILE_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        raise _unavailable() from exc
    if response.status_code in (401, 403):
        raise SeatTokenRejectedError("token_rejected_upstream")
    if response.status_code >= 400:
        raise _unavailable()
    try:
        body = response.json()
    except ValueError as exc:
        raise _unavailable() from exc
    return parse_profile(body)


def _unavailable() -> ModelGatewayAPIError:
    return ModelGatewayAPIError(
        provider="anthropic",
        status_code=503,
        message="Could not verify the Claude seat with Anthropic; retry shortly",
        origin="gateway",
    )


class SeatProfileCache:
    """Small TTL cache of token digest to profile or rejection reason."""

    def __init__(
        self,
        fetcher: ProfileFetcher = fetch_profile,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_entries: int = CACHE_MAX_ENTRIES,
    ) -> None:
        """Create a cache.

        Args:
            fetcher: Resolves a token to a profile.
            clock: Monotonic clock, injectable for tests.
            max_entries: Oldest entries are evicted beyond this size.
        """
        self._fetcher = fetcher
        self._clock = clock
        self._max_entries = max_entries
        self._entries: OrderedDict[str, tuple[float, SeatProfile | str]] = OrderedDict()
        self._lock = threading.Lock()

    def resolve(self, token: str) -> SeatProfile:
        """Return the profile for ``token``, fetching on a miss.

        Args:
            token: The seat token.

        Returns:
            The seat's profile.

        Raises:
            SeatTokenRejectedError: Rejected now or within the negative TTL.
            ModelGatewayAPIError: 503 when Anthropic could not be asked
                (not cached).
        """
        key = token_digest(token)
        now = self._clock()
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and entry[0] > now:
                value = entry[1]
                if isinstance(value, str):
                    raise SeatTokenRejectedError(value)
                return value
        if not _lookup_slots.acquire(blocking=False):
            raise ModelGatewayAPIError(
                provider="anthropic",
                status_code=503,
                message="Too many Claude seat checks in flight; retry shortly",
                origin="gateway",
            )
        try:
            profile = self._fetcher(token)
        except SeatTokenRejectedError as exc:
            _lookup_slots.release()
            self._store(key, now + NEGATIVE_TTL_SECONDS, str(exc))
            raise
        except BaseException:
            _lookup_slots.release()
            raise
        _lookup_slots.release()
        self._store(key, now + POSITIVE_TTL_SECONDS, profile)
        return profile

    def _store(self, key: str, expires: float, value: SeatProfile | str) -> None:
        with self._lock:
            self._entries[key] = (expires, value)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        """Drop every entry."""
        with self._lock:
            self._entries.clear()


default_profile_cache = SeatProfileCache()


def seat_auth_error(reason: str) -> ModelGatewayAPIError:
    """401 for a rejected seat token with an error code for audit.

    Args:
        reason: Internal reason code.

    Returns:
        The error to raise.
    """
    messages = {
        "org_disabled": (
            "This Claude organization is not connected to Preloop. An admin "
            "can enable it under Settings > Claude organization."
        ),
        "org_not_connected": (
            "This Claude organization is not connected to Preloop. An admin "
            "can connect it under Settings > Claude organization."
        ),
        "email_domain_not_allowed": (
            "This Claude account's email domain is not allowed for this "
            "Claude organization connection"
        ),
        "member_inactive": "This Preloop member is deactivated",
        "org_mismatch": (
            "This Claude account belongs to a different Claude organization "
            "than the one these managed settings connect"
        ),
    }
    return ModelGatewayAPIError(
        provider="anthropic",
        status_code=401,
        message=messages.get(reason, "Invalid authentication credentials"),
        code=reason,
        origin="gateway",
    )


def audit_seat_rejection(
    db: Session,
    *,
    account_id: uuid.UUID,
    api_key_id: uuid.UUID,
    endpoint: str,
    error: ModelGatewayAPIError,
    subject: GatewaySubjectRef | None = None,
) -> None:
    """Audit a refusal before any usage row exists."""
    from sqlalchemy.orm import Session

    from preloop.services.model_allowlist import MODEL_NOT_ALLOWED_ERROR_CODE
    from preloop.services.model_gateway_denials import is_budget_denial
    from preloop.utils.audit import log_model_gateway_request
    from preloop.utils.jsonb_sanitize import sanitize_string
    from preloop.utils.secret_scrubbing import scrub_secrets

    try:
        denied = is_budget_denial(error) or error.code == MODEL_NOT_ALLOWED_ERROR_CODE
        with Session(bind=db.get_bind()) as session:
            log_model_gateway_request(
                session,
                account_id=account_id,
                user_id=subject.linked_user_id if subject else None,
                api_usage_id=None,
                endpoint=endpoint,
                endpoint_kind=None,
                status_code=error.status_code,
                outcome="budget_denied" if denied else "failed",
                requested_model=None,
                model_alias=None,
                provider_name="anthropic",
                gateway_provider="anthropic",
                auth_subject_type=AUTH_METHOD_CLAUDE_SEAT,
                api_key_id=str(api_key_id),
                error_detail=sanitize_string(
                    scrub_secrets(error.message) or "", max_chars=512
                ),
                error_type=error.code or error.error_type,
                gateway_subject=(
                    {
                        "id": str(subject.id),
                        "email": subject.email,
                        "external_subject": subject.external_subject,
                        "api_key_id": str(subject.api_key_id),
                    }
                    if subject
                    else None
                ),
            )
    except Exception as exc:
        logger.warning("Could not audit a Claude seat refusal: %s", type(exc).__name__)


async def authenticate_seat_bearer(
    token: str,
    db: Session,
    connection_header: Optional[str],
    *,
    endpoint: str = "/anthropic/v1/messages",
    cache: Optional[SeatProfileCache] = None,
    session_id: Optional[str] = None,
) -> Optional[ModelGatewayAuthContext]:
    """Authenticate a Claude seat token, or return ``None`` when not one.

    A seat is only considered when the request also carries
    :data:`CONNECTION_HEADER` with a valid value for an existing connection.
    The value is pushed to seats through the organization's managed settings,
    which only that organization's Claude admins can edit. So the header both
    proves who connected the organization and keeps unauthenticated callers
    from triggering any lookup at Anthropic.

    Args:
        token: The bearer from the request.
        db: Request database session.
        connection_header: Value of :data:`CONNECTION_HEADER`, if sent.
        endpoint: Request path for the audit timeline.
        cache: Profile cache; the process default when omitted.
        session_id: ``X-Claude-Code-Session-Id`` of the request; verifies or
            rejects a plugin-claimed device with that session (#2864).

    Returns:
        A ``ModelGatewayAuthContext`` for the binding key with the gateway
        subject and the seat token attached, or ``None`` when the request is
        not a seat request (no header or not a seat token).

    Raises:
        ModelGatewayAPIError: 401 for a rejected seat, 503 when Anthropic
            could not be asked or too many lookups are in flight.
    """
    if not connection_header or not looks_like_seat_token(token):
        return None
    connection_id = parse_connection_header(connection_header)
    if connection_id is None:
        raise seat_auth_error("connection_header_invalid")

    from preloop.api.loop_safety import run_db_off_loop

    connection = await run_db_off_loop(lambda: _load_connection(db, connection_id))
    if connection is None:
        raise seat_auth_error("org_not_connected")

    try:
        if not connection["enabled"]:
            raise seat_auth_error("org_disabled")
        if len(token) > MAX_SEAT_TOKEN_BYTES:
            raise seat_auth_error("token_too_large")
        profile_cache = cache or default_profile_cache
        try:
            profile = await run_db_off_loop(lambda: profile_cache.resolve(token))
        except SeatTokenRejectedError as exc:
            raise seat_auth_error(str(exc)) from None
        if profile.organization_uuid != connection["claude_organization_uuid"]:
            raise seat_auth_error("org_mismatch")
        domains = connection["allowed_email_domains"]
        if domains and profile.email.rpartition("@")[2] not in domains:
            raise seat_auth_error("email_domain_not_allowed")
        context = await _build_context(token, profile, connection, db)
        if session_id:
            await run_db_off_loop(
                lambda: _verify_device_session(
                    db, connection["id"], session_id, profile.email
                )
            )
        return context
    except ModelGatewayAPIError as exc:
        await run_db_off_loop(
            lambda: audit_seat_rejection(
                db,
                account_id=connection["account_id"],
                api_key_id=connection["api_key_id"],
                endpoint=endpoint,
                error=exc,
            )
        )
        raise


def _verify_device_session(
    db: Any, connection_id: uuid.UUID, session_id: str, email: Optional[str]
) -> None:
    """Verify or reject the plugin-claimed device of this Claude Code session.

    Runs in its own short session so the request's session stays untouched.
    A failure here is logged and never fails the model request.
    """
    from sqlalchemy.orm import Session

    from preloop.models.db.gateway_session import release_gateway_session
    from preloop.services.claude_org_devices import verify_from_gateway

    try:
        with Session(bind=db.get_bind(), expire_on_commit=False) as session:
            try:
                verify_from_gateway(
                    session,
                    connection_id=connection_id,
                    session_id=session_id,
                    email=email,
                )
            finally:
                release_gateway_session(session)
    except Exception as exc:
        logger.warning(
            "Could not check a Claude org device session: %s", type(exc).__name__
        )


def _load_connection(db: Any, connection_id: uuid.UUID) -> Optional[dict[str, Any]]:
    from sqlalchemy.orm import Session

    from preloop.models.crud import crud_claude_org_connection
    from preloop.models.db.gateway_session import release_gateway_session

    with Session(bind=db.get_bind(), expire_on_commit=False) as session:
        row = crud_claude_org_connection.get(session, id=connection_id)
        result = (
            None
            if row is None
            else {
                "id": row.id,
                "account_id": row.account_id,
                "api_key_id": row.api_key_id,
                "claude_organization_uuid": row.claude_organization_uuid.lower(),
                "enabled": bool(row.enabled),
                "auto_invite": bool(row.auto_invite),
                "allowed_email_domains": [
                    str(d).lower() for d in (row.allowed_email_domains or [])
                ],
            }
        )
        release_gateway_session(session)
        return result


async def _build_context(
    token: str, profile: SeatProfile, connection: dict[str, Any], db: Any
) -> Any:
    """Binding key context plus the subject and the seat token."""
    from sqlalchemy.orm import Session

    from preloop.api.loop_safety import run_db_off_loop
    from preloop.models.db.gateway_session import release_gateway_session
    from preloop.services.gateway_idp_auth import binding_key_context
    from preloop.services.gateway_upstream_identity import attach_gateway_subject

    def load_base() -> Any:
        provider = _BindingRef(
            account_id=connection["account_id"], api_key_id=connection["api_key_id"]
        )
        with Session(bind=db.get_bind(), expire_on_commit=False) as session:
            context = binding_key_context(session, provider)  # type: ignore[arg-type]
            snapshot = context.snapshot() if context is not None else None
            release_gateway_session(session)
            return snapshot

    base = await run_db_off_loop(load_base)
    if base is None:
        raise seat_auth_error("binding_key_invalid")

    def after_resolve(session: Any, subject: Any, created: bool) -> None:
        _check_linked_member(session, subject)
        if (
            connection.get("auto_invite")
            and subject.email
            and subject.linked_user_id is None
        ):
            from preloop.models.crud import crud_claude_org_connection
            from preloop.services.claude_seat_invitations import maybe_invite

            row = crud_claude_org_connection.get(session, id=connection["id"])
            if row:
                maybe_invite(session, row, subject.email)

    return await attach_gateway_subject(
        base,
        db,
        external_subject=f"claude:{profile.account_uuid}",
        email=profile.email or None,
        trusted_upstream=False,
        after_resolve=after_resolve,
        auth_method=AUTH_METHOD_CLAUDE_SEAT,
        claude_org_connection_id=connection["id"],
        seat_oauth_token=token,
    )


@dataclass(frozen=True)
class _BindingRef:
    """The two fields ``binding_key_context`` reads from a provider."""

    account_id: Any
    api_key_id: Any


def _check_linked_member(session: Any, subject: Any) -> None:
    """A subject linked to a deactivated member is refused."""
    if subject.linked_user_id is None:
        return
    from preloop.models.crud import crud_user

    user = crud_user.get(session, id=str(subject.linked_user_id))
    if user is not None and not user.is_active:
        raise seat_auth_error("member_inactive")
