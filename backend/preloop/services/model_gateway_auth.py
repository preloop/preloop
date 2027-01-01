"""Bearer authentication helpers for the model gateway."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import logging
import time
from typing import TYPE_CHECKING, Any, Optional, Sequence

from sqlalchemy.orm import Session

from preloop.api.auth.jwt import (
    get_user_from_token_if_valid_sync,
    _managed_agent_for_api_key,
)
from preloop.api.auth.key_scopes import is_single_purpose_api_key
from preloop.models.crud.managed_agent_auth import ManagedAgentPrincipal
from preloop.models import models
from preloop.models.db.gateway_session import release_gateway_session
from preloop.models.crud import (
    crud_api_key,
    crud_managed_agent,
    crud_managed_agent_ai_model_binding,
    crud_runtime_session,
    crud_user,
)
from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_access_token
from preloop.models.models.managed_agent_ai_model_binding import (
    AUTOREGISTER_CONFIG_KEY_PREFIX,
)
from preloop.services.claude_profile import SeatProfile
from preloop.services.gateway_upstream_identity import GatewaySubjectRef
from preloop.services.gateway_execution import (
    GatewayApiKeySnapshot,
    GatewayOAuthSnapshot,
    GatewayUserSnapshot,
)

if TYPE_CHECKING:
    from preloop.services.model_allowlist import ModelScopePolicy

logger = logging.getLogger(__name__)

# Explicit empty bearer for synthetic gateway contexts that already have a
# resolved ``User`` (internal replay/optimization). ``authenticate_bearer_token``
# treats falsy tokens as unauthenticated; callers must never pass this to that
# path — only to ``ModelGatewayAuthContext`` when the user is already known.
NO_BEARER_TOKEN = ""


@dataclass(frozen=True)
class ModelGatewayAuthContext:
    """Authenticated model gateway request context."""

    token: str
    user: models.User | GatewayUserSnapshot | ManagedAgentPrincipal
    api_key: models.ApiKey | GatewayApiKeySnapshot | None = None
    oauth_access_token: models.OAuthMCPAccessToken | GatewayOAuthSnapshot | None = None
    # Set only for a trusted upstream key (``model_gateway:trusted_upstream``)
    # whose secret matched: the developer the apps gateway named in its
    # identity headers. ``None`` on every other credential.
    gateway_subject: GatewaySubjectRef | None = None
    trusted_upstream: bool = False
    # Set only when the bearer was a customer IdP token (#1414): ``"idp"``
    # and the provider that verified it. ``api_key`` is then the provider's
    # binding key and ``token`` is empty.
    auth_method: str | None = None
    idp_provider_id: Any | None = None
    # Set only when the bearer was a Claude seat's subscription OAuth token
    # from a connected Claude organization (``auth_method="claude_seat"``):
    # the connection, and the seat token the Anthropic passthrough forwards
    # upstream so the request stays on the seat's own subscription.
    claude_org_connection_id: Any | None = None
    seat_oauth_token: str | None = field(default=None, repr=False)
    seat_profile: SeatProfile | None = None

    @property
    def account_id(self) -> Any:
        """Account the credential belongs to.

        An API key is bound to one account for life, so a key-authenticated
        request is attributed to the key's account. User sessions (JWT) and
        OAuth MCP tokens carry no key and fall back to the user's account.
        """
        if self.api_key is not None:
            return self.api_key.account_id
        return self.user.account_id

    @property
    def api_key_id(self) -> Any | None:
        """API key id when the bearer is a key, otherwise ``None``."""
        if self.api_key is None:
            return None
        return self.api_key.id

    @property
    def runtime_session_id(self) -> str | None:
        """Session pinned on the key, when the credential names one.

        The dataclass stores the key, not a session column. A runtime key
        may put ``runtime_session_id`` in ``context_data``; a user token
        and an unpinned key leave this unset, and the caller may name any
        session in the account.
        """
        api_key = self.api_key
        if api_key is None:
            return None
        context = getattr(api_key, "context_data", None)
        if not isinstance(context, dict):
            return None
        value = context.get("runtime_session_id")
        if value is None or value == "":
            return None
        return str(value)

    def snapshot(self) -> ModelGatewayAuthContext:
        """Copy the authenticated identity before its owning worker closes DB."""
        if isinstance(self.user, GatewayUserSnapshot):
            return self
        key = self.api_key
        return ModelGatewayAuthContext(
            # Authentication is complete. No later phase needs the bearer.
            token=NO_BEARER_TOKEN,
            user=GatewayUserSnapshot(
                id=self.user.id,
                account_id=self.user.account_id,
                principal_id=self.user.principal_id
                if isinstance(self.user, ManagedAgentPrincipal)
                else None,
                created_by_user_id=self.user.created_by_user_id
                if isinstance(self.user, ManagedAgentPrincipal)
                else None,
            ),
            api_key=GatewayApiKeySnapshot(
                id=key.id,
                account_id=key.account_id,
                user_id=key.user_id,
                name=key.name,
                context_json=json.dumps(key.context_data or {}),
                scopes=tuple(
                    scope
                    for scope in (getattr(key, "scopes", None) or ())
                    if isinstance(scope, str)
                ),
            )
            if key is not None
            else None,
            oauth_access_token=GatewayOAuthSnapshot(id=self.oauth_access_token.id)
            if self.oauth_access_token is not None
            else None,
            gateway_subject=self.gateway_subject,
            trusted_upstream=self.trusted_upstream,
            auth_method=self.auth_method,
            idp_provider_id=self.idp_provider_id,
            claude_org_connection_id=self.claude_org_connection_id,
            seat_oauth_token=self.seat_oauth_token,
            seat_profile=self.seat_profile,
        )


async def authenticate_bearer_token(
    token: str,
    db: Session,
    *,
    owns_db_session: bool = False,
    allow_ended_runtime_session: bool = False,
    allow_read_only_review: bool = False,
    request_scope: tuple[str, str] | None = None,
) -> Optional[ModelGatewayAuthContext]:
    """Resolve bearer state in one worker, releasing HTTP-owned auth reads.

    HTTP dependencies opt into a detached scalar snapshot so authentication
    cannot hold a connection while the next request phase waits for a worker.
    Internal callers retain their transaction ownership. Credentials and their
    current bindings are checked on every call; this is not an auth cache.
    """
    if not token:
        return None

    from preloop.api.loop_safety import run_db_off_loop

    def authenticate_in_session(session: Session) -> Optional[ModelGatewayAuthContext]:
        user = get_user_from_token_if_valid_sync(
            token,
            session,
            allow_ended_runtime_session=allow_ended_runtime_session,
            allow_read_only_review=allow_read_only_review,
            allow_managed_agent=True,
            request_scope=request_scope,
        )
        if user is not None:
            # A last-use commit may expire the user. Hydrate while this worker
            # still owns the session rather than issuing ORM I/O on the loop.
            _ = user.id, user.account_id, user.username, user.email, user.is_active
        context = _resolve_bearer_context(
            token,
            session,
            user,
            allow_ended_runtime_session=allow_ended_runtime_session,
        )
        return (
            context.snapshot() if owns_db_session and context is not None else context
        )

    # Capture only the engine; dependency cleanup never owns the worker Session.
    bind = db.get_bind() if owns_db_session else None

    def authenticate() -> Optional[ModelGatewayAuthContext]:
        if not owns_db_session:
            return authenticate_in_session(db)
        with Session(bind=bind, expire_on_commit=False) as session:
            context = authenticate_in_session(session)
            release_gateway_session(session)
            return context

    return await run_db_off_loop(authenticate)


def _key_matches_user_account(api_key: Any, user: Any) -> bool:
    """Return whether a key is bound to its owner's account, logging if not.

    ``_authenticate_with_api_key`` enforces the same rule for bearer tokens.
    Context builders that resolve the key row themselves repeat it so no
    gateway path attributes a key's traffic to a foreign account.
    """
    if str(api_key.account_id) == str(user.account_id):
        return True
    logger.warning(
        "Model gateway rejected API key: key account does not match its user's account",
        extra={
            "event": "api_key_account_mismatch",
            "api_key_id": str(api_key.id),
            "user_id": str(user.id),
            "key_account_id": str(api_key.account_id),
            "user_account_id": str(user.account_id),
        },
    )
    return False


def _key_owner_account_differs(db: Session, api_key: Any) -> bool:
    """Return whether a rejected key's owner now sits in another account.

    Used only to name the rejection reason in the gateway diagnostic log.
    """
    if api_key.user_id is None:
        return False
    owner = crud_user.get(db, id=str(api_key.user_id))
    return owner is not None and str(owner.account_id) != str(api_key.account_id)


def _resolve_bearer_context(
    token: str,
    db: Session,
    user: Optional[models.User],
    *,
    allow_ended_runtime_session: bool = False,
) -> Optional[ModelGatewayAuthContext]:
    """Resolve remaining gateway credentials on the session's worker thread.

    Args:
        token: Presented bearer token.
        db: Database session.
        user: User already resolved from the token, if any.
        allow_ended_runtime_session: When false, a key pinned to an ended
            session is rejected. Browser step ingestion passes true so an
            adapter can flush after the run.
    """
    if user:
        api_key = crud_api_key.get_by_key(db, key=token, include_restricted=True)
        # This path never calls enforce_api_key_route_scope. A key whose only
        # scope is report_discovery must not become a gateway principal.
        presented_key = api_key or getattr(user, "_auth_api_key", None)
        if (
            presented_key is not None
            and getattr(presented_key, "requires_machine_authorization", False) is True
        ):
            return None
        presented_context = getattr(presented_key, "context_data", None)
        if is_single_purpose_api_key(presented_key) or (
            isinstance(presented_context, dict)
            and "unattended_enrollment" in presented_context
        ):
            logger.info(
                "Denied device-scoped API key %s on the model gateway",
                getattr(presented_key, "id", None),
            )
            return None
        if api_key is not None:
            if not api_key.is_active or api_key.is_expired:
                return None
            if not _key_matches_user_account(api_key, user):
                return None
            context_data = (
                api_key.context_data if isinstance(api_key.context_data, dict) else {}
            )
            runtime_session_id = context_data.get("runtime_session_id")
            runtime_session = None
            if runtime_session_id:
                runtime_session = crud_runtime_session.get_for_key_authentication(
                    db,
                    account_id=str(api_key.account_id),
                    runtime_session_id=str(runtime_session_id),
                )
                session_ended = (
                    runtime_session is not None and runtime_session.ended_at is not None
                )
                if runtime_session is None or (
                    session_ended and not allow_ended_runtime_session
                ):
                    return None
            managed_agent = _managed_agent_for_api_key(
                db, api_key, runtime_session=runtime_session
            )
            if context_data.get("managed_agent_id") and managed_agent is None:
                return None
            if managed_agent is not None and managed_agent.lifecycle_state != "active":
                return None
        return ModelGatewayAuthContext(token=token, user=user, api_key=api_key)

    # Not a valid user token. If it maps to a known API key, log WHY it was
    # rejected — a revoked durable agent credential (e.g. the managed agent
    # was deleted or suspended) otherwise surfaces only as a generic 401 and
    # is very hard to diagnose in the field.
    rejected_key = crud_api_key.get_by_key(db, key=token, include_restricted=True)
    if rejected_key is not None:
        if getattr(rejected_key, "requires_machine_authorization", False) is True:
            return None
        if not rejected_key.is_active:
            reason = "key is deactivated (agent deleted/suspended or offboarded)"
        elif rejected_key.is_expired:
            reason = "key is expired"
        elif _key_owner_account_differs(db, rejected_key):
            reason = "key account does not match its owner's account"
        else:
            reason = "key binding is invalid (managed agent missing or inactive)"
        logger.warning(
            "Model gateway rejected API key: id=%s reason=%s", rejected_key.id, reason
        )
        return None

    oauth_token = crud_oauth_mcp_access_token.get_by_token(db, token=token)
    if not oauth_token or oauth_token.is_revoked:
        return None
    if oauth_token.expires_at and oauth_token.expires_at < int(time.time()):
        return None

    oauth_user = crud_user.get(db, id=str(oauth_token.user_id))
    if not oauth_user or not oauth_user.is_active:
        return None

    return ModelGatewayAuthContext(
        token=token,
        user=oauth_user,
        oauth_access_token=oauth_token,
    )


def build_runtime_key_auth_context(
    db: Session, *, token: str, api_key_id: str
) -> Optional[ModelGatewayAuthContext]:
    """Build a gateway auth context for an already-minted runtime API key.

    Non-request callers (e.g. the flow orchestrator building an execution
    context) mint a short-lived runtime credential and then need to answer
    "which models may this principal use?" with the same rules the gateway
    applies to a live request.  Resolving the key row and its owning user
    here avoids re-authenticating the plaintext token.

    Args:
        db: Active database session.
        token: Plaintext runtime token minted for the principal.
        api_key_id: Id of the ``ApiKey`` row backing *token*.

    Returns:
        Context carrying the key and its owning user, or ``None`` when the
        key or user cannot be resolved or is not usable.  Callers must treat
        ``None`` as "no principal" and fail closed.
    """
    if not token or not api_key_id:
        return None

    api_key = crud_api_key.get_for_runtime(db, key_id=api_key_id)
    if (
        api_key is None
        or not api_key.is_active
        or api_key.is_expired
        or getattr(api_key, "requires_machine_authorization", False) is True
    ):
        return None

    context = api_key.context_data if isinstance(api_key.context_data, dict) else {}
    if context.get("credential_kind") == "managed_agent_durable":
        from preloop.models.crud.managed_agent_auth import authenticate

        user = authenticate(
            db,
            account_id=api_key.account_id,
            key_id=api_key.id,
            agent_id=context.get("managed_agent_id"),
        )
    else:
        user = (
            crud_user.get(db, id=str(api_key.user_id))
            if api_key.user_id is not None
            else None
        )
    if user is None or not user.is_active:
        return None
    if not _key_matches_user_account(api_key, user):
        return None

    return ModelGatewayAuthContext(token=token, user=user, api_key=api_key)


def resolve_managed_agent_id_for_context(
    db: Session, auth_context: ModelGatewayAuthContext
) -> Optional[str]:
    """Resolve the managed-agent identity behind a gateway principal.

    Args:
        db: Active database session.
        auth_context: Authenticated model gateway request context.

    Returns:
        The managed agent id string when the credential carries one — either
        directly via ``context_data.managed_agent_id`` or indirectly via its
        runtime principal source identity — otherwise ``None``.
    """
    api_key = auth_context.api_key
    context_data = (
        api_key.context_data
        if api_key is not None and isinstance(api_key.context_data, dict)
        else {}
    )
    managed_agent_id = context_data.get("managed_agent_id")
    if managed_agent_id:
        return str(managed_agent_id)

    runtime_principal = context_data.get("runtime_principal") or {}
    session_source_type = runtime_principal.get("type")
    session_source_id = runtime_principal.get("id")
    if not session_source_type or not session_source_id:
        return None

    managed_agent = crud_managed_agent.get_by_source(
        db,
        account_id=str(auth_context.account_id),
        session_source_type=session_source_type,
        session_source_id=session_source_id,
    )
    return str(managed_agent.id) if managed_agent is not None else None


def compute_authorized_model_ids(
    db: Session,
    auth_context: ModelGatewayAuthContext,
    account_models: Sequence[models.AIModel],
) -> frozenset[str]:
    """Compute the ids of ``account_models`` this gateway principal may use.

    The principal-binding rules below decide first. A registered authorizer
    (account hook H4) is then asked about each remaining model with the
    ``model:invoke`` action and can only remove models. With no authorizer
    this is exactly the principal-binding result.

    Args:
        db: Active database session.
        auth_context: Authenticated model gateway request context.
        account_models: Full account model inventory to authorize against.

    Returns:
        Frozen set of authorized ``AIModel`` id strings.
    """
    from preloop.plugins.account_hooks import (
        ACTION_MODEL_INVOKE,
        AuthorizationContext,
        authorize,
        get_authorizer,
    )

    authorized = _principal_authorized_model_ids(db, auth_context, account_models)
    if get_authorizer() is None or not authorized:
        return authorized
    ctx = AuthorizationContext(
        account_id=auth_context.account_id,
        db=db,
        user=auth_context.user,
        principal=auth_context,
    )
    return frozenset(
        str(ai_model.id)
        for ai_model in account_models
        if str(ai_model.id) in authorized
        and authorize(ctx, ACTION_MODEL_INVOKE, ai_model).allowed
    )


def collect_subject_model_policies(
    db: Session, auth_context: ModelGatewayAuthContext
) -> list[ModelScopePolicy]:
    """Model rules of every governance scope of a request.

    Scopes, in order: the owner's agent policy when the agent is consumed
    through a resource share, then the gateway subject on a trusted upstream
    request, the API key, flow and managed agent (``subject_scope_chain``).
    A model must be permitted by all of them.

    Args:
        db: Active database session.
        auth_context: Authenticated model gateway request context.

    Returns:
        One policy per scope that lists or blocks a model. A scope that only
        blocks has an empty ``allowed`` and restricts nothing else.
    """
    from preloop.models.crud import crud_account
    from preloop.models.crud.resource_share import crud_resource_share
    from preloop.services.model_allowlist import SCOPE_SHARING_OWNER
    from preloop.services.subject_governance import (
        SUBJECT_TYPE_MANAGED_AGENTS,
        build_subject_context_from_api_key,
        follows_new_releases,
        get_subject_governance,
        model_scope_policy,
        subject_scope_chain,
    )

    subject_context: dict[str, Any] = (
        build_subject_context_from_api_key(auth_context.api_key)
        if auth_context.api_key
        else {}
    )
    gateway_subject = getattr(auth_context, "gateway_subject", None)
    if gateway_subject is not None:
        subject_context["gateway_subject_id"] = str(gateway_subject.id)
    agent_id = resolve_managed_agent_id_for_context(db, auth_context)
    owner_config = crud_resource_share.shared_agent_governance(
        db, account_id=auth_context.account_id, agent_id=agent_id
    )
    # A shared agent follows only when both accounts let it.
    shared_follow = (
        agent_follows_new_releases(db, auth_context, str(agent_id))
        if owner_config
        else None
    )
    policies: list[Optional[ModelScopePolicy]] = [
        model_scope_policy(
            SCOPE_SHARING_OWNER, owner_config, follow=shared_follow is True
        )
    ]
    account = crud_account.get(db, id=auth_context.account_id)
    if account is not None:
        meta_data = account.meta_data or {}
        for subject_type, subject_id in subject_scope_chain(subject_context):
            config = get_subject_governance(
                meta_data, subject_type=subject_type, subject_id=subject_id
            )
            follow = follows_new_releases(
                meta_data, subject_type=subject_type, config=config
            )
            if shared_follow is not None and (
                subject_type == SUBJECT_TYPE_MANAGED_AGENTS
            ):
                follow = shared_follow
            policies.append(model_scope_policy(subject_type, config, follow=follow))
    return [policy for policy in policies if policy is not None]


def agent_follows_new_releases(
    db: Session, auth_context: ModelGatewayAuthContext, agent_id: str
) -> bool:
    """Whether first use may add a release to an agent's configured models.

    Args:
        db: Active database session.
        auth_context: Authenticated model gateway request context.
        agent_id: The requesting managed agent.

    Returns:
        False when the agent, the account default or the account that shared
        the agent switched newer releases off.
    """
    from preloop.models.crud import crud_account
    from preloop.models.crud.resource_share import crud_resource_share
    from preloop.services.subject_governance import (
        SUBJECT_TYPE_MANAGED_AGENTS,
        follows_new_releases,
        get_subject_governance,
    )

    account = crud_account.get(db, id=auth_context.account_id)
    meta_data = (account.meta_data or {}) if account is not None else {}
    config = get_subject_governance(
        meta_data, subject_type=SUBJECT_TYPE_MANAGED_AGENTS, subject_id=agent_id
    )
    if not follows_new_releases(
        meta_data, subject_type=SUBJECT_TYPE_MANAGED_AGENTS, config=config
    ):
        return False
    owner_config = crud_resource_share.shared_agent_governance(
        db, account_id=auth_context.account_id, agent_id=agent_id
    )
    return owner_config.get("follow_new_releases") is not False


def configured_agent_model_ids(
    bindings: Sequence[models.ManagedAgentAIModelBinding],
    account_models: Sequence[models.AIModel],
) -> set[str]:
    """Intersect active agent bindings with a readable model inventory.

    Args:
        bindings: Active bindings already scoped to the authorized agents.
        account_models: Models whose principal compatibility is being checked.

    Returns:
        Configured model ids; repeated slots and agents are deduplicated.
    """
    return {str(binding.ai_model_id) for binding in bindings} & {
        str(model.id) for model in account_models
    }


def _principal_authorized_model_ids(
    db: Session,
    auth_context: ModelGatewayAuthContext,
    account_models: Sequence[models.AIModel],
) -> frozenset[str]:
    """Ids of ``account_models`` the principal-binding rules allow.

    Authorization rules, in order:

    - User tokens (console-originated calls, no API key and no OAuth MCP
      token) keep full visibility of the account inventory.
    - Subscription-OAuth models (``is_principal_bound_oauth``) are authorized
      ONLY for the managed-agent principal whose id has an active row in
      ``managed_agent_ai_model_binding`` for that model.
    - A managed agent with at least one active binding and no explicit
      ``allowed_models`` allowlist on any governance scope is restricted to
      its configured models: the rows its onboarding bound plus the siblings
      the gateway registered for it. Account-wide BYOK and hosted models are
      not offered to it merely because they exist. Checking models under the
      agent's *Models & spend* replaces this default with the explicit list,
      which the allowlist preflight then enforces.
    - Credentials that resolve to a managed agent with no bindings (custom
      runtimes enrolled through a runtime session token, MCP-only
      enrollments) keep every BYOK / API-key / ambient model, as before.
    - A flow-execution runtime credential (no managed agent) is authorized
      for a subscription-OAuth model only through the owner opt-in: the
      subscription's owner enabled it and owns the flow
      (``subscription_flow_use``). No binding is created or changed.
    - Fail closed: other credentials that resolve to no managed agent —
      legacy gateway keys without ``managed_agent_id`` and OAuth MCP client
      tokens — are never authorized for principal-bound models, and bound
      models with no binding row are authorized for nobody but user tokens.

    Args:
        db: Active database session.
        auth_context: Authenticated model gateway request context.
        account_models: Full account model inventory to authorize against.

    Returns:
        Frozen set of authorized ``AIModel`` id strings.
    """
    all_ids = frozenset(str(ai_model.id) for ai_model in account_models)
    bound_ids = {
        str(ai_model.id)
        for ai_model in account_models
        if bool(getattr(ai_model, "is_principal_bound_oauth", False))
    }

    is_user_token = (
        auth_context.api_key is None and auth_context.oauth_access_token is None
    )
    if is_user_token:
        return all_ids

    authorized = set(all_ids - bound_ids)
    managed_agent_id = resolve_managed_agent_id_for_context(db, auth_context)
    if managed_agent_id is None:
        if bound_ids and auth_context.api_key is not None:
            from preloop.services.subscription_flow_use import (
                owner_flow_authorized_model_ids,
            )

            context_data = auth_context.api_key.context_data
            authorized |= owner_flow_authorized_model_ids(
                db,
                account_id=auth_context.account_id,
                context_data=context_data if isinstance(context_data, dict) else {},
                bound_models=[
                    ai_model
                    for ai_model in account_models
                    if str(ai_model.id) in bound_ids
                ],
            )
        return frozenset(authorized)

    bindings = crud_managed_agent_ai_model_binding.list_for_agent(
        db,
        account_id=str(auth_context.account_id),
        agent_id=managed_agent_id,
    )
    configured_ids = configured_agent_model_ids(bindings, account_models)
    authorized |= configured_ids & bound_ids
    # A binding the gateway added to date a release's first use does not turn an
    # agent that never had configured models into one restricted to them.
    onboarded = any(
        not str(binding.config_key or "").startswith(AUTOREGISTER_CONFIG_KEY_PREFIX)
        for binding in bindings
    )
    if (
        configured_ids
        and onboarded
        # A scope that only blocks models is not a list and opens nothing.
        and not any(
            policy.allowed
            for policy in collect_subject_model_policies(db, auth_context)
        )
    ):
        authorized &= configured_ids
    return frozenset(authorized)
