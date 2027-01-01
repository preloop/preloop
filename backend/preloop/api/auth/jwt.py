"""Authentication for the API, including JWT tokens and API keys."""

import hashlib
import logging
import os
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Dict, List, Optional

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from jwt import PyJWTError
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as SQLAlchemyPoolTimeout
from sqlalchemy.orm import Session

from preloop.api.auth.approval_credentials import (
    is_decision_route,
    require_decision_key_scope,
    session_digest,
)
from preloop.api.auth.key_scopes import (
    enforce_api_key_route_scope,
    enforce_runtime_api_key_scope,
)

# Configuration
from preloop.api.traffic_attribution import attribute_api_key, attribute_principal
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_api_key,
    crud_refused_credential,
    crud_flow_execution,
    crud_managed_agent,
    crud_runtime_session,
    crud_user,
)
from preloop.models.db.session import get_db_session
from preloop.plugins import account_hooks
from preloop.models.models.managed_agent import ManagedAgent
from preloop.models.crud.managed_agent_auth import ManagedAgentPrincipal
from preloop.models.models.runtime_session import RuntimeSession
from preloop.models.models.user import User
from preloop.schemas.auth import TokenData
from preloop.services.authentication_policy import (
    authentication_claims,
    authorize_authentication,
)

SECRET_KEY: str = settings.security.secret_key
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "1440"))
# Refresh tokens rotate on every /refresh call (sliding window). Each rotation
# carries the original session start forward in the "sat" claim so the sliding
# window can be capped: an active user is never logged out inside
# MAX_SESSION_DAYS, and a stolen refresh token cannot be rotated forever.
REFRESH_TOKEN_EXPIRE_DAYS = int(os.getenv("REFRESH_TOKEN_EXPIRE_DAYS", "7"))
MAX_SESSION_DAYS = int(os.getenv("MAX_SESSION_DAYS", "30"))

# Hash with bcrypt directly. passlib 1.7.4 probes a wrap bug by hashing a
# secret longer than 72 bytes on first use; bcrypt 5.0.0 raises ValueError
# instead of wrapping, which would make every register/login fail.
_BCRYPT_MAX_PASSWORD_BYTES = 72

# OAuth2 for token authentication
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/token")
oauth2_scheme_optional = OAuth2PasswordBearer(
    tokenUrl="/api/v1/auth/token", auto_error=False
)

# Logger
logger = logging.getLogger(__name__)


def _token_log_fingerprint(token: str) -> str:
    """Return a non-reversible fingerprint for auth debug logs.

    Not used for password storage — only a truncated digest for correlating
    debug log lines without retaining the bearer token.
    """

    if not token:
        return "empty"
    # codeql[py/weak-sensitive-data-hashing] Log fingerprint only, not password storage
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class RuntimeBearerAuthContext:
    """Authenticated runtime bearer identity bound to a managed agent."""

    user: User | ManagedAgentPrincipal
    api_key: Any
    runtime_session: RuntimeSession
    managed_agent: ManagedAgent


def _runtime_session_id_from_api_key(api_key: Any) -> Optional[uuid.UUID]:
    """Return the runtime session UUID bound to an API key, if any."""
    context_data = (
        api_key.context_data if isinstance(api_key.context_data, dict) else {}
    )
    runtime_session_id = context_data.get("runtime_session_id")
    if not runtime_session_id:
        return None
    try:
        return uuid.UUID(str(runtime_session_id))
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid runtime session token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def _managed_agent_for_api_key(
    session: Any, api_key: Any, runtime_session: Optional[RuntimeSession] = None
) -> Optional[ManagedAgent]:
    """Resolve the managed agent linked to an API key, if any."""
    context_data = (
        api_key.context_data if isinstance(api_key.context_data, dict) else {}
    )
    managed_agent_id = context_data.get("managed_agent_id")
    if managed_agent_id:
        own = crud_managed_agent.get_for_account(
            session, account_id=api_key.account_id, agent_id=managed_agent_id
        )
        if own is not None:
            return own
        if context_data.get("shared_agent_owner_account_id"):
            from preloop.models.crud.resource_share import crud_resource_share

            return crud_resource_share.bound_agent(session, key=api_key)
        return None

    runtime_principal = (
        context_data.get("runtime_principal")
        if isinstance(context_data.get("runtime_principal"), dict)
        else {}
    )
    principal_type = runtime_principal.get("type")
    principal_id = runtime_principal.get("id")
    if runtime_session is not None:
        principal_type = runtime_session.runtime_principal_type or principal_type
        principal_id = runtime_session.runtime_principal_id or principal_id
    if not principal_type or not principal_id:
        return None
    return crud_managed_agent.get_by_source(
        session,
        account_id=api_key.account_id,
        session_source_type=principal_type,
        session_source_id=principal_id,
    )


