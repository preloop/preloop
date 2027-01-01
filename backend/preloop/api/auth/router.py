"""Authentication router for the API."""

import logging
import secrets
import string
from datetime import datetime, timedelta, UTC
from typing import Annotated, Any, Dict, List, Optional
from uuid import UUID, uuid4

from fastapi import (
    Form,
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.exc import IntegrityError, TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.api.auth import registration_altcha
from preloop.services.rate_limit import (
    AUTH_LOGIN_IP,
    AUTH_LOGIN_USER,
    AUTH_REFRESH,
    AUTH_REGISTER,
    AUTH_REGISTER_CHALLENGE,
    AUTH_RESET_PASSWORD,
    check_without_counting,
    client_ip_for_rate_limit,
    limit_by_ip,
    login_failure_identity,
    record as record_rate_limit,
)
from preloop.api.auth import bootstrap
from preloop.api.auth.observation import mark_auth_success
from preloop.api.auth.identity import (
    login_membership,
    require_active_identity,
    require_session_profile_edit,
)
from preloop.api.auth.email_verification import (
    check_resend_rate_limit,
    enforce_verified_email,
    verification_required,
)
from preloop.services.authentication_policy import require_account_step_up
from preloop.services.instance_service import is_hosted_instance

from preloop.api.auth.jwt import (
    ACCESS_TOKEN_EXPIRE_MINUTES,
    DATABASE_UNAVAILABLE,
    MAX_SESSION_DAYS,
    REFRESH_TOKEN_EXPIRE_DAYS,
    create_access_token,
    create_refresh_token,
    decode_token,
    get_current_active_user,
    get_password_hash,
    identity_check_unavailable,
    refresh_token_identity,
    reject_stale_token_generation,
    user_auth_generation,
    verify_password,
)
from preloop.config import settings
from preloop.plugins import account_hooks
from preloop.schemas.auth import (
    LogoutResponse,
    ApiKeyCount,
    ApiKeyCreate,
    ApiKeyResponse,
    ApiKeySummary,
    DeletedApiKeyInUse,
    ApiUsageStatistics,
    CliSessionResponse,
    EmailVerificationRequest,
    EmailVerificationResendRequest,
    LoginRequest,
    PasswordChangeRequest,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    RefreshRequest,
    RuntimeSessionTokenCreate,
    RuntimeSessionTokenResponse,
    Token,
    AuthUserCreate,
    AuthUserResponse,
    AuthUserUpdate,
    RunnerPolicy,
)
from preloop.schemas.subject_governance import (
    SubjectGovernanceConfig,
    SubjectGovernanceResponse,
)
from preloop.utils import get_client_ip
from preloop.utils.agent_kind import (
    AGENT_KIND_SHAPE_ERROR,
    is_valid_agent_kind,
    normalize_agent_kind,
)
from preloop.utils.audit import log_config_change
from preloop.utils.email import (
    EmailError,
    send_password_reset_email,
    send_verification_email,
)
from preloop.utils.tokens import (
    TokenError,
    create_email_verification_token,
    create_password_reset_token,
    hash_onboarding_claim_token,
    verify_onboarding_claim_token,
    verify_user_token,
)
from preloop.models.crud.person import IdentityConflictError, IdentityUnavailableError
from preloop.models.crud.instance_admin import is_instance_admin
from preloop.models.crud import (
    AmbiguousEmailError,
    crud_account,
    crud_audit_log,
    crud_cli_session,
    crud_console_session,
    crud_team,
    crud_user,
    crud_person,
    crud_api_key,
    crud_refused_credential,
    crud_api_usage,
    crud_managed_agent,
    crud_managed_agent_enrollment,
    crud_mcp_server,
    crud_role,
    crud_runtime_session,
    crud_runtime_session_activity,
    crud_user_role,
    key_governance,
)
from preloop.models.db.session import get_db_session
from preloop.models import models
from pydantic import BaseModel, ValidationError
from preloop.plugins.account_hooks import (
    select_login_row,
)
from preloop.services.account_realtime import (
    ACCOUNT_TOPIC_AUDIT,
    ACCOUNT_TOPIC_MANAGED_AGENTS,
    ACCOUNT_TOPIC_RUNTIME_SESSIONS,
    build_account_event,
    emit_account_event,
)
from preloop.services.account_setup_service import (
    complete_new_account_setup_background,
    notify_admins_user_login_after_inactivity,
    should_notify_on_login,
)
from preloop.services import key_reveal
from preloop.services.subject_governance import (
    SUBJECT_TYPE_API_KEYS,
    get_subject_governance,
)


UserModel = models.User
ApiKey = models.ApiKey

logger = logging.getLogger(__name__)
router = APIRouter()
RUNTIME_SESSION_SOURCE_TYPES = {
    "claude_code",
    "claude_desktop",
    "openclaw",
    "codex",
    "gemini_cli",
    "opencode",
    "hermes",
    "pi",
    "deepseek",
    "nanobot",
    "desktop_agent",
    "custom",
}
RUNTIME_SESSION_ALLOWED_SCOPES = ("mcp:read", "mcp:write")
API_KEY_ACTIVE_WINDOW = timedelta(minutes=10)
API_KEY_RECENT_WINDOW = timedelta(hours=24)


def _normalize_runtime_session_agent_kind(agent_kind: Optional[str]) -> Optional[str]:
    """Normalize a client-supplied durable agent kind.

    Unlike ``session_source_type`` this is descriptive metadata rather than
    part of the principal fingerprint, so it is not restricted to a fixed
    allowlist: a newer CLI may know product kinds this server does not. It is
    still shape-checked, because kinds are echoed into comma-separated filter
    query strings.

    Args:
        agent_kind: Raw kind supplied by the client, if any.

    Returns:
        The normalized kind, or None when the client did not supply one.

    Raises:
        HTTPException: When the supplied kind is not a bare identifier.
    """
    if agent_kind is None:
        return None
    normalized = normalize_agent_kind(agent_kind)
    if not normalized:
        return None
    if not is_valid_agent_kind(normalized):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=AGENT_KIND_SHAPE_ERROR,
        )
    return normalized


def _normalize_runtime_session_scopes(requested_scopes: List[str]) -> List[str]:
    """Return a deduplicated runtime-safe scope list."""
    if not requested_scopes:
        return list(RUNTIME_SESSION_ALLOWED_SCOPES)

    normalized_scopes: List[str] = []
    invalid_scopes: List[str] = []
    for scope in requested_scopes:
        if not isinstance(scope, str):
            invalid_scopes.append(str(scope))
            continue
        normalized_scope = scope.strip()
        if (
            not normalized_scope
            or normalized_scope not in RUNTIME_SESSION_ALLOWED_SCOPES
        ):
            invalid_scopes.append(scope)
            continue
        if normalized_scope not in normalized_scopes:
            normalized_scopes.append(normalized_scope)

    if invalid_scopes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Runtime session tokens only support these scopes: "
                + ", ".join(RUNTIME_SESSION_ALLOWED_SCOPES)
            ),
        )

    return normalized_scopes or list(RUNTIME_SESSION_ALLOWED_SCOPES)


def _is_account_owner(user: UserModel, db: Session) -> bool:
    """Expose selected-account ownership for restricted views without RBAC."""
    account = crud_account.get(db, id=user.account_id)
    return account is not None and account.primary_user_id == user.id


def _resolve_user_permissions(user: UserModel, db: Session) -> Optional[List[str]]:
    """Return permissions, or None only when access control is explicitly absent.

    A failed commercial lookup returns no permissions, preserving the profile
    without presenting an authorization failure as unrestricted account access.
    """
    from preloop.utils.permissions import members_have_full_access

    if settings.disable_rbac or members_have_full_access():
        return None

    try:
        from preloop.plugins.proprietary.rbac.permissions import get_user_permissions
    except ImportError:
        logger.error("Commercial permission module unavailable; denying permissions")
        return []

    try:
        from preloop.models.crud.permission import public_permission_names

        return public_permission_names(get_user_permissions(user, db))
    except Exception:
        # RBAC is optional on this path; never 500 /users/me for permission lookup.
        logger.error("Failed to resolve user permissions; denying permissions")
        return []


def _resolve_team_ids(user: UserModel, db: Session) -> List[UUID]:
    """Return the ids of the teams the user belongs to, inside their account.

    Approval workflows name their approvers as ``approver_user_ids`` and
    ``approver_team_ids``. Without team membership a client (web, iOS,
    Android) cannot tell whether a pending approval is waiting for the person
    holding the session, so it is returned with the profile.

    Memberships pointing at a team in another account are excluded: the
    caller's account scopes everything else it can see.
    """
    try:
        teams = crud_team.get_user_teams(
            db,
            user_id=user.id,
            account_id=user.account_id,
            limit=None,
        )
    except Exception:
        # Same rule as permissions above: never 500 /users/me over an
        # optional field.
        logger.error("Failed to resolve team memberships; returning empty list")
        return []
    return [team.id for team in teams]


def _runner_policy_for(user: UserModel, db: Session) -> RunnerPolicy:
    """Resolve ``runner_policy`` for ``/users/me``.

    A provider mapping that does not match the schema falls back to the
    OSS default so a bad plugin cannot 500 the profile.
    """
    raw = account_hooks.resolve_runner_policy(db, user)
    try:
        return RunnerPolicy.model_validate(raw)
    except ValidationError:
        logger.error("Invalid runner policy from provider; using OSS default")
        return RunnerPolicy.model_validate(
            account_hooks.oss_default_runner_policy(db, user)
        )


def _build_auth_user_response(user: UserModel, db: Session) -> AuthUserResponse:
    """Build the profile payload returned by the ``/users/me`` endpoints."""
    from preloop.models.crud import crud_person
    from preloop.services.sso_avatar import refresh_anonymous_sso_avatar

    try:
        profile = crud_person.profile_for_membership(db, membership_id=user.id)
    except IdentityUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Identity is unavailable",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    try:
        if refresh_anonymous_sso_avatar(
            db,
            membership_id=user.id,
            person_id=profile.person_id,
            avatar_url=profile.avatar_url,
            avatar_source=profile.avatar_source,
        ):
            profile = crud_person.profile_for_membership(db, membership_id=user.id)
    except Exception:
        logger.error("Could not restore an SSO profile photo")
    account = crud_account.get(db, id=user.account_id)
    return AuthUserResponse(
        prefix_builtin_tools=bool(account and account.prefix_builtin_tools),
        id=user.id,
        person_id=profile.person_id,
        account_id=user.account_id,
        username=profile.username,
        email=profile.email,
        full_name=profile.full_name,
        display_name=member_name(user),
        email_verified=profile.email_verified,
        is_superuser=bool(user.is_superuser),
        is_instance_admin=is_instance_admin(db, user),
        permissions=_resolve_user_permissions(user, db),
        is_account_owner=bool(account and account.primary_user_id == user.id),
        avatar_url=profile.avatar_url,
        avatar_source=profile.avatar_source,
        # The console already fetches this profile on every load, so carrying
        # the answer here is what keeps "have you chosen a plan" from costing
        # an extra request per page for the overwhelming majority of people,
        # who chose long ago. Only a false sends the console on to ask the
        # billing plugin, which is the only place that can see a subscription
        # or a member's billing rights.
        plan_choice_made=user.plan_choice_made_at is not None,
        team_ids=_resolve_team_ids(user, db),
        runner_policy=_runner_policy_for(user, db),
        enroll_only=getattr(user, "_auth_context", {}).get("enroll_only") is True,
    )


