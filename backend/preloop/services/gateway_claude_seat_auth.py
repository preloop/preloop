"""Claude seat tokens on the Anthropic gateway (org managed settings delivery).

A Claude Team or Enterprise admin can set ``env.ANTHROPIC_BASE_URL`` in the
organization's managed settings on claude.ai. Every seat's Claude Code then
calls Preloop's ``/anthropic/v1`` routes with its own subscription OAuth
access token as the bearer (``sk-ant-oat...``, beta ``oauth-2025-04-20``)
and no Preloop key. Unlike a user-level ``ANTHROPIC_BASE_URL``, the managed
one does not stop Claude Code from fetching the org's managed settings, so
the org policy keeps applying.

This module turns such a bearer into a gateway identity:

1. Only bearers with the seat-token prefix are considered, and only when
   some account has an enabled :class:`ClaudeOrgConnection`; otherwise the
   caller falls through to the existing key checks unchanged.
2. The token is resolved with Anthropic's OAuth profile endpoint, the same
   call Claude Code makes, which names the seat's account and organization.
   Results are cached by a digest of the token (never the token itself).
3. The organization must be connected to a Preloop account; the binding key
   of that connection supplies the account, models and budgets, and the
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
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Optional

import httpx

from preloop.services.model_gateway_errors import ModelGatewayAPIError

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
    """Return a keyed digest used as cache key and log fingerprint.

    HMAC-SHA256 under a random per-process key: the cache and logs never hold
    the token, and a digest cannot be checked against a guessed token
    offline.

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
        try:
            profile = self._fetcher(token)
        except SeatTokenRejectedError as exc:
            self._store(key, now + NEGATIVE_TTL_SECONDS, str(exc))
            raise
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
    """401 for a rejected seat token; ``reason`` is logged, never returned.

    Args:
        reason: Internal reason code.

    Returns:
        The error to raise.
    """
    messages = {
        "org_not_connected": (
            "This Claude organization is not connected to Preloop. An admin "
            "can connect it under Settings > Claude organization."
        ),
        "email_domain_not_allowed": (
            "This Claude account's email domain is not allowed for this "
            "Claude organization connection"
        ),
        "member_inactive": "This Preloop member is deactivated",
    }
    return ModelGatewayAPIError(
        provider="anthropic",
        status_code=401,
        message=messages.get(reason, "Invalid authentication credentials"),
        origin="gateway",
    )


async def authenticate_seat_bearer(
    token: str,
    db: Any,
    *,
    cache: Optional[SeatProfileCache] = None,
) -> Optional[Any]:
    """Authenticate a Claude seat token, or return ``None`` when not one.

    ``None`` means "not a seat token, or no Claude organization is connected
    anywhere"; the caller keeps its existing checks. Once the token is looked
    up, every failure raises.

    Args:
        token: The bearer from the request.
        db: Request database session.
        cache: Profile cache; the process default when omitted.

    Returns:
        A ``ModelGatewayAuthContext`` for the binding key with the gateway
        subject and the seat token attached, or ``None``.

    Raises:
        ModelGatewayAPIError: 401 for a rejected seat, 503 when Anthropic
            could not be asked.
    """
    if not looks_like_seat_token(token):
        return None
    if len(token) > MAX_SEAT_TOKEN_BYTES:
        return None

    from preloop.api.loop_safety import run_db_off_loop

    if not await run_db_off_loop(lambda: _any_enabled(db)):
        return None

    cache = cache or default_profile_cache
    fingerprint = token_digest(token)[:12]
    try:
        profile = await run_db_off_loop(lambda: cache.resolve(token))
    except SeatTokenRejectedError as exc:
        _log_rejection(fingerprint, str(exc))
        raise seat_auth_error(str(exc)) from None

    connection = await run_db_off_loop(
        lambda: _load_connection(db, profile.organization_uuid)
    )
    if connection is None or not connection["enabled"]:
        _log_rejection(fingerprint, "org_not_connected")
        raise seat_auth_error("org_not_connected")
    domains = connection["allowed_email_domains"]
    if domains and profile.email.rpartition("@")[2] not in domains:
        _log_rejection(fingerprint, "email_domain_not_allowed")
        raise seat_auth_error("email_domain_not_allowed")
    return await _build_context(token, profile, connection, db)


def _log_rejection(fingerprint: str, reason: str) -> None:
    logger.info("Rejected Claude seat token (fp=%s reason=%s)", fingerprint, reason)


def _any_enabled(db: Any) -> bool:
    from sqlalchemy.orm import Session

    from preloop.models.crud import crud_claude_org_connection
    from preloop.models.db.gateway_session import release_gateway_session

    with Session(bind=db.get_bind(), expire_on_commit=False) as session:
        found = crud_claude_org_connection.any_enabled(session)
        release_gateway_session(session)
        return found


def _load_connection(db: Any, org_uuid: str) -> Optional[dict[str, Any]]:
    from sqlalchemy.orm import Session

    from preloop.models.crud import crud_claude_org_connection
    from preloop.models.db.gateway_session import release_gateway_session

    with Session(bind=db.get_bind(), expire_on_commit=False) as session:
        row = crud_claude_org_connection.get_by_org_uuid(
            session, claude_organization_uuid=org_uuid
        )
        result = (
            None
            if row is None
            else {
                "id": row.id,
                "account_id": row.account_id,
                "api_key_id": row.api_key_id,
                "enabled": bool(row.enabled),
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
        raise ModelGatewayAPIError(
            provider="anthropic",
            status_code=401,
            message="This Preloop member is deactivated",
            origin="gateway",
        )