def _reject_finished_flow_execution_key(
    session: Any, api_key: Any, *, allow_flush: bool = False
) -> None:
    """Reject a flow execution key once its execution has finished.

    The orchestrator revokes these keys when the run ends. This check keeps
    the binding server-side for the case where that revocation was missed
    (worker crash, failed commit): the key dies with its execution rather
    than with its expiry (sized to the flow's budget). Parked executions
    keep their key, since they resume. An execution that cannot be found is
    left to the callers' own provenance checks.
    """
    context_data = (
        api_key.context_data if isinstance(api_key.context_data, dict) else {}
    )
    execution_id = context_data.get("flow_execution_id")
    if not execution_id:
        return
    execution_status = crud_flow_execution.get_status(
        session, execution_id=execution_id, account_id=api_key.account_id
    )
    if execution_status is None:
        return
    if str(execution_status).upper() in crud_flow_execution.TERMINAL_EXECUTION_STATUSES:
        if allow_flush:
            ended = crud_flow_execution.get_end_time(
                session, execution_id=execution_id, account_id=api_key.account_id
            )
            if isinstance(ended, datetime):
                ended = ended.replace(tzinfo=UTC) if ended.tzinfo is None else ended
                if timedelta(0) <= datetime.now(UTC) - ended < timedelta(minutes=5):
                    return
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Flow execution has ended",
            headers={"WWW-Authenticate": "Bearer"},
        )


def _authenticate_with_api_key(session: Any, api_key: Any, **allowed: bool) -> Any:
    """Validate an API key, and count the attempt when the key was stopped.

    Args:
        session: Database session of the request.
        api_key: The presented key, or None when it is unknown.
        **allowed: The exceptions of :func:`_check_api_key`.

    Returns:
        The active owner of the key.

    Raises:
        HTTPException: When the key is refused.
    """
    try:
        return _check_api_key(session, api_key, **allowed)
    except HTTPException as exc:
        if api_key is not None:
            crud_refused_credential.record(
                session,
                api_key,
                detail=exc.detail,
                resolve_agent=lambda: _managed_agent_for_api_key(session, api_key),
            )
        raise