def _api_key_activity_status(
    last_activity_at: Optional[datetime], *, is_active: bool
) -> str:
    if not is_active:
        return "revoked"
    if last_activity_at is None:
        return "idle"
    observed_at = (
        last_activity_at
        if last_activity_at.tzinfo is not None
        else last_activity_at.replace(tzinfo=UTC)
    )
    age = datetime.now(UTC) - observed_at.astimezone(UTC)
    if age <= API_KEY_ACTIVE_WINDOW:
        return "active_now"
    if age <= API_KEY_RECENT_WINDOW:
        return "recently_active"
    return "idle"


def _build_api_key_summary(
    session: Session,
    key: models.ApiKey,
    *,
    activity: Optional[tuple[Optional[datetime], int, Optional[datetime], int]] = None,
) -> ApiKeySummary:
    """Render a summary from batched statistics, or query a single-key detail.

    Args:
        session: Database session for the single-key fallback.
        key: Authorized API key whose public summary is requested.
        activity: Last model time/count and last tool time/count. Supplying an
            all-empty tuple still avoids querying keys with no activity.

    Returns:
        The existing public API-key summary, without credential material.
    """
    context_data = key.context_data if isinstance(key.context_data, dict) else {}
    runtime_principal = (
        context_data.get("runtime_principal")
        if isinstance(context_data.get("runtime_principal"), dict)
        else {}
    )
    if activity is None:
        recent_start = datetime.now(UTC) - API_KEY_RECENT_WINDOW
        last_model_call = crud_api_usage.get_last_model_call_timestamp(
            session, api_key_id=key.id
        )
        recent_model_calls = crud_api_usage.get_recent_model_calls_count(
            session, api_key_id=key.id, recent_start=recent_start
        )
        last_tool_call = crud_runtime_session_activity.get_last_tool_call_timestamp(
            session, api_key_id=key.id
        )
        recent_tool_calls = crud_runtime_session_activity.get_recent_tool_calls_count(
            session, api_key_id=key.id, recent_start=recent_start
        )
    else:
        last_model_call, recent_model_calls, last_tool_call, recent_tool_calls = (
            activity
        )
    candidate_times = []
    for value in (key.last_used_at, last_model_call, last_tool_call):
        if value:
            candidate_times.append(
                value if value.tzinfo is not None else value.replace(tzinfo=UTC)
            )
    last_activity_at = max(candidate_times) if candidate_times else None
    managed_agent_id = context_data.get("managed_agent_id")
    return ApiKeySummary(
        tool_set_id=key.tool_set_id,
        id=key.id,
        name=key.name,
        key_prefix=getattr(key, "key_prefix", None),
        created_at=key.created_at,
        expires_at=key.expires_at,
        # Legacy phone pairings store delivery credentials alongside scope names.
        scopes=[scope for scope in (key.scopes or []) if isinstance(scope, str)],
        last_used_at=key.last_used_at,
        managed_agent_id=UUID(str(managed_agent_id)) if managed_agent_id else None,
        runtime_principal_type=runtime_principal.get("type"),
        runtime_principal_id=runtime_principal.get("id"),
        runtime_principal_name=runtime_principal.get("name"),
        last_activity_at=last_activity_at,
        activity_status=_api_key_activity_status(
            last_activity_at, is_active=bool(key.is_active)
        ),
        recent_model_calls=int(recent_model_calls or 0),
        recent_tool_calls=int(recent_tool_calls or 0),
    )


def _normalize_runtime_session_server_names(server_names: List[str]) -> List[str]:
    """Return deduplicated MCP server names."""
    normalized_names: List[str] = []
    for server_name in server_names:
        if not isinstance(server_name, str):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="allowed_mcp_servers must only contain strings",
            )
        normalized_name = server_name.strip()
        if not normalized_name:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="allowed_mcp_servers must not contain empty names",
            )
        if normalized_name not in normalized_names:
            normalized_names.append(normalized_name)
    return normalized_names


def _normalize_runtime_session_tool_names(requested_tools: List[Any]) -> List[str]:
    """Extract requested tool names from strings or tool spec objects."""
    normalized_names: List[str] = []
    for tool in requested_tools:
        tool_name: Optional[str]
        if isinstance(tool, str):
            tool_name = tool
        elif isinstance(tool, dict):
            candidate = tool.get("tool_name") or tool.get("name")
            tool_name = candidate if isinstance(candidate, str) else None
        else:
            tool_name = None

        if not tool_name or not tool_name.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "allowed_mcp_tools entries must be strings or objects with "
                    "'tool_name' or 'name'"
                ),
            )

        normalized_name = tool_name.strip()
        if normalized_name not in normalized_names:
            normalized_names.append(normalized_name)

    return normalized_names


RUNTIME_SESSION_NO_TOOLS_WARNING = (
    "This runtime session token allows no MCP tools: allowed_mcp_servers and "
    "allowed_mcp_tools resolved to zero tools (empty, missing, inactive or "
    "not yet scanned). The agent will see an empty tool list. Pass the MCP "
    "server names in allowed_mcp_servers when minting."
)


def _implicitly_enabled_builtin_names(
    db: Session, *, account_id: UUID, tool_names: List[str]
) -> set[str]:
    """Builtins enabled without a configuration row (#2594).

    ``list_tools`` exposes a builtin that has no ``ToolConfiguration`` row
    when its metadata does not default-disable it, so the account owner sees
    it. A token scoped to that builtin must resolve it the same way instead
    of requiring an explicit enabled row. A builtin is excluded when it is
    default-disabled or an account-wide row disables it under its own name
    or an alias.

    Args:
        db: Database session.
        account_id: Account minting the token.
        tool_names: Requested names not already resolved by a config row.

    Returns:
        The requested names that are effectively enabled builtins.
    """
    from preloop.api.endpoints.tools import BUILTIN_TOOLS, TOOL_NAME_ALIASES
    from preloop.models.crud import crud_tool_configuration

    default_enabled = {
        str(tool["name"]) for tool in BUILTIN_TOOLS if tool.get("default_enabled", True)
    }
    candidates = [name for name in tool_names if name in default_enabled]
    if not candidates:
        return set()
    aliases = {name: TOOL_NAME_ALIASES.get(name) for name in candidates}
    disabled = crud_tool_configuration.get_disabled_builtin_tool_names(
        db,
        account_id=str(account_id),
        tool_names=candidates + [a for a in aliases.values() if a],
    )
    return {
        name
        for name in candidates
        if name not in disabled and aliases.get(name) not in disabled
    }


def _resolve_runtime_session_tool_restrictions(
    db: Session,
    *,
    account_id: UUID,
    requested_server_names: List[str],
    requested_tools: List[Any],
) -> tuple[List[str], List[Dict[str, str]]]:
    """Resolve caller input into account-authorized runtime MCP restrictions."""
    normalized_server_names = _normalize_runtime_session_server_names(
        requested_server_names
    )
    normalized_tool_names = _normalize_runtime_session_tool_names(requested_tools)

    authorized_tool_names: List[str] = []
    server_ids: List[UUID] = []
    if normalized_server_names:
        active_servers = crud_mcp_server.get_active_by_account(
            db, account_id=str(account_id)
        )
        from preloop.services.runner_mcp import private

        active_server_by_name = {
            server.name: server for server in active_servers if not private(server)
        }
        missing_servers = [
            server_name
            for server_name in normalized_server_names
            if server_name not in active_server_by_name
        ]
        if missing_servers:
            logger.warning(
                f"Ignoring missing or inactive allowed_mcp_servers requested by runtime session: {missing_servers}"
            )

        server_ids = [
            active_server_by_name[server_name].id
            for server_name in normalized_server_names
            if server_name in active_server_by_name
        ]

        from preloop.models.crud import crud_mcp_tool

        if server_ids:
            fetched_tool_names = crud_mcp_tool.get_tool_names_by_server_ids(
                db, server_ids
            )
            for name in fetched_tool_names:
                if name not in authorized_tool_names:
                    authorized_tool_names.append(name)

    if normalized_tool_names:
        from preloop.models.crud import crud_tool_configuration

        allowed_tool_names = crud_tool_configuration.get_enabled_tool_names(
            db,
            account_id=str(account_id),
            tool_names=normalized_tool_names,
            allowed_server_ids=server_ids,
        )
        allowed_tool_names |= _implicitly_enabled_builtin_names(
            db,
            account_id=account_id,
            tool_names=[
                name for name in normalized_tool_names if name not in allowed_tool_names
            ],
        )
        missing_tool_names = [
            tool_name
            for tool_name in normalized_tool_names
            if tool_name not in allowed_tool_names
        ]
        if missing_tool_names:
            logger.warning(
                f"Ignoring missing or disabled allowed_mcp_tools requested by runtime session: {missing_tool_names}"
            )

        for tool_name in normalized_tool_names:
            if (
                tool_name in allowed_tool_names
                and tool_name not in authorized_tool_names
            ):
                authorized_tool_names.append(tool_name)

    return normalized_server_names, [
        {"tool_name": tool_name} for tool_name in authorized_tool_names
    ]


class OnboardingRequest(BaseModel):
    email: str
    username: str
    password: str
    #: Display name, collected on the welcome page after a Stripe checkout.
    #: Optional: Stripe may already have supplied one on the card details, in
    #: which case the welcome page prefills it and sends it back unchanged.
    full_name: Optional[str] = None
    #: The single-use claim token from the welcome link. Declared optional so
    #: a request without one is refused by the handler with the same answer as
    #: a request with a bad one, rather than by the schema with a 422 that
    #: tells an anonymous caller which field it is missing.
    claim_token: Optional[str] = None


#: One answer for every way a claim can fail: no token, a forged or expired
#: token, a token for another account, a token already spent, an address that
#: has no account, or an account that already has a password. They are
#: deliberately indistinguishable, so this endpoint cannot be used to discover
#: which addresses have a checkout account waiting to be claimed.
INVALID_ONBOARDING_CLAIM_MESSAGE = (
    "This signup link is no longer valid. Use 'Forgot password' on the sign "
    "in page to set your password."
)


@router.get(
    "/register/challenge",
    dependencies=[Depends(limit_by_ip(AUTH_REGISTER_CHALLENGE))],
)
def registration_challenge(response: Response) -> dict[str, Any]:
    """Issue a single-use proof-of-work challenge for standard signup."""
    if not settings.registration_altcha_enabled or not settings.registration_enabled:
        raise HTTPException(status_code=404, detail="Registration challenge disabled.")
    response.headers["Cache-Control"] = "no-store"
    return registration_altcha.issue()


