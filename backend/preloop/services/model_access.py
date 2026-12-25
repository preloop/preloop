"""Explain and record what the model rules decided for one caller."""

from __future__ import annotations

import logging
from typing import Any, Iterable, Optional, cast

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_ai_model,
    crud_audit_log,
    crud_managed_agent_ai_model_binding,
)
from preloop.models.models.managed_agent_ai_model_binding import (
    AUTOREGISTER_CONFIG_KEY_PREFIX,
)
from preloop.schemas.subject_governance import AgentModelAccess, ModelAccessState
from preloop.services.model_allowlist import (
    REASON_BLOCKED,
    REASON_LISTED,
    REASON_NEWER_RELEASE,
    REASON_NO_LIST,
    REASON_PINNED,
    SCOPE_SHARING_OWNER,
    ModelDecision,
    ModelDenial,
    ModelScopePolicy,
    evaluate_policies,
    format_model_not_allowed_detail,
    requested_model_label,
)
from preloop.services.model_gateway_auth import (
    ModelGatewayAuthContext,
    collect_subject_model_policies,
    compute_authorized_model_ids,
)
from preloop.services.model_release import ModelRelease, parse_release
from preloop.services.model_runtime_resolver import (
    effective_gateway_alias,
    gateway_model_alias_candidates,
    resolve_ai_model_runtime,
)
from preloop.services.subject_governance import (
    SUBJECT_TYPE_MANAGED_AGENTS,
    follows_new_releases,
    get_subject_governance,
    model_scope_policy,
)

logger = logging.getLogger(__name__)

AUDIT_RELEASE_ADMITTED = "ai_model_release_admitted"


def _best_first(
    usable: Iterable[models.AIModel], wanted: Optional[ModelRelease]
) -> list[str]:
    """Order aliases with the wanted family first, newest release first."""
    family: list[tuple[tuple[int, ...], str]] = []
    others: list[str] = []
    for model in usable:
        alias = resolve_ai_model_runtime(model).model_gateway_model_alias
        if not alias:
            continue
        release = parse_release(model.provider_name, model.model_identifier)
        if wanted and release and release.same_family(wanted):
            family.append((release.version, alias))
        else:
            others.append(alias)
    family.sort(key=lambda item: item[0], reverse=True)
    return [alias for _version, alias in family] + others


def build_model_denial(
    db: Session,
    auth_context: ModelGatewayAuthContext,
    ai_model: models.AIModel,
    requested_model: object,
    decision: ModelDecision,
) -> ModelDenial:
    """Describe a refusal with the models this credential can use instead.

    Args:
        db: Active database session.
        auth_context: Authenticated model gateway request context.
        ai_model: The refused model.
        requested_model: The raw ``model`` value from the request.
        decision: The refusal.

    Returns:
        The refusal, with the same models the listing endpoints return.
    """
    policies = collect_subject_model_policies(db, auth_context)
    inventory = crud_ai_model.get_all_for_account(
        db, account_id=auth_context.account_id
    )
    authorized = compute_authorized_model_ids(db, auth_context, inventory)
    release = parse_release(ai_model.provider_name, ai_model.model_identifier)
    usable = _best_first(
        (
            model
            for model in inventory
            if str(model.id) in authorized
            and resolve_ai_model_runtime(model).model_gateway_enabled
            and evaluate_policies(
                policies, model, gateway_model_alias_candidates(model)
            ).allowed
        ),
        release,
    )
    return ModelDenial(
        message=format_model_not_allowed_detail(
            requested_model_label(ai_model, requested_model),
            usable,
            reason=decision.reason,
            policy=decision.policy,
            release=release,
        ),
        reason=decision.reason,
        scope_type=(
            decision.policy.scope_type
            if decision.policy
            else SUBJECT_TYPE_MANAGED_AGENTS
        ),
        allowed_models=tuple(usable),
    )


def agent_model_access(
    db: Session,
    *,
    account: models.Account,
    agent_id: str,
    owner_config: Optional[dict[str, Any]] = None,
) -> tuple[bool, list[AgentModelAccess]]:
    """List how the model rules treat every model an agent could reach.

    Args:
        db: Active database session.
        account: Account whose rules are shown.
        agent_id: The managed agent.
        owner_config: Policy of the account that shared the agent, if any.

    Returns:
        Whether the agent follows new releases, and one row per model it is
        permitted or that is blocked for it. Models it may not use for any
        other reason are left out.
    """
    config = get_subject_governance(
        account.meta_data or {},
        subject_type=SUBJECT_TYPE_MANAGED_AGENTS,
        subject_id=agent_id,
    )
    # Both accounts must follow, as in ``agent_follows_new_releases``.
    follow = (
        follows_new_releases(
            account.meta_data or {},
            subject_type=SUBJECT_TYPE_MANAGED_AGENTS,
            config=config,
        )
        and (owner_config or {}).get("follow_new_releases") is not False
    )
    policies: list[ModelScopePolicy] = [
        policy
        for policy in (
            model_scope_policy(SUBJECT_TYPE_MANAGED_AGENTS, config, follow=follow),
            model_scope_policy(SCOPE_SHARING_OWNER, owner_config or {}, follow=follow),
        )
        if policy is not None
    ]
    bindings = {
        str(binding.ai_model_id): binding
        for binding in crud_managed_agent_ai_model_binding.list_for_agent(
            db, account_id=str(account.id), agent_id=agent_id
        )
    }
    only_configured = any(
        not is_autoregistered(binding) for binding in bindings.values()
    ) and not any(policy.allowed for policy in policies)
    rows: list[AgentModelAccess] = []
    for model in crud_ai_model.get_all_for_account(db, account_id=account.id):
        binding = bindings.get(str(model.id))
        if binding is None and (only_configured or model.is_principal_bound_oauth):
            continue
        alias = effective_gateway_alias(model)
        if not alias:
            continue
        decision = evaluate_policies(
            policies, model, gateway_model_alias_candidates(model)
        )
        state = decision.reason
        if state == REASON_NO_LIST:
            state = (
                REASON_NEWER_RELEASE
                if binding is not None and is_autoregistered(binding)
                else "configured"
            )
        if state not in {
            REASON_LISTED,
            REASON_PINNED,
            REASON_NEWER_RELEASE,
            REASON_BLOCKED,
            "configured",
        }:
            continue
        rows.append(
            AgentModelAccess(
                ai_model_id=str(model.id),
                alias=alias,
                state=cast(ModelAccessState, state),
                via_entry=(
                    decision.via_entry
                    if decision.reason == REASON_NEWER_RELEASE
                    else None
                ),
                first_used_at=binding.first_seen_at if binding is not None else None,
            )
        )
    return follow, rows