def _check_api_key(
    session: Any,
    api_key: Any,
    *,
    allow_stale_runtime_session: bool = False,
    allow_ended_runtime_session: bool = False,
    allow_restricted_runtime: bool = False,
    allow_tool_set_key: bool = False,
    allow_read_only_review: bool = False,
    allow_managed_agent: bool = False,
) -> User | ManagedAgentPrincipal:
    """Validate an API key and return its active owner.

    ``allow_stale_runtime_session`` is for DURABLE managed-agent credentials
    (Agent Control WebSocket, native-tool permission checks): they outlive
    runtime sessions by design, so a missing or ended session binding must
    not reject the credential — callers resolve/reopen the agent's identity
    session instead. ``allow_ended_runtime_session`` only skips the ended
    check, so a browser adapter can flush steps after the run; a missing
    session is still rejected. ``allow_read_only_review`` is an explicit
    inference-only capability exception; all account/runtime callers must
    retain its default denial.
    """
    from preloop.api.auth.key_scopes import is_read_only_review_api_key

    if (
        isinstance(getattr(api_key, "tool_set_id", None), uuid.UUID)
        and not allow_tool_set_key
    ):
        raise HTTPException(
            403,
            detail={
                "code": "tool_set_denied",
                "message": "Use the governed MCP endpoint with a tool-set key",
            },
        )
    if is_read_only_review_api_key(api_key) and not allow_read_only_review:
        raise HTTPException(
            403,
            detail={
                "code": "api_key_scope_denied",
                "message": "Review credentials cannot authenticate an account or runtime channel",
            },
        )
    if (
        api_key is not None
        and getattr(api_key, "requires_machine_authorization", False) is True
    ):
        if allow_restricted_runtime and api_key.credential_type == "restricted_runtime":
            from preloop.models.crud import crud_restricted_runtime

            try:
                user = crud_restricted_runtime.authorize(
                    session, account_id=api_key.account_id, api_key_id=api_key.id
                )
            except crud_restricted_runtime.RestrictedRuntimeDeniedError:
                raise HTTPException(
                    403, "restricted_runtime_credential_denied"
                ) from None
            # Transport identity only. The MCP invocation checks the immutable
            # resource and current authority again before any upstream dispatch.
            user._auth_api_key = api_key  # type: ignore[attr-defined]
            return user
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "ci_credential_denied",
                "message": "Machine authorization required",
            },
        )

    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not api_key.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API key is inactive",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if api_key.is_expired:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API key has expired",
            headers={"WWW-Authenticate": "Bearer"},
        )

    runtime_session_id = _runtime_session_id_from_api_key(api_key)
    runtime_session = None
    if runtime_session_id is not None:
        runtime_session = crud_runtime_session.get_for_key_authentication(
            session,
            account_id=api_key.account_id,
            runtime_session_id=runtime_session_id,
        )
        if runtime_session is None and not allow_stale_runtime_session:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid runtime session token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if (
            runtime_session is not None
            and runtime_session.ended_at is not None
            and not allow_stale_runtime_session
            and not allow_ended_runtime_session
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Runtime session has ended",
                headers={"WWW-Authenticate": "Bearer"},
            )

    context_data = (
        api_key.context_data if isinstance(api_key.context_data, dict) else {}
    )
    managed_agent = _managed_agent_for_api_key(
        session, api_key, runtime_session=runtime_session
    )
    if context_data.get("managed_agent_id"):
        if managed_agent is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Managed agent credential is invalid",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if managed_agent.lifecycle_state != "active":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Managed agent is not active",
                headers={"WWW-Authenticate": "Bearer"},
            )
    elif managed_agent is not None and managed_agent.lifecycle_state != "active":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Managed agent is not active",
            headers={"WWW-Authenticate": "Bearer"},
        )

    _reject_finished_flow_execution_key(
        session, api_key, allow_flush=allow_ended_runtime_session
    )

    if context_data.get("credential_kind") == "managed_agent_durable":
        if not allow_managed_agent:
            raise HTTPException(
                403, "Managed-agent credentials require a runtime channel"
            )
        from preloop.models.crud.managed_agent_auth import authenticate

        principal = authenticate(
            session,
            account_id=api_key.account_id,
            key_id=api_key.id,
            agent_id=context_data.get("managed_agent_id"),
        )
        if principal is None:
            raise HTTPException(401, "Managed-agent credential is invalid")
        return principal

    user = crud_user.get(session, id=api_key.user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User associated with API key not found",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if str(api_key.account_id) != str(user.account_id):
        # A key is bound to one account for life. When its owner resolves to
        # a different account, fail closed exactly like an unknown key so the
        # client learns nothing about either account.
        logger.warning(
            "API key rejected: key account does not match its user's account",
            extra={
                "event": "api_key_account_mismatch",
                "api_key_id": str(api_key.id),
                "user_id": str(user.id),
                "key_account_id": str(api_key.account_id),
                "user_account_id": str(user.account_id),
            },
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Inactive user",
            headers={"WWW-Authenticate": "Bearer"},
        )

    crud_api_key.record_usage(session, api_key)
    # Principal context for later authorization. JWT sessions have no key.
    user._auth_api_key = api_key
    return user


def authenticate_runtime_bearer_token(
    session: Any, token: str, *, enforce_current_binding: bool = True
) -> RuntimeBearerAuthContext:
    """Validate a runtime API key and return its managed-agent binding."""
    if not token or "." in token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Runtime bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    api_key = crud_api_key.get_by_key(session, key=token)
    user = _authenticate_with_api_key(
        session, api_key, allow_stale_runtime_session=True, allow_managed_agent=True
    )
    enforce_runtime_api_key_scope(api_key)

    context_data = (
        api_key.context_data if isinstance(api_key.context_data, dict) else {}
    )
    runtime_session_id = _runtime_session_id_from_api_key(api_key)
    managed_agent_id = context_data.get("managed_agent_id")
    if not managed_agent_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Runtime bearer token is not bound to a managed agent",
            headers={"WWW-Authenticate": "Bearer"},
        )

    managed_agent = crud_managed_agent.get_for_account(
        session,
        account_id=api_key.account_id,
        agent_id=managed_agent_id,
    )
    if managed_agent is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Runtime bearer token binding is invalid",
            headers={"WWW-Authenticate": "Bearer"},
        )

    runtime_session = None
    if runtime_session_id is not None:
        runtime_session = crud_runtime_session.get_for_key_authentication(
            session,
            account_id=api_key.account_id,
            runtime_session_id=runtime_session_id,
        )
        if runtime_session is not None and runtime_session.ended_at is not None:
            # The bound session ended (operator action / expiry); fall through
            # to the identity-session resolution below rather than rejecting
            # a durable credential.
            runtime_session = None
    if runtime_session is None:
        # Durable managed-agent credentials are minted WITHOUT a session
        # binding (mirrors the loose resolution in agent_permission.py).
        # A long-lived Agent Control connection must survive session churn:
        # resolve — and reopen if ended — the agent's own identity session
        # instead of rejecting the plugin, which previously produced an
        # endless 403 reconnect loop for every credential minted after
        # sessions became lazy.
        principal = context_data.get("runtime_principal")
        principal = principal if isinstance(principal, dict) else {}
        now = datetime.now(UTC)
        runtime_session = crud_runtime_session.upsert_by_source(
            session,
            account_id=api_key.account_id,
            session_source_type=managed_agent.session_source_type,
            session_source_id=managed_agent.session_source_id,
            runtime_principal_type=principal.get("type"),
            runtime_principal_id=principal.get("id"),
            runtime_principal_name=principal.get("name"),
            started_at=now,
            last_activity_at=None
            if managed_agent.session_source_type in {"claude_code", "codex"}
            else now,
            reopen_if_ended=True,
        )
        session.commit()
    if (
        enforce_current_binding
        and managed_agent.runtime_session_id is not None
        and str(managed_agent.runtime_session_id) != str(runtime_session.id)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Managed agent is not bound to this runtime session",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return RuntimeBearerAuthContext(
        user=user,
        api_key=api_key,
        runtime_session=runtime_session,
        managed_agent=managed_agent,
    )