@router.post(
    "/register",
    response_model=AuthUserResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(limit_by_ip(AUTH_REGISTER))],
)
async def register(
    user_data: AuthUserCreate,
    background_tasks: BackgroundTasks,
    request: Request,
    db: Session = Depends(get_db_session),
) -> Dict[str, Any]:
    """Register a new user.

    Args:
        user_data: User creation data.
        background_tasks: Background tasks for sending emails.
        request: The incoming request object.

    Returns:
        The created user.

    Raises:
        HTTPException: If the username or email is already taken, if
            registration is disabled, or if the instance is unclaimed and the
            bootstrap token is missing or invalid.
    """
    # Spend the proof on the request session before taking the first-user
    # transaction lock. A separate checkout here can starve the pool when
    # concurrent requests already hold connections for bootstrap reads.
    proof_consumed = False
    if (
        settings.registration_altcha_enabled
        and settings.registration_enabled
        and not bootstrap.bootstrap_pending(db)
    ):
        await run_in_threadpool(registration_altcha.require_proof, db, user_data.altcha)
        proof_consumed = True

    # Computed bootstrap-registration rule. While the instance has zero
    # users, first-signup handling is serialized with a Postgres advisory
    # transaction lock so two concurrent signups cannot both pass the
    # zero-users check; the rule is then evaluated INSIDE the lock (the
    # zero-users state is re-read there). The lock releases when this
    # request's transaction commits or rolls back.
    if not bootstrap.users_exist(db):
        crud_user.acquire_registration_bootstrap_lock(db)
    decision = bootstrap.evaluate_registration(db, user_data.bootstrap_token)
    if not decision.allowed:
        if decision.reason == bootstrap.REASON_BOOTSTRAP_TOKEN_REQUIRED:
            logger.warning(
                f"[REGISTER] Registration attempt blocked - unclaimed instance, "
                f"bootstrap token missing or invalid. "
                f"Username: {user_data.username}, Email: {user_data.email}"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "Setup link required. Use the link printed at the end of "
                    "the install, or run create_first_user.py on the server."
                ),
            )
        logger.warning(
            f"[REGISTER] Registration attempt blocked - registration is disabled. "
            f"Username: {user_data.username}, Email: {user_data.email}"
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Registration is disabled. Please contact an administrator for an invitation.",
        )

    # A concurrent setup may have claimed the instance while this request
    # waited for the lock. Only the actual claim may omit verification.
    if settings.registration_altcha_enabled and not (
        decision.claims_instance or proof_consumed
    ):
        raise HTTPException(403, registration_altcha.INVALID_PROOF)

    logger.info(f"[REGISTER] Starting registration for username: {user_data.username}")

    # Check if username or email already exists
    # Since get_db_session() doesn't support async with, we'll use a manual approach
    logger.info("[REGISTER] Getting database session")
    session = db
    logger.info("[REGISTER] Database session acquired")

    # Check if username exists using CRUD layer
    logger.info("[REGISTER] Checking if username exists")
    existing_user = crud_user.get_by_username(session, username=user_data.username)
    logger.info(
        f"[REGISTER] Username check complete, exists: {existing_user is not None}"
    )
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username already registered",
        )

    # Check if email exists using CRUD layer
    logger.info("[REGISTER] Checking if email exists")
    email_taken = crud_user.email_exists(session, email=user_data.email)
    logger.info(f"[REGISTER] Email check complete, exists: {email_taken}")
    if email_taken:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered",
        )

    # Account, user, primary-user link and Owner role are created in ONE
    # transaction (commit=False batches them) so a failure part-way through
    # can never leave an orphaned account or a user without a role behind.
    logger.info("[REGISTER] Hashing password")
    hashed_password = get_password_hash(user_data.password)
    logger.info("[REGISTER] Password hashed")

    try:
        # Create organization (Account) first
        logger.info("[REGISTER] Creating account")
        account_data = {
            "organization_name": f"{user_data.username}'s Organization",
            "is_active": True,
        }
        new_account = crud_account.create(session, obj_in=account_data, commit=False)
        logger.info(f"[REGISTER] Account created with ID: {new_account.id}")

        # Create user linked to the account
        logger.info("[REGISTER] Creating user")
        user_dict = {
            "account_id": new_account.id,
            "username": user_data.username,
            "email": user_data.email,
            "hashed_password": hashed_password,
            "full_name": user_data.full_name,
            "is_active": True,
            "is_superuser": decision.claims_instance and not is_hosted_instance(),
            "email_verified": False,
            "user_source": "local",
            # Somebody who arrived from the pricing page already answered the
            # plan question, and the console must not ask it again. Recording
            # it here, on the row, is what carries the answer through the
            # email verification round trip and onto every other device: a
            # query string does not survive a link in an inbox, and
            # localStorage does not survive a second browser.
            "plan_choice_made_at": (
                datetime.now(UTC) if user_data.plan_choice else None
            ),
        }
        new_user = crud_user.create(session, obj_in=user_dict, commit=False)
        logger.info(f"[REGISTER] User created with ID: {new_user.id}")

        # Set this user as the primary user for the account
        logger.info("[REGISTER] Setting primary_user_id on account")
        new_account.primary_user_id = new_user.id
        session.add(new_account)
        logger.info(
            f"[REGISTER] Set user {new_user.id} as primary user for account {new_account.id}"
        )

        # Assign Owner role to the first user
        logger.info("[REGISTER] Looking up owner role")
        owner_role = crud_role.get_by_name(session, name="owner")
        logger.info(f"[REGISTER] Owner role found: {owner_role is not None}")
        if owner_role:
            user_role_data = {
                "user_id": new_user.id,
                "role_id": owner_role.id,
            }
            crud_user_role.create(session, obj_in=user_role_data, commit=False)
            logger.info(f"Assigned Owner role to user {new_user.username}")
        else:
            logger.warning(
                "Owner role not found in database - user will have no permissions"
            )

        logger.info("[REGISTER] Committing transaction")
        session.commit()
        logger.info("[REGISTER] Transaction committed, refreshing objects")
        session.refresh(new_user)
        session.refresh(new_account)
        logger.info("[REGISTER] Objects refreshed")

        # Schedule all post-account-creation tasks (verification email,
        # default approval workflow, admin notifications)
        logger.info("[REGISTER] Scheduling account setup tasks")
        background_tasks.add_task(
            complete_new_account_setup_background,
            account_id=new_account.id,
            user_id=new_user.id,
            user_email=new_user.email,
            username=new_user.username,
            full_name=new_user.full_name,
            organization_name=new_account.organization_name,
            signup_source="standard",
            source_ip=get_client_ip(request),
            send_verification=True,
        )
        logger.info("[REGISTER] Account setup tasks scheduled")

        logger.info("[REGISTER] Registration complete, returning response")
        # A brand new user is in no team yet, so team_ids is empty here; the
        # identity fields still ship so the response matches AuthUserResponse.
        mark_auth_success(request, new_user.id, registration=True)
        return {
            "id": new_user.id,
            "account_id": new_account.id,
            "username": new_user.username,
            "email": new_user.email,
            "full_name": new_user.full_name,
            "email_verified": new_user.email_verified,
            "email_verification_required": verification_required(new_user),
            "is_superuser": new_user.is_superuser,
            "is_instance_admin": is_instance_admin(session, new_user),
            # Echoed rather than left to the schema default, which is "yes"
            # on purpose so that an older server never provokes the question.
            # Here the answer is known, so it is told.
            "plan_choice_made": new_user.plan_choice_made_at is not None,
            "team_ids": [],
        }
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Error creating user - username or email may be taken",
        )
    except Exception as e:
        session.rollback()
        logger.error(f"Error registering user: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error registering user",
        )


def _person_for_token(session: Session, token: str, token_type: str) -> Any:
    """Validate identity, expected address and version without email-based routing.

    Old row-bound links remain usable only before the identity has changed.
    They never reroute through an EE hook or another equal-email identity.
    """
    claims = verify_user_token(token, token_type)
    if claims.person_id is not None:
        person = crud_person.get(session, id=claims.person_id)
        if claims.user_id is not None:
            origin = crud_user.get(session, id=claims.user_id)
            if origin is None or origin.person_id != claims.person_id:
                raise TokenError("This link is no longer valid. Request a new one.")
    else:
        origin = crud_user.get(session, id=claims.user_id)
        person = (
            crud_person.resolve_for_membership(session, membership_id=origin.id)
            if origin is not None
            else None
        )
    if (
        person is None
        or person.identity_status == "quarantined"
        or (person.email or "").strip().lower() != claims.email.strip().lower()
        or person.auth_generation != claims.auth_generation
    ):
        raise TokenError("This link is no longer valid. Request a new one.")
    return person


@router.post("/verify-email", status_code=status.HTTP_200_OK)
async def verify_email(
    verification_data: EmailVerificationRequest,
    db: Session = Depends(get_db_session),
    http_request: Request = None,  # type: ignore[assignment]
) -> Dict[str, Any]:
    """Verify a user's email address and sign the user in.

    The link in the verification email is the one thing an unverified user
    can act on, so it also ends up being the sign-in: following it returns a
    session, which is what makes REQUIRE_EMAIL_VERIFICATION a one-click
    detour instead of "verify, then go and find the login page". An active
    user gets tokens; ``message`` is always present, so an older client that
    only reads it keeps working.

    Args:
        verification_data: Email verification data with token.

    Returns:
        Success message plus access/refresh tokens for the verified user.

    Raises:
        HTTPException: If the token is invalid or the user does not exist.
    """
    try:
        session = db
        person = _person_for_token(
            session, verification_data.token, "email_verification"
        )

        claims = verify_user_token(verification_data.token, "email_verification")
        person = crud_person.verify_email(
            session,
            person_id=person.id,
            expected_email=claims.email,
            expected_generation=claims.auth_generation,
        )
        response: Dict[str, Any] = {"message": "Email verified successfully"}
        user = login_membership(session, person)
        if user is not None:
            from preloop.services.authentication_policy import new_authentication

            auth_context = new_authentication(db, user, method="email_link")
            generation = user_auth_generation(user)
            access_token = create_access_token(
                data={"sub": str(user.id), "scopes": []},
                expires_delta=timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
                auth_generation=generation,
                auth_context=auth_context,
            )
            response.update(
                {
                    "access_token": access_token,
                    "refresh_token": create_refresh_token(
                        sub=str(user.id),
                        scopes=[],
                        auth_generation=generation,
                        auth_context=auth_context,
                    ),
                    "token_type": "bearer",
                    "expires_in": ACCESS_TOKEN_EXPIRE_MINUTES * 60,
                }
            )
            mark_auth_success(http_request, user.id, auth_context)
        return response
    except HTTPException:
        # "User not found" from _user_for_token is a real answer, not a
        # server error, so it must not fall into the handler below.
        raise
    except (TokenError, IdentityConflictError, IdentityUnavailableError) as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except Exception as e:
        logger.error(f"Error verifying email: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error verifying email",
        )


@router.post("/resend-verification", status_code=status.HTTP_200_OK)
def resend_verification(
    verification_data: EmailVerificationResendRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    db: Session = Depends(get_db_session),
) -> Dict[str, str]:
    """Send a fresh verification email for an address.

    Anonymous on purpose: the caller is someone the login page just refused
    for an unverified address, so they hold no token. The answer never says
    whether the address exists (same rule as forgot-password) and it never
    says whether it was already verified, so this cannot be used to probe
    for accounts. Rate limited per client IP and per address.

    Deliberately a plain ``def``: the body is one synchronous lookup on the
    request-scoped ``Session``, and FastAPI dispatches ``def`` handlers on the
    threadpool, so a saturated pool costs one worker thread instead of the API
    event loop (see ``preloop.api.loop_safety``).

    Args:
        verification_data: Body carrying the address to send to.
        background_tasks: Background tasks for sending the email.
        request: The incoming request object (client IP for the limit).

    Returns:
        The same neutral message for every address.

    Raises:
        HTTPException: 429 when the resend budget for this IP or address is
            exhausted.
    """
    email = (verification_data.email or "").strip()
    check_resend_rate_limit(get_client_ip(request) or "", email.lower())

    for person in crud_person.list_by_email(db, email=email):
        if (
            person.email_verified_at is not None
            or person.identity_status == "quarantined"
        ):
            continue
        token = create_email_verification_token(
            person.email,
            person_id=person.id,
            auth_generation=person.auth_generation,
        )
        background_tasks.add_task(
            _send_verification_email_task,
            user_email=person.email,
            token=token,
            username=person.username,
        )
    return {
        "message": (
            "If that address needs verifying, a new verification email is on its way."
        )
    }


def _send_verification_email_task(
    user_email: str, token: str, username: Optional[str] = None
) -> None:
    """Mail one canonical proof without aborting other background messages."""
    try:
        send_verification_email(user_email=user_email, token=token, username=username)
    except EmailError as error:
        logger.error("Failed to resend verification email: %s", type(error).__name__)


def _send_password_reset_email_task(
    user_email: str, token: str, username: Optional[str] = None
) -> None:
    """Keep a transient sender failure local to this identity's reset message."""
    try:
        send_password_reset_email(user_email=user_email, token=token, username=username)
    except EmailError as error:
        logger.error("Failed to send password reset email: %s", type(error).__name__)