def is_autoregistered(binding: models.ManagedAgentAIModelBinding) -> bool:
    """Whether the gateway, not onboarding, created an agent's binding."""
    return str(binding.config_key or "").startswith(AUTOREGISTER_CONFIG_KEY_PREFIX)


def _restore_session(db: Session) -> None:
    """Make the request's Session usable again after a failed write."""
    try:
        db.rollback()
    except SQLAlchemyError as exc:
        logger.warning("Session rollback failed error_type=%s", type(exc).__name__)


def bind_admitted_release(
    db: Session,
    auth_context: ModelGatewayAuthContext,
    *,
    agent_id: str,
    ai_model: models.AIModel,
) -> bool:
    """Bind an agent to a release the rule admitted, once.

    The binding dates the first use. It is also what makes the audit event
    happen once per agent and model.

    Args:
        db: Active database session.
        auth_context: Authenticated model gateway request context.
        agent_id: The requesting managed agent.
        ai_model: The admitted model.

    Returns:
        True when this call created or reactivated the binding.
    """
    account_id = str(auth_context.account_id)
    model_id = str(ai_model.id)
    try:
        if any(
            str(binding.ai_model_id) == model_id
            for binding in crud_managed_agent_ai_model_binding.list_for_agent(
                db, account_id=account_id, agent_id=agent_id
            )
        ):
            return False
        identifier = (ai_model.model_identifier or "").strip()
        with db.begin_nested():
            crud_managed_agent_ai_model_binding.ensure_active_binding(
                db,
                account_id=account_id,
                agent_id=agent_id,
                ai_model_id=model_id,
                gateway_alias=effective_gateway_alias(ai_model) or identifier,
                config_key=f"{AUTOREGISTER_CONFIG_KEY_PREFIX}{identifier}",
                commit=False,
            )
        db.commit()
    except (SQLAlchemyError, ValueError):
        _restore_session(db)
        logger.warning(
            "gateway_release_binding_failed account=%s agent=%s model=%s",
            account_id,
            agent_id,
            model_id,
        )
        return False
    return True


def audit_admitted_release(
    db: Session,
    auth_context: ModelGatewayAuthContext,
    *,
    agent_id: str,
    ai_model: models.AIModel,
    requested_model: Optional[str],
    via_entry: Optional[str],
    row_created: bool = False,
    upstream_verification: Optional[str] = None,
) -> None:
    """Record that an agent started using a release nobody listed.

    Args:
        db: Active database session.
        auth_context: Authenticated model gateway request context.
        agent_id: The requesting managed agent.
        ai_model: The admitted model.
        requested_model: The client's spelling.
        via_entry: The listed release behind the admission, if there is a list.
        row_created: Whether the request also added the model to the catalog.
        upstream_verification: What the provider answered about the id.
    """
    from preloop.services.model_pricing import estimate_ai_model_usage_cost

    release = parse_release(ai_model.provider_name, ai_model.model_identifier)
    try:
        price = estimate_ai_model_usage_cost(
            ai_model, prompt_tokens=1000, completion_tokens=1000, total_tokens=2000
        )
        with db.begin_nested():
            crud_audit_log.log_action(
                db,
                account_id=auth_context.account_id,
                action=AUDIT_RELEASE_ADMITTED,
                resource_type="ai_model",
                resource_id=str(ai_model.id),
                status="success",
                acting_agent_id=agent_id,
                details={
                    "actor_type": "system",
                    "managed_agent_id": agent_id,
                    "ai_model_id": str(ai_model.id),
                    "model_alias": effective_gateway_alias(ai_model),
                    "requested_model": requested_model,
                    "provider_group": release.group if release else None,
                    "family": release.family if release else None,
                    "version": list(release.version) if release else None,
                    "via_entry": via_entry,
                    "credential_kind": (
                        "subscription"
                        if ai_model.is_principal_bound_oauth
                        else "api_key"
                    ),
                    "upstream_verification": upstream_verification,
                    "row_created": row_created,
                    "price_known": price is not None,
                },
                commit=False,
            )
        db.commit()
    except Exception as exc:  # noqa: BLE001 - an audit fault must not fail the request
        _restore_session(db)
        logger.warning(
            "Audit of an admitted release failed error_type=%s", type(exc).__name__
        )