def _bcrypt_secret(password: str) -> bytes:
    """Return the 72-byte prefix bcrypt actually hashes.

    Returning the raw slice (which may end mid-character) matches bcrypt 4.x
    + passlib truncation, so a legacy password whose UTF-8 encoding
    straddles byte 72 still verifies after the bcrypt 5.0.0 bump.
    """
    return password.encode("utf-8")[:_BCRYPT_MAX_PASSWORD_BYTES]


def get_password_hash(password: str) -> str:
    """Hash a password.

    Args:
        password: Plain text password.

    Returns:
        Hashed password.
    """
    return bcrypt.hashpw(_bcrypt_secret(password), bcrypt.gensalt()).decode("ascii")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against a hash.

    Args:
        plain_password: Plain text password.
        hashed_password: Hashed password.

    Returns:
        True if the password matches the hash, False otherwise.
    """
    try:
        return bcrypt.checkpw(
            _bcrypt_secret(plain_password), hashed_password.encode("ascii")
        )
    except ValueError:
        return False


def create_access_token(
    data: Dict[str, Any],
    expires_delta: Optional[timedelta] = None,
    *,
    auth_generation: int = 0,
    auth_context: dict[str, Any] | None = None,
) -> str:
    """Create a JWT access token.

    Args:
        data: Data to encode in the token.
        expires_delta: Token expiration time delta.
        auth_generation: The user's current ``auth_generation``. Written into
            the payload as ``gen`` so a later bump can revoke the token.

    Returns:
        JWT access token.
    """
    to_encode = data.copy()
    to_encode.update(authentication_claims(auth_context))

    if expires_delta:
        expire = datetime.now(UTC) + expires_delta
    else:
        expire = datetime.now(UTC) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)

    to_encode.update({"exp": expire, "gen": auth_generation})

    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def create_refresh_token(
    sub: str,
    scopes: Optional[List[str]] = None,
    session_started_at: Optional[datetime] = None,
    *,
    auth_generation: int = 0,
    auth_context: dict[str, Any] | None = None,
    family: Optional[uuid.UUID] = None,
    jti: Optional[str] = None,
) -> str:
    """Create a console refresh token carrying the session start claim.

    Args:
        sub: Subject (user id) for the token.
        scopes: OAuth scopes to carry through rotation.
        session_started_at: When this login session originally started. On
            first login this is now; on rotation the previous token's value is
            carried forward so MAX_SESSION_DAYS caps the sliding window.
        auth_generation: The user's current ``auth_generation``. Written into
            the payload as ``gen``.
        family: The sign-in this token continues; a new one when omitted.
        jti: Id of this token; a new one when omitted.

    Returns:
        Encoded JWT refresh token.
    """
    started = session_started_at or datetime.now(UTC)
    return create_access_token(
        data={
            "sub": sub,
            "scopes": scopes or [],
            "refresh": True,
            "sat": int(started.timestamp()),
            "fam": str(family or uuid.uuid4()),
            "jti": jti or uuid.uuid4().hex,
        },
        expires_delta=timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS),
        auth_generation=auth_generation,
        auth_context=auth_context,
    )


def refresh_token_identity(token: str, token_data: TokenData) -> tuple[uuid.UUID, str]:
    """Return the sign-in and the token id a verified refresh token stands for.

    A token from before the ``fam`` and ``jti`` claims is identified by its
    signed content. The signature text is left out because more than one
    spelling of it can verify.

    Args:
        token: The encoded token, already verified by :func:`decode_token`.
        token_data: Its decoded claims.

    Returns:
        The sign-in id and the token id.
    """
    if token_data.family and token_data.jti:
        try:
            return uuid.UUID(token_data.family), token_data.jti
        except ValueError:
            pass
    # codeql[py/weak-sensitive-data-hashing] Token fingerprint, not password storage
    digest = hashlib.sha256(token.rpartition(".")[0].encode()).digest()
    return uuid.UUID(bytes=digest[:16]), digest.hex()


def _optional_claim(value: Any) -> Optional[str]:
    """Return a string claim, or None when it is missing or not a string."""
    if isinstance(value, str) and value:
        return value
    return None


def decode_token(token: str) -> TokenData:
    """Decode a JWT token.

    Args:
        token: JWT token.

    Returns:
        Decoded token data containing user_id in the 'sub' field.

    Raises:
        HTTPException: If the token is invalid.
    """
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("typ") == "mfa_challenge":
            raise HTTPException(
                status_code=401, detail="Invalid authentication credentials"
            )
        sub: str = payload.get("sub", "")
        if not sub:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid authentication credentials",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Note: 'sub' now contains user_id (UUID string) instead of username
        scopes = payload.get("scopes", [])
        exp = payload.get("exp")
        refresh = payload.get("refresh", False)
        sat = payload.get("sat")
        gen_raw = payload.get("gen")
        gen: Optional[int] = None
        if gen_raw is not None:
            try:
                gen = int(gen_raw)
            except (TypeError, ValueError):
                gen = None

        return TokenData(
            sub=sub,
            scopes=scopes,
            exp=datetime.fromtimestamp(exp) if exp else None,
            refresh=refresh,
            session_started_at=(datetime.fromtimestamp(sat, tz=UTC) if sat else None),
            gen=gen,
            sid=_optional_claim(payload.get("sid")),
            jti=_optional_claim(payload.get("jti")),
            family=_optional_claim(payload.get("fam")),
            claims=dict(payload),
        )
    except PyJWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )


def _enforce_triage_rest_scope(
    db: Session, user: User, request: Request | None
) -> None:
    """Keep triage runtime credentials on the authenticated scoped tool path.

    Ordinary REST writes inherit the owner's permissions and can otherwise
    replace human issue content, approve readiness, launch another flow, or
    remove this restriction by changing flow configuration. MCP authenticates
    separately and enforces its execution-bound apply contract. Read-only REST
    and runtime protocols with their own authentication remain available.
    """
    if request is None or request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    api_key = getattr(user, "_auth_api_key", None)
    context = getattr(api_key, "context_data", None)
    if not isinstance(context, dict) or not context.get("flow_execution_id"):
        return
    from preloop.services.issue_triage_controller import is_triage_execution

    try:
        triage = is_triage_execution(
            db,
            execution_id=context["flow_execution_id"],
            account_id=user.account_id,
        )
    except ValueError as exc:
        raise HTTPException(403, "Invalid flow execution credential") from exc
    except SQLAlchemyError as exc:
        raise HTTPException(503, "Unable to verify flow execution scope") from exc
    if triage:
        raise HTTPException(
            403,
            "Triage execution credentials may write only through scoped issue assessment tools",
        )


SESSION_REVOKED_DETAIL = "Session revoked, please sign in again"


def token_auth_generation(token_data: TokenData) -> int:
    """Return the token's generation, treating a missing ``gen`` as 0."""
    if token_data.gen is None:
        return 0
    return int(token_data.gen)