@router.post("/forgot-password", status_code=status.HTTP_200_OK)
async def forgot_password(
    reset_data: PasswordResetRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    db: Session = Depends(get_db_session),
) -> Dict[str, str]:
    """Send one bound recovery proof per canonical identity at the address.

    Explicitly linked memberships share one message. Independent provisional
    people sharing an address receive separate messages naming their chosen
    usernames; account selectors cannot reroute an identity proof.

    Args:
        reset_data: Password reset request with email.
        background_tasks: Background tasks for sending emails.

    Returns:
        The same neutral message whether or not the address is registered.
    """
    from starlette.concurrency import run_in_threadpool

    # The shared limiter does store I/O; keep it off the event loop.
    await run_in_threadpool(
        check_resend_rate_limit,
        get_client_ip(request) or "",
        reset_data.email.strip().lower(),
    )
    for person in crud_person.list_by_email(db, email=reset_data.email):
        if person.identity_status == "quarantined":
            continue
        token = create_password_reset_token(
            person.email,
            person_id=person.id,
            auth_generation=person.auth_generation,
        )
        background_tasks.add_task(
            _send_password_reset_email_task,
            user_email=person.email,
            token=token,
            username=person.username,
        )
    return {
        "message": "If your email is registered, you will receive a password reset link"
    }


@router.post(
    "/reset-password",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(limit_by_ip(AUTH_RESET_PASSWORD))],
)
async def reset_password(
    reset_data: PasswordResetConfirmRequest,
    db: Session = Depends(get_db_session),
) -> Dict[str, str]:
    """Reset a user's password.

    Args:
        reset_data: Password reset confirmation with token and new password.

    Returns:
        Success message.

    Raises:
        HTTPException: If the token is invalid or the user does not exist.
    """
    try:
        session = db
        person = _person_for_token(session, reset_data.token, "password_reset")
        claims = verify_user_token(reset_data.token, "password_reset")
        crud_person.set_password(
            session,
            person_id=person.id,
            hashed_password=get_password_hash(reset_data.new_password),
            expected_generation=claims.auth_generation,
        )

        return {"message": "Password reset successfully"}
    except HTTPException:
        # "User not found" from _user_for_token is a real answer, not a
        # server error, so it must not fall into the handler below.
        raise
    except (TokenError, IdentityConflictError, IdentityUnavailableError) as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except Exception as e:
        logger.error(f"Error resetting password: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error resetting password",
        )


async def _audited_password_login(
    username: str,
    password: str,
    db: Session,
    source_ip: str | None,
    *,
    account_id: UUID | None = None,
    rate_limit_ip: str | None = None,
) -> tuple[UserModel | None, dict[str, Any]]:
    """Audit the final password result, including landing-policy refusals.

    ``rate_limit_ip`` is the trusted-proxy client address
    (``client_ip_for_rate_limit``); ``source_ip`` is only audited.
    """
    from preloop.api.loop_safety import run_db_off_loop
    from preloop.services.auth_audit import (
        login_failure_reason,
        login_subject,
        record_login_event,
    )

    from preloop.services.authentication_policy import (
        new_authentication,
        select_authenticated_membership,
    )

    from starlette.concurrency import run_in_threadpool

    # EE #66: failed passwords are budgeted per (account, client address).
    # The check runs before the password is verified, so guesses beyond the
    # budget never reach the hash; keying on the client address as well means
    # an attacker elsewhere cannot spend the real user's budget and lock them
    # out. The account is the resolved person, so a username and an email for
    # the same person share one budget.
    def failure_key() -> str:
        return login_failure_identity(
            _resolve_login_person_id(db, username), username, rate_limit_ip
        )

    limited_identity = None
    if AUTH_LOGIN_USER.is_enabled():
        # This best-effort lookup supplies only the limiter key. Authentication
        # deliberately resolves again with its own identity/error handling;
        # skipping the preflight when disabled avoids paying for an unused key.
        limited_identity = await run_in_threadpool(failure_key)
        await run_in_threadpool(
            check_without_counting, AUTH_LOGIN_USER, limited_identity
        )

    user = None
    auth_context: dict[str, Any] = {}
    succeeded = False
    reason_code = "invalid_credentials"
    try:
        user = await authenticate_user(
            username, password, source_ip=source_ip, db=db, record_success=False
        )
        if user is not None:
            reason_code = "identity_or_policy_rejected"
            user = await _landing_row(user, db)
            if account_id is not None:
                user = await run_db_off_loop(
                    lambda: select_authenticated_membership(
                        db, user, account_id=account_id
                    )
                )
            auth_context = await run_db_off_loop(
                lambda: new_authentication(
                    db, user, method="password", source_ip=source_ip
                )
            )
            await run_db_off_loop(lambda: _record_successful_login(db, user, source_ip))
            succeeded = True
        return user, auth_context
    except Exception as exc:
        reason_code = login_failure_reason(exc, method="password")
        raise
    finally:
        if not succeeded and reason_code == "invalid_credentials":
            try:
                await run_in_threadpool(
                    record_rate_limit, AUTH_LOGIN_USER, limited_identity
                )
            except Exception:
                logger.warning("Could not count a failed login for rate limiting")

        def record() -> None:
            subject = user
            if subject is None:
                try:
                    person = crud_person.resolve_login(db, identifier=username)
                except IdentityConflictError:
                    person = None
                subject = login_subject(db, person)
            record_login_event(
                db,
                user=subject,
                method="password",
                succeeded=succeeded,
                reason_code=None if succeeded else reason_code,
                source_ip=source_ip,
            )

        try:
            await run_db_off_loop(record)
        except Exception:
            logger.warning("Authentication audit submission failed")


def _resolve_login_person_id(db: Session, identifier: str) -> str | None:
    """Person id for a login identifier, or None when unknown or ambiguous."""
    try:
        person = crud_person.resolve_login(db, identifier=identifier)
    except IdentityConflictError:
        return None
    except Exception:
        logger.warning("Could not resolve a login identifier for rate limiting")
        return None
    return str(person.id) if person is not None else None


async def _landing_row(user: UserModel, db: Session) -> UserModel:
    """Select an eligible membership and always gate its identity off the loop."""
    from preloop.api.loop_safety import run_db_off_loop

    def select_and_gate() -> UserModel:
        selected = select_login_row(db, user, purpose="login")
        if selected.person_id != user.person_id:
            raise HTTPException(status_code=401, detail="Invalid account selection")
        require_active_identity(db, selected)
        enforce_verified_email(selected, db)
        return selected

    return await run_db_off_loop(select_and_gate)


@router.post(
    "/token",
    response_model=Token,
    dependencies=[Depends(limit_by_ip(AUTH_LOGIN_IP))],
)
async def login_form(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db_session),
    account_id: Annotated[UUID | None, Form()] = None,
) -> Dict[str, str]:
    """Login to get an access token using form data (required for OAuth2 flow).

    Args:
        request: The incoming request object.
        form_data: OAuth2 password request form.

    Returns:
        Access token.

    Raises:
        HTTPException: If the username or password is incorrect, or 403
            ``email_not_verified`` when the deployment requires a verified
            address and this password user has not verified one yet.
    """
    user, auth_context = await _audited_password_login(
        form_data.username,
        form_data.password,
        db,
        get_client_ip(request),
        rate_limit_ip=client_ip_for_rate_limit(request),
        account_id=account_id,
    )
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Create access token with user information
    access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    generation = user_auth_generation(user)
    access_token = create_access_token(
        data={"sub": str(user.id), "scopes": form_data.scopes or []},
        expires_delta=access_token_expires,
        auth_generation=generation,
        auth_context=auth_context,
    )

    # Create refresh token with longer expiration; a fresh login starts a new
    # sliding session window (sat claim).
    refresh_token = create_refresh_token(
        sub=str(user.id),
        scopes=form_data.scopes or [],
        auth_generation=generation,
        auth_context=auth_context,
    )

    mark_auth_success(request, user.id, auth_context)
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "expires_in": ACCESS_TOKEN_EXPIRE_MINUTES * 60,  # in seconds
    }


@router.post(
    "/token/json",
    response_model=Token,
    dependencies=[Depends(limit_by_ip(AUTH_LOGIN_IP))],
)
async def login_json(
    http_request: Request,
    request: LoginRequest,
    db: Session = Depends(get_db_session),
) -> Dict[str, str]:
    """Login to get an access token using JSON data.

    Args:
        http_request: The incoming HTTP request object.
        request: Login request with username and password.

    Returns:
        Access token.

    Raises:
        HTTPException: If the username or password is incorrect, or 403
            ``email_not_verified`` when the deployment requires a verified
            address and this password user has not verified one yet.
    """
    user, auth_context = await _audited_password_login(
        request.username,
        request.password,
        db,
        get_client_ip(http_request),
        rate_limit_ip=client_ip_for_rate_limit(http_request),
        account_id=request.account_id,
    )
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Create access token with user information
    access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    generation = user_auth_generation(user)
    access_token = create_access_token(
        data={"sub": str(user.id), "scopes": []},
        expires_delta=access_token_expires,
        auth_generation=generation,
        auth_context=auth_context,
    )

    # Create refresh token with longer expiration; a fresh login starts a new
    # sliding session window (sat claim).
    refresh_token = create_refresh_token(
        sub=str(user.id),
        scopes=[],
        auth_generation=generation,
        auth_context=auth_context,
    )

    mark_auth_success(http_request, user.id, auth_context)
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "expires_in": ACCESS_TOKEN_EXPIRE_MINUTES * 60,  # in seconds
    }


def _with_session_end_reason(
    db: Session, user: Any, token_data: Any, exc: HTTPException
) -> HTTPException:
    """Add ``X-Session-End-Reason`` when an administrator change ended a session.

    The value is ``sign_in_policy`` or ``sign_in_reset``; the console turns it
    into a notice on the sign-in page. Only a holder of this user's signed
    refresh token sees it, and it never names the administrator or the reason
    they gave.
    """
    from preloop.api.auth.jwt import REFRESH_TOKEN_EXPIRE_DAYS
    from preloop.models.crud.audit_log import session_end_reason

    expires = token_data.claims.get("exp")
    if exc.status_code != status.HTTP_401_UNAUTHORIZED or type(expires) is not int:
        return exc
    issued = datetime.fromtimestamp(expires, UTC) - timedelta(
        days=REFRESH_TOKEN_EXPIRE_DAYS
    )
    reason = session_end_reason(
        db, account_id=user.account_id, user_id=user.id, since=issued
    )
    if reason is None:
        return exc
    return HTTPException(
        status_code=exc.status_code,
        detail=exc.detail,
        headers={**(exc.headers or {}), "X-Session-End-Reason": reason},
    )