def user_auth_generation(user: User) -> int:
    """Return the user's auth generation, defaulting unset values to 0."""
    value = getattr(user, "auth_generation", 0)
    # bool is a subclass of int; reject it. MagicMock and other stand-ins
    # used in tests are not ints and must not win a ``<`` comparison.
    if type(value) is int:
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 0
    return 0


def reject_stale_token_generation(user: User, token_data: TokenData) -> None:
    """Reject a JWT whose ``gen`` is behind the user's auth generation.

    Args:
        user: The user loaded for this token.
        token_data: Decoded token claims.

    Raises:
        HTTPException: 401 when the token generation is stale.
    """
    if token_auth_generation(token_data) < user_auth_generation(user):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=SESSION_REVOKED_DETAIL,
            headers={"WWW-Authenticate": "Bearer"},
        )


def reject_revoked_cli_session(db: Any, user: User, token_data: TokenData) -> None:
    """Reject a CLI JWT whose ``cli_session`` row is revoked or missing.

    Tokens without a ``sid`` claim (console logins, CLI logins from before
    the claim existed) are not tied to a row and pass; the generation check
    still applies to them.

    Args:
        db: Database session.
        user: The user loaded for this token.
        token_data: Decoded token claims.

    Raises:
        HTTPException: 401 when the session is revoked, missing, or belongs
            to another user.
    """
    if token_data.sid is None:
        return
    from preloop.models.crud import crud_cli_session

    try:
        session_id = uuid.UUID(token_data.sid)
    except ValueError:
        session_id = None
    if session_id is None or not crud_cli_session.is_active(
        db, session_id=session_id, user_id=user.id
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=SESSION_REVOKED_DETAIL,
            headers={"WWW-Authenticate": "Bearer"},
        )


def reject_revoked_token(
    db: Any, user: User, token_data: TokenData, *, channel_action: bool = False
) -> dict[str, Any]:
    """Apply every JWT revocation check: generation, CLI session, extension.

    Raises:
        HTTPException: 401 when the token was revoked either way.
    """
    from preloop.api.auth.identity import require_active_identity

    require_active_identity(db, user)
    reject_stale_token_generation(user, token_data)
    reject_revoked_cli_session(db, user, token_data)
    context = authorize_authentication(
        db,
        user,
        claims=token_data.claims,
        purpose="access",
        channel_action=channel_action,
    )
    if account_hooks.is_token_revoked(db, user, token_data.claims):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=SESSION_REVOKED_DETAIL,
            headers={"WWW-Authenticate": "Bearer"},
        )
    _note_console_pair_used(db, token_data)
    return context