@router.post(
    "/refresh",
    response_model=Token,
    dependencies=[Depends(limit_by_ip(AUTH_REFRESH))],
)
def refresh_token(
    request: RefreshRequest,
    http_request: Request,
    db: Session = Depends(get_db_session),
) -> Dict[str, str]:
    """Refresh an access token using a refresh token.

    The refresh token is replaced too. The replaced one keeps working until
    shortly after the new pair is first used, then it is refused.

    Args:
        request: Refresh token request.

    Returns:
        New access token.

    Raises:
        HTTPException: 401 if the refresh token is invalid, revoked, used or
            expired; 503 if the database could not be asked.
    """
    # Get synchronous database session
    session = db

    try:
        # Decode and validate the refresh token
        token_data = decode_token(request.refresh_token)

        # Check if it's a refresh token before touching the database: an
        # access token presented here is always invalid, regardless of user
        # state.
        # A CLI login refresh token (sid claim) rotates only at /oauth/token,
        # where its cli_session row is checked and advanced. Minting console
        # tokens from it here would drop the sid and escape revocation.
        if not token_data.refresh or token_data.sid is not None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid refresh token",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Parse user_id from token
        try:
            user_id = UUID(token_data.sub)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid user ID in token",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Verify user exists and is active using CRUD layer
        user = crud_user.get(session, id=user_id)

        if user is None or not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User not found or inactive",
                headers={"WWW-Authenticate": "Bearer"},
            )

        require_active_identity(session, user)
        from preloop.services.authentication_policy import authorize_authentication

        try:
            reject_stale_token_generation(user, token_data)
            auth_context = authorize_authentication(
                db, user, claims=token_data.claims, purpose="refresh"
            )
        except HTTPException as exc:
            raise _with_session_end_reason(session, user, token_data, exc) from None

        # A session may not outlive the verification requirement either: a
        # user who was signed in when the setting went on stops rotating.
        enforce_verified_email(user, db)

        # Enforce the sliding-session cap: rotation extends the session by
        # REFRESH_TOKEN_EXPIRE_DAYS each time, but the chain as a whole may
        # not outlive MAX_SESSION_DAYS from the original login. Tokens minted
        # before the sat claim existed have no session start; treat this
        # rotation as the start of their session window.
        session_started_at = token_data.session_started_at or datetime.now(UTC)
        session_age = datetime.now(UTC) - session_started_at
        if session_age > timedelta(days=MAX_SESSION_DAYS):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session expired, please sign in again",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Last check, so a token refused above is not used up. Requests that
        # present the same token together are all given the same replacement.
        family, presented_jti = refresh_token_identity(
            request.refresh_token, token_data
        )
        jti = crud_console_session.rotate(
            session,
            session_id=family,
            user_id=user.id,
            presented_jti=presented_jti,
            new_jti=uuid4().hex,
            expires_at=datetime.now(UTC) + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS),
        )
        if jti is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token already used, please sign in again",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Create a new access token
        access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
        generation = user_auth_generation(user)
        access_token = create_access_token(
            data={
                "sub": token_data.sub,
                "scopes": token_data.scopes,
                "fam": str(family),
                "rti": jti,
            },
            expires_delta=access_token_expires,
            auth_generation=generation,
            auth_context=auth_context,
        )

        # Rotate the refresh token, carrying the original session start
        # forward so the 30-day cap survives rotation.
        refresh_token = create_refresh_token(
            sub=token_data.sub,
            scopes=token_data.scopes,
            session_started_at=session_started_at,
            auth_generation=generation,
            auth_context=auth_context,
            family=family,
            jti=jti,
        )

        mark_auth_success(http_request, user.id, auth_context)
        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "expires_in": ACCESS_TOKEN_EXPIRE_MINUTES * 60,  # in seconds
        }
    except (HTTPException, SQLAlchemyTimeoutError):
        raise
    except DATABASE_UNAVAILABLE as exc:
        raise identity_check_unavailable(exc) from exc
    except Exception as e:
        logger.error("Unexpected error refreshing token: %s", type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
            headers={"WWW-Authenticate": "Bearer"},
        )


@router.post("/sessions/revoke-all")
def revoke_all_sessions(
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Dict[str, int]:
    """Revoke every JWT session for the signed-in user.

    Increments ``auth_generation`` so every outstanding access and refresh
    token (including this request's) fails the generation check on the next
    use. Active ``cli_session`` rows are marked revoked in the same commit so
    the CLI session list matches what is enforced. API keys and runner tokens
    are unchanged.
    """
    crud_cli_session.revoke_all(db, user_id=current_user.id, commit=False)
    person = crud_person.resolve_for_membership(db, membership_id=current_user.id)
    person = crud_person.revoke_sessions(db, person_id=person.id)
    return {"auth_generation": person.auth_generation}


@router.post("/logout", response_model=LogoutResponse)
def logout(
    request: Request,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> LogoutResponse:
    """Sign the current console session out on the server.

    The client clears its own tokens whatever this returns. Extensions may
    end server-side state tied to the token and name a same-origin path for
    the client to go to next; without one the client uses its default. Other
    sessions of the user are unaffected (see ``/sessions/revoke-all``).
    """
    claims = _request_jwt_claims(request)
    outcome = account_hooks.run_logout_hook(db, current_user, claims)
    db.commit()
    return LogoutResponse(redirect_url=outcome.redirect_url)


def _request_jwt_claims(request: Request) -> Dict[str, Any]:
    """Return the claims of the request's bearer JWT; empty for API keys."""
    auth_header = request.headers.get("authorization", "")
    scheme, _, token = auth_header.partition(" ")
    if scheme.lower() != "bearer" or "." not in token:
        return {}
    try:
        return decode_token(token.strip()).claims
    except HTTPException:
        return {}


def _request_cli_session_id(request: Request) -> Optional[str]:
    """Return the ``sid`` of the request's bearer JWT, if it has one."""
    auth_header = request.headers.get("authorization", "")
    scheme, _, token = auth_header.partition(" ")
    if scheme.lower() != "bearer" or "." not in token:
        return None
    try:
        return decode_token(token.strip()).sid
    except HTTPException:
        return None


@router.get("/sessions/cli", response_model=List[CliSessionResponse])
def list_cli_sessions(
    request: Request,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> List[CliSessionResponse]:
    """List the signed-in user's active CLI login sessions.

    Each ``preloop auth login`` creates one. Revoked sessions are omitted.
    """
    current_sid = _request_cli_session_id(request)
    return [
        CliSessionResponse(
            id=row.id,
            created_at=row.created_at,
            last_seen_at=row.last_seen_at,
            user_agent=row.user_agent,
            hostname=row.hostname,
            current=str(row.id) == current_sid,
        )
        for row in crud_cli_session.list_active(db, user_id=current_user.id)
    ]


@router.delete("/sessions/cli/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_cli_session(
    session_id: UUID,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> None:
    """Revoke one CLI login session of the signed-in user.

    Its access and refresh tokens are rejected on their next use. Other
    sessions are unaffected.

    Raises:
        HTTPException: 404 when no active session with this id belongs to
            the caller.
    """
    if not crud_cli_session.revoke(db, session_id=session_id, user_id=current_user.id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="CLI session not found"
        )


@router.get("/users/me", response_model=AuthUserResponse)
def read_users_me(
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AuthUserResponse:
    """Get the current user.

    Args:
        current_user: The current user.

    Returns:
        The current user, including the identity fields (id, account_id,
        team_ids) clients need to answer "is this waiting for me?".
    """
    return _build_auth_user_response(current_user, db)


@router.get("/users/me/access")
def read_my_access(
    response: Response,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Show the signed-in member their own effective access and rule sources."""
    from preloop.services.my_access import personal_access

    response.headers["Cache-Control"] = "private, no-store"
    return personal_access(db, current_user)


@router.get("/users/me/servers")
def read_my_servers(
    response: Response,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """List the signed-in member's servers, sign-ins and callable tools."""
    from preloop.services.my_access import personal_servers

    response.headers["Cache-Control"] = "private, no-store"
    return personal_servers(db, current_user)


@router.get("/users/me/servers/{server_id}/tools")
def read_my_server_tools(
    server_id: UUID,
    response: Response,
    query: str = Query("", max_length=255),
    outcome: str = Query("", max_length=64),
    cursor: int = Query(0, ge=0, le=100_000),
    limit: int = Query(50, ge=1, le=50),
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Show what happens when this member calls each tool, and why."""
    from preloop.services.my_access import personal_tools

    response.headers["Cache-Control"] = "private, no-store"
    try:
        return personal_tools(
            db,
            current_user,
            server_id,
            query=query,
            outcome=outcome,
            offset=cursor,
            limit=limit,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.put("/users/me", response_model=AuthUserResponse)
def update_user_me(
    *,
    db: Session = Depends(get_db_session),
    user_update: AuthUserUpdate,
    current_user: UserModel = Depends(get_current_active_user),
) -> AuthUserResponse:
    """Update own user."""
    from preloop.models.crud import crud_person
    from preloop.models.crud.person import (
        IdentityConflictError,
        IdentityUnavailableError,
    )

    changes = user_update.model_dump(exclude_unset=True)
    require_session_profile_edit(current_user, changes)
    if any(changes.get(key) is None for key in ("username", "email") if key in changes):
        raise HTTPException(status_code=422, detail="Username and email cannot be null")
    try:
        crud_person.update_profile(db, membership_id=current_user.id, changes=changes)
    except IdentityConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IdentityUnavailableError as exc:
        raise HTTPException(status_code=401, detail="Identity is unavailable") from exc
    return _build_auth_user_response(current_user, db)


@router.put("/users/me/password", status_code=status.HTTP_204_NO_CONTENT)
def change_current_user_password(
    passwords: PasswordChangeRequest,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> None:
    """Change current user's password."""
    person = require_active_identity(db, current_user, lock=True)
    if not any(
        verify_password(passwords.current_password, password_hash)
        for password_hash in crud_person.list_password_hashes(db, person_id=person.id)
    ):
        raise HTTPException(status_code=400, detail="Incorrect current password")
    crud_person.set_password(
        db,
        membership_id=current_user.id,
        hashed_password=get_password_hash(passwords.new_password),
    )


def _is_account_admin(db: Session, current_user: UserModel) -> bool:
    """Superuser, the account's primary user, or a holder of manage_account."""
    from preloop.utils.permissions import user_holds_permission

    if getattr(current_user, "is_superuser", False):
        return True
    account = crud_account.get(db, id=current_user.account_id)
    if account is not None and str(account.primary_user_id) == str(current_user.id):
        return True
    return user_holds_permission(db, current_user, "manage_account")


def _trusted_upstream_key_context(
    key_data: ApiKeyCreate, current_user: UserModel, db: Session
) -> Optional[Dict[str, Any]]:
    """Validate trusted upstream options and build the key's context data.

    The ``model_gateway:trusted_upstream`` scope lets a key name developers
    in identity headers, so only account admins (``manage_account``) may
    grant it. The upstream secret is stored as a sha256 hash only.

    Raises:
        HTTPException: 403 for a non-admin asking for the scope; 400 when
            trusted upstream options are sent without the scope.
    """
    from preloop.services.gateway_upstream_identity import (
        PER_SUBJECT_BUDGET_CONTEXT_KEY,
        TRUSTED_UPSTREAM_SCOPE,
        UPSTREAM_SECRET_HASH_CONTEXT_KEY,
        hash_upstream_secret,
    )

    trusted = TRUSTED_UPSTREAM_SCOPE in (key_data.scopes or [])
    has_options = (
        key_data.trusted_upstream_secret is not None
        or key_data.per_subject_budget is not None
    )
    if not trusted:
        if has_options:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "trusted_upstream_secret and per_subject_budget require the "
                    f"{TRUSTED_UPSTREAM_SCOPE} scope"
                ),
            )
        return None
    if not _is_account_admin(db, current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Only account admins can grant the {TRUSTED_UPSTREAM_SCOPE} scope",
        )
    context: Dict[str, Any] = {}
    if key_data.trusted_upstream_secret is not None:
        context[UPSTREAM_SECRET_HASH_CONTEXT_KEY] = hash_upstream_secret(
            key_data.trusted_upstream_secret
        )
    if key_data.per_subject_budget is not None:
        context[PER_SUBJECT_BUDGET_CONTEXT_KEY] = (
            key_data.per_subject_budget.model_dump(exclude_none=True)
        )
    return context or None


def _require_admin_for_telemetry_scope(
    key_data: ApiKeyCreate, current_user: UserModel, db: Session
) -> None:
    """Only account admins may grant ``telemetry:ingest`` (issue #1412).

    An ingest key writes usage rows for the whole account, so it is an admin
    credential even though it can reach nothing but the OTLP receiver.

    Raises:
        HTTPException: 403 for a non-admin asking for the scope.
    """
    from preloop.api.auth.key_scopes import TELEMETRY_INGEST_SCOPE

    if TELEMETRY_INGEST_SCOPE not in (key_data.scopes or []):
        return
    if not _is_account_admin(db, current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Only account admins can grant the {TELEMETRY_INGEST_SCOPE} scope",
        )


@router.post(
    "/api-keys",
    response_model=ApiKeyResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_account_step_up("api_key.create"))],
)
def create_api_key(
    key_data: ApiKeyCreate,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ApiKeyResponse:
    """Create a new API key.

    Args:
        key_data: The key creation data.
        current_user: The current authenticated user.

    Returns:
        The created API key details.
    """
    from preloop.api.auth.approval_credentials import DECISION_SCOPE

    if key_data.purpose == "mcp_client":
        key_data = key_data.model_copy(
            update={"scopes": _normalize_runtime_session_scopes(key_data.scopes)}
        )
    if DECISION_SCOPE in key_data.scopes:
        if vars(current_user).get("_auth_api_key") is not None:
            raise HTTPException(403, "Sign in to issue an approval decision key")
        if any(s.startswith("mcp:") or s == "*" for s in key_data.scopes):
            raise HTTPException(400, "Issue a separate key for approval decisions")
    context_data = _trusted_upstream_key_context(key_data, current_user, db)
    if (
        key_data.purpose == "mcp_client"
        and vars(current_user).get("_auth_api_key") is None
    ):
        context_data = {
            **(context_data or {}),
            "interactive_member_id": str(current_user.id),
        }
    _require_admin_for_telemetry_scope(key_data, current_user, db)

    # Generate a secure random key
    alphabet = string.ascii_letters + string.digits
    key_value = "".join(secrets.choice(alphabet) for _ in range(40))

    session = db

    def _is_duplicate_name_for_account_error(err: IntegrityError) -> bool:
        orig = getattr(err, "orig", None)
        diag = getattr(orig, "diag", None)
        constraint_name = getattr(diag, "constraint_name", None)
        if constraint_name == "uix_api_key_account_id_name":
            return True

        msg = str(orig) if orig is not None else str(err)
        return (
            "uix_api_key_account_id_name" in msg
            or "UNIQUE constraint failed: api_key.account_id, api_key.name" in msg
            or ("api_key.account_id" in msg and "api_key.name" in msg)
        )

    try:
        # Create a new API key
        new_key, key_value = crud_api_key.issue(
            session,
            key_value=key_value,
            obj_in={
                "name": key_data.name,
                "scopes": key_data.scopes,
                "account_id": current_user.account_id,
                "user_id": current_user.id,
                "expires_at": key_data.expires_at,
                "context_data": context_data,
            },
        )

        response = ApiKeyResponse(
            id=new_key.id,
            name=new_key.name,
            key=key_value,
            created_at=new_key.created_at,
            expires_at=new_key.expires_at,
            scopes=new_key.scopes,
            user_id=new_key.user_id,
            last_used_at=new_key.last_used_at,
        )
        # The name and the id only. The key is shown once and never recorded.
        log_config_change(
            session,
            user=current_user,
            config_type="api_key",
            action="created",
            new_value={"id": str(response.id), "name": response.name},
        )
        return response
    except IntegrityError as e:
        session.rollback()
        if _is_duplicate_name_for_account_error(e):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="API key with this name already exists",
            )

        logger.error("Integrity error creating API key")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error creating API key",
        )
    except Exception as e:
        session.rollback()
        logger.error("Error creating API key")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error creating API key",
        )


@router.post(
    "/runtime-sessions/token",
    response_model=RuntimeSessionTokenResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_runtime_session_token(
    session_data: RuntimeSessionTokenCreate,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RuntimeSessionTokenResponse:
    """Create a short-lived runtime token bound to a shared runtime session."""
    if session_data.session_source_type not in RUNTIME_SESSION_SOURCE_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Unsupported session_source_type. Expected one of: "
                + ", ".join(sorted(RUNTIME_SESSION_SOURCE_TYPES))
            ),
        )

    normalized_agent_kind = _normalize_runtime_session_agent_kind(
        session_data.agent_kind
    )
    scopes = _normalize_runtime_session_scopes(session_data.scopes)
    allowed_mcp_servers, allowed_mcp_tools = _resolve_runtime_session_tool_restrictions(
        db,
        account_id=current_user.account_id,
        requested_server_names=session_data.allowed_mcp_servers,
        requested_tools=session_data.allowed_mcp_tools,
    )

    now = datetime.now(UTC)
    expires_at = now + timedelta(minutes=session_data.expires_in_minutes)
    runtime_principal_id = (
        session_data.runtime_principal_id or session_data.session_source_id
    )
    runtime_principal_name = (
        session_data.runtime_principal_name
        or session_data.session_reference
        or runtime_principal_id
    )
    existing_managed_agent = crud_managed_agent.get_by_source(
        db,
        account_id=str(current_user.account_id),
        session_source_type=session_data.session_source_type,
        session_source_id=runtime_principal_id,
    )
    if (
        existing_managed_agent is not None
        and existing_managed_agent.lifecycle_state in {"suspended", "decommissioned"}
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Runtime token issuance is blocked for "
                f"{existing_managed_agent.lifecycle_state} agents. "
                "Resume or reenroll the agent first."
            ),
        )
    existing_runtime_session = crud_runtime_session.get_by_source(
        db,
        account_id=current_user.account_id,
        session_source_type=session_data.session_source_type,
        session_source_id=session_data.session_source_id,
    )

    runtime_session = crud_runtime_session.upsert_by_source(
        db,
        account_id=current_user.account_id,
        session_source_type=session_data.session_source_type,
        session_source_id=session_data.session_source_id,
        session_reference=session_data.session_reference,
        runtime_principal_type=session_data.session_source_type,
        runtime_principal_id=runtime_principal_id,
        runtime_principal_name=runtime_principal_name,
        last_activity_at=None
        if session_data.session_source_type in {"claude_code", "codex"}
        and runtime_principal_id == session_data.session_source_id
        else now,
        started_at=now,
        reopen_if_ended=True,
    )
    if session_data.desktop_endpoint_id is not None:
        crud_runtime_session.set_desktop_endpoint(
            db,
            runtime_session=runtime_session,
            desktop_endpoint_id=session_data.desktop_endpoint_id,
        )
    identity = session_data.principal_identity
    managed_agent = crud_managed_agent.upsert_from_runtime_session(
        db,
        account_id=current_user.account_id,
        runtime_session_id=runtime_session.id,
        session_source_type=session_data.session_source_type,
        session_source_id=runtime_principal_id,
        display_name=runtime_principal_name,
        session_reference=session_data.session_reference,
        managed_mcp_servers=allowed_mcp_servers,
        last_seen_at=now,
        owner_user_id=current_user.id,
        enrollment_hostname=identity.hostname if identity else None,
        enrollment_os_user=(
            (identity.os_user or "").strip() or None if identity else None
        ),
        use_default_name=bool(identity and identity.default_name),
        identity_derivation=identity.derivation if identity else None,
        agent_kind=normalized_agent_kind,
    )
    db.commit()
    db.refresh(runtime_session)
    db.refresh(managed_agent)
    crud_managed_agent_enrollment.upsert_runtime_bootstrap(
        db,
        account_id=current_user.account_id,
        agent_id=managed_agent.id,
        created_by_user_id=current_user.id,
        session_source_type=session_data.session_source_type,
        session_source_id=session_data.session_source_id,
        session_reference=session_data.session_reference,
        display_name=managed_agent.display_name,
        managed_mcp_servers=allowed_mcp_servers,
        runtime_session_id=runtime_session.id,
        commit=False,
    )

    api_key, token_value = crud_api_key.create_runtime_key(
        db,
        name=f"Managed Agent {runtime_principal_name} [{runtime_principal_id}]",
        account_id=current_user.account_id,
        user_id=current_user.id,
        scopes=scopes,
        expires_at=expires_at,
        context_data={
            "runtime_session_id": str(runtime_session.id),
            "managed_agent_id": str(managed_agent.id),
            "allowed_mcp_tools": allowed_mcp_tools,
            "allowed_mcp_servers": allowed_mcp_servers,
            "runtime_principal": {
                "type": session_data.session_source_type,
                "id": runtime_principal_id,
                "name": runtime_principal_name,
                "user_id": str(current_user.id),
                "username": current_user.username,
            },
        },
    )

    try:
        from preloop.plugins.base import get_plugin_manager

        plugin_manager = get_plugin_manager()
        audit_service = plugin_manager.get_service("audit_service")
        if audit_service:
            event_name = "created" if existing_runtime_session is None else "updated"
            audit_service.log_runtime_session_event(
                db=db,
                account_id=current_user.account_id,
                runtime_session_id=runtime_session.id,
                event=event_name,
                session_source_type=runtime_session.session_source_type,
                session_source_id=runtime_session.session_source_id,
                session_reference=runtime_session.session_reference,
                runtime_principal_type=runtime_session.runtime_principal_type,
                runtime_principal_id=runtime_session.runtime_principal_id,
                runtime_principal_name=runtime_session.runtime_principal_name,
                api_key_id=api_key.id,
                api_key_name=(
                    f"Runtime Session {session_data.session_source_type}:"
                    f"{session_data.session_source_id}"
                ),
                user_id=current_user.id,
            )
            emit_account_event(
                build_account_event(
                    account_id=str(current_user.account_id),
                    topic=ACCOUNT_TOPIC_AUDIT,
                    event_type="audit_event",
                    payload={
                        "action": f"runtime_session_{event_name}",
                        "runtime_session_id": str(runtime_session.id),
                        "session_source_type": runtime_session.session_source_type,
                        "session_source_id": runtime_session.session_source_id,
                        "session_reference": runtime_session.session_reference,
                        "runtime_principal_type": runtime_session.runtime_principal_type,
                        "runtime_principal_id": runtime_session.runtime_principal_id,
                        "runtime_principal_name": runtime_session.runtime_principal_name,
                        "api_key_id": str(api_key.id),
                        "api_key_name": api_key.name,
                    },
                    runtime_session_id=str(runtime_session.id),
                )
            )
    except Exception:
        logger.debug("Failed to audit runtime session token creation", exc_info=True)

    session_event_type = (
        "runtime_session_created"
        if existing_runtime_session is None
        else "runtime_session_updated"
    )
    emit_account_event(
        build_account_event(
            account_id=str(current_user.account_id),
            topic=ACCOUNT_TOPIC_RUNTIME_SESSIONS,
            event_type=session_event_type,
            payload={
                "runtime_session_id": str(runtime_session.id),
                "session_source_type": runtime_session.session_source_type,
                "session_source_id": runtime_session.session_source_id,
                "session_reference": runtime_session.session_reference,
                "runtime_principal_type": runtime_session.runtime_principal_type,
                "runtime_principal_id": runtime_session.runtime_principal_id,
                "runtime_principal_name": runtime_session.runtime_principal_name,
                "started_at": runtime_session.started_at.isoformat()
                if runtime_session.started_at
                else None,
                "last_activity_at": runtime_session.last_activity_at.isoformat()
                if runtime_session.last_activity_at
                else None,
            },
            runtime_session_id=str(runtime_session.id),
        )
    )
    emit_account_event(
        build_account_event(
            account_id=str(current_user.account_id),
            topic=ACCOUNT_TOPIC_MANAGED_AGENTS,
            event_type=(
                "managed_agent_created"
                if existing_runtime_session is None
                else "managed_agent_updated"
            ),
            payload={
                "agent_id": str(managed_agent.id),
                "runtime_session_id": str(managed_agent.runtime_session_id)
                if managed_agent.runtime_session_id
                else None,
                "display_name": managed_agent.display_name,
                "session_source_type": managed_agent.session_source_type,
                "session_source_id": managed_agent.session_source_id,
                "session_reference": managed_agent.session_reference,
                "managed_mcp_servers": managed_agent.managed_mcp_servers,
                "last_seen_at": managed_agent.last_seen_at.isoformat(),
            },
            runtime_session_id=str(runtime_session.id),
        )
    )

    warnings: List[str] = []
    if not allowed_mcp_tools:
        warnings.append(RUNTIME_SESSION_NO_TOOLS_WARNING)
        logger.warning(
            "Runtime session token minted with zero MCP tools "
            "(managed_agent_id=%s, runtime_session_id=%s, "
            "requested_servers=%d, requested_tools=%d)",
            managed_agent.id,
            runtime_session.id,
            len(session_data.allowed_mcp_servers),
            len(session_data.allowed_mcp_tools),
        )
        try:
            from preloop.models.crud import crud_runtime_session_activity

            crud_runtime_session_activity.log_session_warning(
                db,
                account_id=current_user.account_id,
                runtime_session_id=runtime_session.id,
                code="no_mcp_tools",
                summary=RUNTIME_SESSION_NO_TOOLS_WARNING,
            )
        except Exception:
            db.rollback()
            logger.debug("Failed to record zero-tools session warning", exc_info=True)

    return RuntimeSessionTokenResponse(
        runtime_session_id=runtime_session.id,
        token=token_value,
        expires_at=expires_at,
        session_source_type=runtime_session.session_source_type,
        session_source_id=runtime_session.session_source_id,
        session_reference=runtime_session.session_reference,
        warnings=warnings,
    )