def _note_console_pair_used(db: Any, token_data: TokenData) -> None:
    """Tell the console session that the client holds its refreshed pair.

    An access token issued by a refresh names the refresh token issued with it
    (``rti``). Its first use starts the grace period of the replaced one.
    """
    jti = _optional_claim(token_data.claims.get("rti"))
    if not token_data.family or jti is None:
        return
    from preloop.models.crud import crud_console_session

    try:
        session_id = uuid.UUID(token_data.family)
    except ValueError:
        return
    crud_console_session.note_used(db, session_id=session_id, jti=jti)


def _is_bound_channel_action(
    token_data: TokenData, request_scope: tuple[str, str] | None
) -> bool:
    """Recognize a signed paired-channel action only at its exact HTTP route."""
    return bool(
        request_scope is not None
        and token_data.claims.get("purpose") == "channel_action"
        and token_data.claims.get("amr") == ["chat"]
        and token_data.claims.get("channel_method") == request_scope[0]
        and token_data.claims.get("channel_path") == request_scope[1]
    )


def _authenticate_rest_key(
    db: Session, api_key: models.ApiKey, request: Request | None
) -> User:
    """Authenticate the key before recording an authorization outcome."""
    if request is not None and is_decision_route(request):
        user = _authenticate_with_api_key(db, api_key, allow_managed_agent=True)
        resource_kind = "approval_request"
        resource_id = request.path_params.get("request_id")
        for param, kind in (
            ("item_id", "security_maintenance_item"),
            ("entry_id", "tool_registry_entry"),
        ):
            if param in request.path_params:
                resource_kind, resource_id = kind, request.path_params[param]
        require_decision_key_scope(
            db,
            api_key,
            resource_type=resource_kind,
            resource_id=str(resource_id) if resource_id is not None else None,
        )
    else:
        user = _authenticate_with_api_key(db, api_key)
    enforce_api_key_route_scope(api_key, request)
    _enforce_triage_rest_scope(db, user, request)
    return user


#: The database did not answer. This says nothing about the credential.
DATABASE_UNAVAILABLE = (OperationalError, InterfaceError)


def identity_check_unavailable(exc: Exception) -> HTTPException:
    """Answer a failed identity lookup as temporary, never as a bad credential.

    A client told 401 throws its session away. A client told 503 tries again.

    Args:
        exc: The database error; only its type is logged.

    Returns:
        The 503 to raise.
    """
    logger.warning("Could not check identity: error_type=%s", type(exc).__name__)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Preloop could not check your sign-in just now. Try again shortly.",
        headers={"Retry-After": "1"},
    )


def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db_session),
    # FastAPI requires the concrete Request type for injection; direct Python
    # authentication callers omit it. Optional[Request] is rejected as a field.
    request: Request = None,  # type: ignore[assignment]
) -> User:
    """Get the current user from a JWT token or API key.

    Args:
        token: JWT token or API key.
        db: Database session.
        request: Injected HTTP request, absent for direct authentication callers.

    Returns:
        The current User object.

    Raises:
        HTTPException: If the token is invalid or the user doesn't exist.
    """
    logger.info(f"Authenticating token fingerprint: {_token_log_fingerprint(token)}")
    # If token looks like an API key (no periods, which JWT has), try API key first
    # Most API keys are random alphanumeric strings without dots
    if token and "." not in token:
        logger.info(
            "Token appears to be an API key (no . character), trying API key authentication first"
        )
        try:
            # Look up the API key using CRUD
            logger.info(
                f"Looking up API key fingerprint: {_token_log_fingerprint(token)}"
            )
            api_key = crud_api_key.get_by_key(db, key=token)

            if api_key:
                logger.info(
                    f"API key found: {api_key.name}, user_id: {api_key.user_id}"
                )

                attribute_api_key(request, api_key)
                user = _authenticate_rest_key(db, api_key, request)

                logger.info(
                    f"API key authentication successful for user: {user.username}"
                )
                return user  # Return the full User object
            crud_refused_credential.record_unknown(db, token)
        except (HTTPException, SQLAlchemyPoolTimeout):
            # Preserve authentication errors and transient database capacity failures
            raise
        except DATABASE_UNAVAILABLE as exc:
            raise identity_check_unavailable(exc) from exc
        except Exception as e:
            logger.error(
                f"Error in API key first-try authentication: {type(e).__name__}"
            )
            # Fall through to JWT authentication
            logger.info("API key authentication failed, falling back to JWT")

    # Try to authenticate with JWT token
    try:
        # Try to decode as JWT token
        logger.info("Attempting JWT authentication")
        token_data = decode_token(token)
        logger.info("JWT decoded successfully")

        # Check if it's a refresh token. decode_token() returns a TokenData
        # model (never a dict), so the refresh flag must be read as an
        # attribute — an isinstance(..., dict) guard here is dead code and
        # would let a 7-day refresh token be used as an access token.
        if getattr(token_data, "refresh", False):
            logger.warning("Attempted to use refresh token for authentication")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Cannot use refresh token for authentication",
                headers={"WWW-Authenticate": "Bearer"},
            )

        channel_action = _is_bound_channel_action(
            token_data, (request.method, request.url.path) if request else None
        )
        if token_data.claims.get("purpose") and not channel_action:
            raise HTTPException(
                status_code=401, detail="A scoped authorization code is not a session"
            )

        user_id_str = getattr(token_data, "sub", "")
        if not user_id_str:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Parse user_id as UUID
        try:
            user_id = uuid.UUID(user_id_str)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid user ID in token",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Get user from database
        try:
            # Get user by ID
            user = crud_user.get(db, id=user_id)
            if user is not None:
                attribute_principal(
                    request,
                    kind="session",
                    principal_id=user.id,
                    account_id=user.account_id,
                )

            if not user:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="User not found",
                    headers={"WWW-Authenticate": "Bearer"},
                )

            if not user.is_active:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Inactive user",
                    headers={"WWW-Authenticate": "Bearer"},
                )

            user.__dict__.pop("_auth_api_key", None)
            context = reject_revoked_token(
                db, user, token_data, channel_action=channel_action
            )
            from preloop.services.authentication_policy import (
                enforce_enrollment_session,
            )

            enforce_enrollment_session(context, request)
            user._auth_session_digest = session_digest(token, token_data)
            user._auth_bound_channel_action = channel_action
            user._auth_impersonated = bool(token_data.claims.get("impersonated_by"))
            user._auth_cli_session = token_data.sid is not None
            user._auth_context = context
            if request is not None and token_data.claims.get("impersonated_by"):
                # Only expose the delegation after validating the signed session.
                request.state.impersonated_by = token_data.claims["impersonated_by"]
            if channel_action:
                request.state.paired_channel_action = True
                request.state.approval_button = token_data.claims.get("approval_button")
                request.state.channel_provider = token_data.claims.get(
                    "channel_provider"
                )

            return user  # Return the full User object
        except (HTTPException, SQLAlchemyPoolTimeout):
            raise
        except DATABASE_UNAVAILABLE as exc:
            raise identity_check_unavailable(exc) from exc
        except Exception as e:
            logger.error(f"Error getting current user from JWT: {type(e).__name__}")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication error",
                headers={"WWW-Authenticate": "Bearer"},
            )
    except PyJWTError as e:
        # If JWT decoding fails and we haven't tried API key authentication yet, try it
        if (
            "." in token
        ):  # Only try API key auth if we haven't already (tokens with dots were tried as JWT first)
            logger.info(
                f"JWT authentication failed: {type(e).__name__}, attempting API key authentication as fallback"
            )
            try:
                # Look up the API key using CRUD
                logger.info(
                    f"Looking up API key fingerprint: {_token_log_fingerprint(token)}"
                )
                api_key = crud_api_key.get_by_key(db, key=token)

                if not api_key:
                    logger.warning(
                        f"API key not found: {_token_log_fingerprint(token)}"
                    )
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Invalid API key",
                        headers={"WWW-Authenticate": "Bearer"},
                    )

                logger.info(
                    f"API key found: {api_key.name}, user_id: {api_key.user_id}"
                )

                attribute_api_key(request, api_key)
                user = _authenticate_rest_key(db, api_key, request)

                logger.info(
                    f"API key authentication successful for user: {user.username}"
                )
                return user  # Return the full User object
            except (HTTPException, SQLAlchemyPoolTimeout):
                # Preserve authentication errors and transient database capacity failures
                raise
            except DATABASE_UNAVAILABLE as exc:
                raise identity_check_unavailable(exc) from exc
            except Exception as e:
                logger.error(f"Error authenticating with API key: {type(e).__name__}")
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Authentication error",
                    headers={"WWW-Authenticate": "Bearer"},
                )
        else:
            # We already tried API key authentication first for tokens without dots
            logger.error("Both JWT and API key authentication methods failed")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid authentication token",
                headers={"WWW-Authenticate": "Bearer"},
            )


def get_current_active_user(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
) -> User:
    """Get the current active user.

    Args:
        current_user: The current user.

    Returns:
        The current active User object.

    Raises:
        HTTPException: If the user is disabled.
    """
    # Disabled check is now handled in get_current_user
    from preloop.services.artifact_access import bind_user

    bind_user(db, current_user)
    return current_user


def get_current_active_user_optional(
    token: str = Depends(oauth2_scheme_optional),
    db: Session = Depends(get_db_session),
    # See get_current_user: FastAPI injects the concrete Request type.
    request: Request = None,  # type: ignore[assignment]
) -> Optional[User]:
    """
    Get the current active user if a valid token is provided, otherwise return None.
    This dependency will not raise an error if the token is missing or invalid.
    """
    if token is None:
        return None
    try:
        # We must call get_current_user with the token parameter, not as a dependency,
        # to bypass the strict oauth2_scheme it depends on. The request is passed
        # so API key scopes are checked against the actual route.
        user = get_current_user(token=token, db=db, request=request)
        if user and user.is_active:
            return user
        return None
    except HTTPException:
        # Any authentication error (invalid, expired, etc.) should result in None
        return None
    except PyJWTError as e:
        logger.debug(
            "Token validation failed in get_current_active_user_optional: %s", e
        )
        return None
    except Exception as e:
        logger.warning(
            "Unexpected error in get_current_active_user_optional: %s", type(e).__name__
        )
        return None