def _resolve_key_scope(
    db: Session, current_user: UserModel, draft: key_reveal.KeyDraft
) -> key_governance.ResolvedScope:
    """Apply the same ownership gate at review and final redemption."""
    if draft.agent_id is not None:
        from preloop.services.member_scope import ensure_can_manage_agent
        from preloop.utils.permissions import ensure_permission_in_oss

        allowed = _resolve_user_permissions(current_user, db)
        if allowed is not None and "manage_own_agents" not in allowed:
            raise HTTPException(403, "Choose an allowed scope.")
        ensure_permission_in_oss(db, current_user, "manage_own_agents")
        ensure_can_manage_agent(db, current_user, draft.agent_id)
    try:
        return key_governance.resolve_scope(
            db,
            user=current_user,
            name=draft.name,
            scopes=draft.scopes,
            agent_id=draft.agent_id,
            tool_set_id=draft.tool_set_id,
        )
    except (PermissionError, LookupError) as exc:
        raise HTTPException(403, "Choose an allowed scope.") from exc
    except ValueError as exc:
        raise HTTPException(409, "Choose a unique key name.") from exc


@router.post("/api-keys/review")
def review_key(
    draft: key_reveal.KeyDraft,
    request: Request,
    response: Response,
    db: Session = Depends(get_db_session),
    current_user: UserModel = Depends(get_current_active_user),
) -> key_reveal.Review:
    """Freeze the final access choice without creating any credentials."""
    session = key_reveal.require_person(request, current_user)
    response.headers["Cache-Control"] = "no-store"
    scope = _resolve_key_scope(db, current_user, draft)
    return key_reveal.Review(
        handle=key_reveal.review("issue:" + scope.version, current_user, session, draft)
    )