async def get_user_from_token_if_valid(
    token: str,
    db_session: Any,
    *,
    allow_restricted_runtime: bool = False,
    allow_tool_set_key: bool = False,
    allow_managed_agent: bool = False,
) -> Optional[User | ManagedAgentPrincipal]:
    """
    Manually attempts to retrieve a user from a token string.
    Returns None if the token is invalid, expired, or the user doesn't exist.
    This function does not raise HTTPException.
    """
    from preloop.api.loop_safety import run_db_off_loop

    def authenticate() -> Optional[User | ManagedAgentPrincipal]:
        user = get_user_from_token_if_valid_sync(
            token,
            db_session,
            allow_restricted_runtime=allow_restricted_runtime,
            allow_tool_set_key=allow_tool_set_key,
            allow_managed_agent=allow_managed_agent,
        )
        if user is not None:
            # API-key last-used commits expire the user. Hydrate its scalar
            # fields here so async callers do not issue a lazy SELECT.
            _ = user.id, user.account_id, user.username, user.email, user.is_active
        return user

    return await run_db_off_loop(authenticate)


def get_user_from_token_if_valid_sync(
    token: str,
    db_session: Any,
    *,
    allow_ended_runtime_session: bool = False,
    allow_restricted_runtime: bool = False,
    allow_tool_set_key: bool = False,
    allow_read_only_review: bool = False,
    allow_managed_agent: bool = False,
    request_scope: tuple[str, str] | None = None,
) -> Optional[User | ManagedAgentPrincipal]:
    """Sync variant for short-lived sessions in WebSocket handlers.

    Args:
        token: Presented bearer token.
        db_session: Database session.
        allow_ended_runtime_session: When true, a key pinned to a session
            that has ended still resolves its user. Missing sessions stay
            rejected. The model gateway leaves this false.
        request_scope: Actual HTTP method and path for a gateway request.
            Without it, paired-channel action tokens remain invalid here.
    """
    if not token:
        return None

    try:
        if "." not in token:
            api_key = crud_api_key.get_by_key(
                db_session,
                key=token,
                include_restricted_runtime=allow_restricted_runtime,
            )
            if api_key:
                return _authenticate_with_api_key(
                    db_session,
                    api_key,
                    allow_ended_runtime_session=allow_ended_runtime_session,
                    allow_restricted_runtime=allow_restricted_runtime,
                    allow_tool_set_key=allow_tool_set_key,
                    allow_read_only_review=allow_read_only_review,
                    allow_managed_agent=allow_managed_agent,
                )
            crud_refused_credential.record_unknown(db_session, token)

        token_data = decode_token(token)
        # TokenData model, not a dict — read the refresh flag as an attribute so
        # refresh tokens can't authenticate WebSocket/gateway sessions.
        if getattr(token_data, "refresh", False):
            return None

        channel_action = _is_bound_channel_action(token_data, request_scope)
        if token_data.claims.get("purpose") and not channel_action:
            return None

        user_id_str = getattr(token_data, "sub", "")
        if not user_id_str:
            return None

        try:
            import uuid

            user_id = uuid.UUID(user_id_str)
        except ValueError:
            return None

        user = crud_user.get(db_session, id=user_id)
        if user and user.is_active:
            context = reject_revoked_token(
                db_session, user, token_data, channel_action=channel_action
            )
            from preloop.services.authentication_policy import (
                enforce_enrollment_session,
            )

            enforce_enrollment_session(context, None)
            user.__dict__.pop("_auth_api_key", None)
            user._auth_session_digest = session_digest(token, token_data)
            user._auth_token_data = token_data
            user._auth_cli_session = token_data.sid is not None
            return user

    except SQLAlchemyPoolTimeout:
        # Capacity failures are retryable service overload, not bad credentials.
        raise
    except DATABASE_UNAVAILABLE as exc:
        # Callers already answer this type as "try again" on every transport.
        raise SQLAlchemyPoolTimeout("Identity lookup unavailable") from exc
    except HTTPException as e:
        # Raised by _authenticate_with_api_key with the concrete rejection
        # reason (inactive key, expired key, deleted/suspended managed agent).
        logger.info(
            "Token rejected in get_user_from_token_if_valid: %s", type(e).__name__
        )
    except PyJWTError as e:
        logger.debug("Token validation failed in get_user_from_token_if_valid: %s", e)
    except Exception as e:
        logger.warning(
            "Unexpected error in get_user_from_token_if_valid: %s", type(e).__name__
        )

    return None