@router.post(
    "/api-keys/reveal",
    dependencies=[Depends(require_account_step_up("api_key.create"))],
)
def reveal_key(
    grant: key_reveal.KeyGrant,
    request: Request,
    response: Response,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ApiKeyResponse:
    """Issue and disclose a reviewed credential in exactly one response."""
    session = key_reveal.require_person(request, current_user)
    scope = _resolve_key_scope(db, current_user, grant)
    key_id = key_reveal.verify(
        "issue:" + scope.version, current_user, session, grant, grant.handle
    )
    response.headers["Cache-Control"] = "no-store"
    try:
        key, secret = key_governance.issue_reviewed(
            db,
            user=current_user,
            key_id=key_id,
            name=grant.name,
            days=grant.days,
            scopes=grant.scopes,
            tool_set_id=grant.tool_set_id,
            resolved=scope,
        )
    except (PermissionError, LookupError) as exc:
        raise HTTPException(403, "Choose an allowed scope.") from exc
    except (ValueError, IntegrityError) as exc:
        raise HTTPException(409, "Check the name and review the change again.") from exc
    issued = ApiKeyResponse(
        id=key.id,
        name=key.name,
        key=secret,
        created_at=key.created_at,
        expires_at=key.expires_at,
        scopes=key.scopes,
        user_id=current_user.id,
    )
    # The name and the id only. The key itself is never recorded.
    log_config_change(
        db,
        user=current_user,
        config_type="api_key",
        action="created",
        new_value={"id": str(issued.id), "name": issued.name},
    )
    return issued


@router.get("/api-keys", response_model=List[ApiKeySummary])
def list_api_keys(
    response: Response,
    limit: Optional[int] = Query(
        None, ge=1, le=200, description="Page size. Omit to list every key."
    ),
    offset: int = Query(0, ge=0, description="Rows to skip when paging."),
    q: Optional[str] = Query(
        None, max_length=200, description="Case-insensitive key name search."
    ),
    include_retired: bool = Query(
        True, description="Whether revoked and expired keys are listed."
    ),
    sort: str = Query(
        "-created",
        pattern=r"^-?(name|created|expires)$",
        description="name, created or expires; a leading '-' sorts descending.",
    ),
    current_user: AuthUserResponse = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> List[ApiKeySummary]:
    """List the current user's API keys, optionally one page at a time.

    With ``limit`` the list is paged on the server and the response carries
    ``X-Total-Count`` (rows matching the filters) and ``X-Retired-Count``
    (revoked or expired keys matching the search) headers (#1694). Without
    it every key is returned, as before.

    Args:
        response: The outgoing response, for the count headers.
        limit: Page size, or None for every key.
        offset: Rows to skip.
        q: Name search, applied only when paging.
        include_retired: Whether retired keys are listed, when paging.
        sort: Sort key, when paging.
        current_user: The current authenticated user.
        db: The database session.

    Returns:
        List of API keys.
    """
    session = db

    if limit is None:
        keys = crud_api_key.get_by_user(session, username=current_user.username)
    else:
        keys, total, retired = crud_api_key.page_by_user(
            session,
            username=current_user.username,
            limit=limit,
            offset=offset,
            search=(q or "").strip() or None,
            include_retired=include_retired,
            sort=sort.lstrip("-"),
            descending=sort.startswith("-"),
        )
        response.headers["X-Total-Count"] = str(total)
        response.headers["X-Retired-Count"] = str(retired)
    return _key_summaries(session, current_user, keys)


def _key_summaries(
    session: Session,
    current_user: AuthUserResponse | UserModel,
    keys: list[models.ApiKey],
) -> list[ApiKeySummary]:
    """Project only non-secret fields and batch the activity reads."""
    if not keys:
        return []
    key_ids = [key.id for key in keys]
    recent_start = datetime.now(UTC) - API_KEY_RECENT_WINDOW
    model_calls = crud_api_usage.get_model_call_stats_for_api_keys(
        session,
        account_id=current_user.account_id,
        api_key_ids=key_ids,
        recent_start=recent_start,
    )
    tool_calls = crud_runtime_session_activity.get_tool_call_stats_for_api_keys(
        session,
        account_id=current_user.account_id,
        api_key_ids=key_ids,
        recent_start=recent_start,
    )
    return [
        _build_api_key_summary(
            session,
            key,
            activity=(
                *model_calls.get(key.id, (None, 0)),
                *tool_calls.get(key.id, (None, 0)),
            ),
        )
        for key in keys
    ]


@router.get("/api-keys/inventory/count")
def inventory_counts(
    q: str = Query("", max_length=200),
    state: str = Query("active", pattern="^(active|retired|all)$"),
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, int]:
    """Count the authorized key collection independently of row reads."""
    return crud_api_key.inventory_counts(
        db,
        username=current_user.username,
        account_id=str(current_user.account_id),
        search=q.strip(),
        state=state,
    )


@router.get("/api-keys/inventory")
def inventory(
    response: Response,
    q: str = Query("", max_length=200),
    state: str = Query("active", pattern="^(active|retired|all)$"),
    sort: str = Query("-created", pattern="^-?(name|created|expires)$"),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=50),
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> list[ApiKeySummary]:
    """Read one bounded window, with a lookahead for the continuation."""
    rows, _, _ = crud_api_key.page_by_user(
        db,
        username=current_user.username,
        account_id=str(current_user.account_id),
        search=q.strip(),
        include_retired=state == "all",
        only_retired=state == "retired",
        sort=sort.lstrip("-"),
        descending=sort.startswith("-"),
        offset=offset,
        limit=limit + 1,
        count=False,
    )
    if len(rows) > limit:
        response.headers["X-Next-Cursor"] = str(offset + limit)
    return _key_summaries(db, current_user, rows[:limit])


@router.get("/api-keys/count", response_model=ApiKeyCount)
def count_api_keys(
    current_user: AuthUserResponse = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ApiKeyCount:
    """Count the current user's usable API keys (active, not expired).

    Declared before ``/api-keys/{key_id}`` so the literal path wins.

    Args:
        current_user: The current authenticated user.
        db: The database session.

    Returns:
        The number of usable keys.
    """
    return ApiKeyCount(
        active=crud_api_key.count_usable_by_user(db, username=current_user.username)
    )


@router.get("/api-keys/deleted-in-use", response_model=List[DeletedApiKeyInUse])
def list_deleted_api_keys_in_use(
    current_user: AuthUserResponse = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> List[DeletedApiKeyInUse]:
    """List the current user's deleted keys that something still tries.

    Declared before ``/api-keys/{key_id}`` so the literal path wins.

    Args:
        current_user: The current authenticated user.
        db: The database session.

    Returns:
        At most 20 keys, the one tried last first.
    """
    return [
        DeletedApiKeyInUse(
            id=row.api_key_id,
            name=row.key_name,
            deleted_at=row.deleted_at,
            refused_count=row.refused_count,
            first_refused_at=row.first_refused_at,
            last_refused_at=row.last_refused_at,
        )
        for row in crud_refused_credential.deleted_in_use(
            db, account_id=current_user.account_id, user_id=current_user.id
        )
    ]


@router.get("/api-keys/{key_id}", response_model=ApiKeySummary)
def get_api_key(
    key_id: UUID,
    current_user: AuthUserResponse = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ApiKeySummary:
    """Get a specific API key for the current user.

    Args:
        key_id: The API key ID.
        current_user: The current authenticated user.
        db: The database session.

    Returns:
        The API key summary.
    """
    # Get API key using CRUD layer
    key = crud_api_key.get_by_id_and_user(
        db, key_id=key_id, username=current_user.username
    )
    if key is None:
        raise HTTPException(status_code=404, detail="API key not found")

    return _build_api_key_summary(db, key)


@router.get("/api-keys/{key_id}/activity")
def get_api_key_activity(
    key_id: UUID,
    current_user: AuthUserResponse = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> List[Dict[str, Any]]:
    """Get recent activity for an API key.

    Args:
        key_id: The API key ID.
        current_user: The current authenticated user.
        db: The database session.

    Returns:
        A list of recent API usage logs.
    """
    # Verify ownership
    key = crud_api_key.get_by_id_and_user(
        db, key_id=key_id, username=current_user.username
    )
    if key is None:
        raise HTTPException(status_code=404, detail="API key not found")

    from preloop.models.crud.api_usage import crud_api_usage

    return crud_api_usage.get_gateway_usage_by_api_key(
        db, api_key_id=str(key_id), limit=50
    )


@router.get("/api-keys/{key_id}/gateway-usage/summary")
def get_api_key_gateway_usage_summary(
    key_id: UUID,
    current_user: AuthUserResponse = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
) -> Any:
    """Get gateway usage summary for an API key."""
    key = crud_api_key.get_by_id_and_user(
        db, key_id=key_id, username=current_user.username
    )
    if key is None:
        raise HTTPException(status_code=404, detail="API key not found")

    from preloop.services.model_gateway_usage import ModelGatewayUsageService

    return ModelGatewayUsageService(db).get_api_key_summary(
        api_key=key,
        start_date=start_date,
        end_date=end_date,
    )


@router.get(
    "/api-keys/{key_id}/governance",
    response_model=SubjectGovernanceResponse,
)
def get_api_key_governance(
    key_id: UUID,
    current_user: AuthUserResponse = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SubjectGovernanceResponse:
    key = crud_api_key.get_by_id_and_user(
        db, key_id=key_id, username=current_user.username
    )
    if key is None:
        raise HTTPException(status_code=404, detail="API key not found")
    account = crud_account.get(db, id=current_user.account_id)
    return SubjectGovernanceResponse(
        subject_type=SUBJECT_TYPE_API_KEYS,
        subject_id=str(key_id),
        config=SubjectGovernanceConfig.model_validate(
            get_subject_governance(
                (account.meta_data or {}) if account else {},
                subject_type=SUBJECT_TYPE_API_KEYS,
                subject_id=str(key_id),
            )
        ),
    )


@router.put(
    "/api-keys/{key_id}/governance",
    response_model=SubjectGovernanceResponse,
)
def update_api_key_governance(
    key_id: UUID,
    payload: SubjectGovernanceConfig,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SubjectGovernanceResponse:
    try:
        account = key_governance.update_limits(
            db,
            user=current_user,
            key_id=key_id,
            config=payload.model_dump(),
            sent=payload.model_fields_set,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return SubjectGovernanceResponse(
        subject_type=SUBJECT_TYPE_API_KEYS,
        subject_id=str(key_id),
        config=SubjectGovernanceConfig.model_validate(
            get_subject_governance(
                account.meta_data or {},
                subject_type=SUBJECT_TYPE_API_KEYS,
                subject_id=str(key_id),
            )
        ),
    )


# NOTE: the former GET /api-keys/debug endpoint was removed. It returned
# plaintext API-key values for an arbitrary username with no account scoping or
# superuser check — a cross-account credential-disclosure IDOR waiting for a
# route-ordering change to become reachable. There is no debug substitute;
# operators should use the account-scoped key management endpoints.


@router.delete(
    "/api-keys/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_account_step_up("api_key.delete"))],
)
def delete_api_key(
    key_id: UUID,
    current_user: AuthUserResponse = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> None:
    """Delete an API key.

    Args:
        key_id: The ID of the key to delete.
        current_user: The current authenticated user.

    Raises:
        HTTPException: If the key doesn't exist or doesn't belong to the user.
    """
    try:
        if not crud_api_key.delete_for_owner(
            db,
            key_id=key_id,
            user_id=current_user.id,
            account_id=current_user.account_id,
        ):
            raise HTTPException(status_code=404, detail="API key not found")
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="The key is still referenced and could not be deleted.",
        ) from exc


@router.get("/api-usage", response_model=ApiUsageStatistics)
def get_api_usage(
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    current_user: AuthUserResponse = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ApiUsageStatistics:
    """Get API usage statistics for the current user.

    Counts stored usage records attributed to this user, including gateway
    calls and tracked API mutations. New session GETs for approval lists,
    account gateway summaries, runner notices, approval bypass status and
    kill switch status count only in aggregate traffic. Earlier records
    remain in these totals. Other recorded reads still count.

    When neither date is provided, the window defaults to the last 30 days.
    Endpoint breakdown is capped to the top 50 endpoints by request count.

    Args:
        start_date: Optional start date for filtering.
        end_date: Optional end date for filtering.
        current_user: The current authenticated user.

    Returns:
        API usage statistics.
    """
    stats = crud_api_usage.get_statistics_for_user(
        db,
        username=current_user.username,
        start_date=start_date,
        end_date=end_date,
    )
    return ApiUsageStatistics(**stats)


async def authenticate_user(
    username: str,
    password: str,
    db: Session,
    source_ip: Optional[str] = None,
    *,
    record_success: bool = True,
) -> Optional[UserModel]:
    """Authenticate a user.

    Args:
        username: The username.
        password: The password.
        source_ip: The IP address of the login request (optional).

    Returns:
        The user if authentication is successful, None otherwise.
    """
    from preloop.api.loop_safety import run_db_off_loop

    return await run_db_off_loop(
        lambda: _authenticate_user_sync(
            username, password, db, source_ip, record_success=record_success
        )
    )


def _authenticate_user_sync(
    username: str,
    password: str,
    db: Session,
    source_ip: Optional[str] = None,
    *,
    record_success: bool = True,
) -> Optional[UserModel]:
    """Verify credentials and record login using one sequential worker owner."""
    session = db

    try:
        person = crud_person.resolve_login(session, identifier=username)
    except IdentityConflictError:
        return None
    if person is None or person.identity_status != "active":
        return None
    if not any(
        verify_password(password, password_hash)
        for password_hash in crud_person.list_password_hashes(
            session, person_id=person.id
        )
    ):
        return None
    user = login_membership(session, person)
    if user is None:
        return None
    require_active_identity(session, user)
    if record_success:
        _record_successful_login(session, user, source_ip)
    return user


def _record_successful_login(
    session: Session, user: UserModel, source_ip: Optional[str] = None
) -> None:
    """Record activity and notifications only after authentication completes."""
    import threading
    from datetime import datetime, timezone

    # Capture old last_login before updating (for inactivity notification)
    old_last_login = user.last_login

    # Update last_login timestamp
    user.last_login = datetime.now(timezone.utc)
    session.commit()
    session.refresh(user)

    # Cohort telemetry: record a login event so the 7-day-return launch metric
    # is queryable (last_login is updated in place and keeps no history).
    # NOTE: audit_log is compliance-shaped (append-only, retention/PII rules);
    # a dedicated user_activity_event table is the eventual clean home (deferred).
    try:
        crud_audit_log.log_action(
            session,
            account_id=user.account_id,
            user_id=user.id,
            action="user.login",
            resource_type="user",
            resource_id=str(user.id),
            status="success",
            ip_address=source_ip,
        )
    except Exception:
        logger.debug("Failed to audit user login", exc_info=True)

    # Check if we should notify admins about login after inactivity
    if (
        should_notify_on_login(old_last_login, days_threshold=7)
        and source_ip != "testclient"
    ):
        # Capture string values before creating thread to avoid accessing
        # detached ORM object after session.close() in finally block
        username_str = user.username
        email_str = user.email

        # Run notification in background thread to avoid blocking login
        def send_login_notification():
            try:
                notify_admins_user_login_after_inactivity(
                    username=username_str,
                    email=email_str,
                    last_login=old_last_login,
                    source_ip=source_ip,
                )
            except Exception as e:
                logger.error(f"Failed to send login notification: {type(e).__name__}")

        thread = threading.Thread(target=send_login_notification)
        thread.daemon = True
        thread.start()

    # The audit insert commits and expires user fields. Token construction
    # reads them immediately after this worker returns to the event loop.
    _ = user.id, user.account_id, user.username, user.email, user.is_active


@router.post("/complete-onboarding", response_model=Token)
async def complete_onboarding(
    request: OnboardingRequest,
    db: Session = Depends(get_db_session),
    http_request: Request = None,  # type: ignore[assignment]
) -> Dict[str, str]:
    """Claim the account a completed checkout created.

    The caller must present the single-use claim token from the welcome link.
    That token is what proves the person setting the first password is the
    person who completed the checkout: it is signed by this instance, expires,
    is bound to this account and to the Stripe checkout session that created
    it, and is spent here so the link works exactly once. The ``NEEDS_RESET``
    placeholder password is checked too, but only as a second guard: on its
    own it is not a credential, because an anonymous caller who merely knows
    the address would satisfy it.

    An account whose claim token was never minted or has expired is recovered
    through the ordinary password reset email, which proves the same thing
    this token proves and costs the customer one click.

    Args:
        request: Address, username, password, optional name and the claim
            token from the welcome link.
        db: Database session.

    Returns:
        Access and refresh tokens for the claimed account.

    Raises:
        HTTPException: 400 with one indistinguishable message for every
            failed claim, or 400 when the chosen username is taken.
    """
    session = db

    # Validate the credential before touching the database, and answer every
    # failure identically. Nothing below this point discloses whether an
    # address exists.
    def _refuse_claim() -> HTTPException:
        return HTTPException(status_code=400, detail=INVALID_ONBOARDING_CLAIM_MESSAGE)

    if not request.claim_token:
        raise _refuse_claim()
    try:
        claims = verify_onboarding_claim_token(request.claim_token)
    except TokenError:
        raise _refuse_claim()

    # The address alone can match a row in several accounts; the claim names
    # the account, so the lookup is scoped to it and never picks a row.
    try:
        user = crud_user.get_by_email(
            session, email=request.email, account_id=claims["account_id"]
        )
    except AmbiguousEmailError:
        raise _refuse_claim()
    if not user:
        raise _refuse_claim()
    # The token names the account it opens, so one customer's link cannot
    # claim another customer's account even if both are pending.
    if (claims["email"] or "").lower() != (user.email or "").lower():
        raise _refuse_claim()
    if claims["account_id"] != str(user.account_id):
        raise _refuse_claim()
    # Single use: the stored fingerprint is cleared below, so a replay of the
    # same link finds nothing to compare against.
    stored_hash = user.onboarding_claim_hash
    if not stored_hash or not secrets.compare_digest(
        stored_hash, hash_onboarding_claim_token(request.claim_token)
    ):
        raise _refuse_claim()
    person = crud_person.credential_owner(session, membership_id=user.id)
    if person.hashed_password != "NEEDS_RESET":
        raise _refuse_claim()

    try:
        # Lock/version-check the identity before consuming the account-bound claim.
        person = crud_person.verify_email(
            session,
            person_id=person.id,
            expected_email=claims["email"],
            expected_generation=person.auth_generation,
            commit=False,
        )
        profile_changes = {"username": request.username}
        if request.full_name is not None and request.full_name.strip():
            profile_changes["full_name"] = request.full_name.strip()
        crud_person.update_profile(
            session,
            membership_id=user.id,
            changes=profile_changes,
            commit=False,
        )
        crud_user.consume_onboarding_claim(
            session, user_id=user.id, expected_hash=stored_hash
        )
        crud_person.set_password(
            session,
            membership_id=user.id,
            hashed_password=get_password_hash(request.password),
            expected_generation=person.auth_generation,
            commit=False,
        )
        require_active_identity(session, user)
        from preloop.services.authentication_policy import new_authentication

        auth_context = new_authentication(db, user, method="password")
        session.commit()
    except HTTPException:
        session.rollback()
        raise
    except (IdentityConflictError, IdentityUnavailableError, ValueError):
        session.rollback()
        raise _refuse_claim()

    # Create access and refresh tokens for auto-login
    access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    generation = user_auth_generation(user)
    access_token = create_access_token(
        data={"sub": str(user.id), "scopes": []},
        expires_delta=access_token_expires,
        auth_generation=generation,
        auth_context=auth_context,
    )
    refresh_token = create_refresh_token(
        sub=str(user.id),
        scopes=[],
        auth_generation=generation,
        auth_context=auth_context,
    )

    mark_auth_success(http_request, user.id, auth_context)
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "expires_in": ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    }
