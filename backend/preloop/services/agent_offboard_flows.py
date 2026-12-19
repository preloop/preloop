"""Plan flow changes before an agent or its subscription leaves service."""

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any, Iterator
from uuid import UUID

from fastapi import HTTPException
from preloop.models import crud, models, schemas
from preloop.plugins.account_hooks import (
    VISIBLE_AI_MODEL,
    VISIBLE_FLOW,
    VISIBLE_MANAGED_AGENT,
    filter_viewable,
)
from preloop.schemas.gateway_usage import (
    OffboardFlow,
    OffboardFlowChoice,
    OffboardFlowPlan,
    OffboardTarget,
)
from preloop.services.agent_control_dispatch import (
    CONTROL_NEW_SESSION_UNSUPPORTED_KINDS,
    SUPPORTED_CONTROL_AGENT_KINDS,
    control_enrollment_verified,
)
from preloop.services.agent_control_presence import AGENT_CONTROL_PRESENCE_TTL
from preloop.services.ai_model_usage_links import can_access_consumers
from preloop.services.built_in_models import built_in_models_enabled
from preloop.services.host_exec import HARNESS_SERVER_FALLBACK_AGENT_TYPE
from preloop.services.hosted_spend_guard import hosted_model_selectable
from preloop.services.model_routing import model_usable_for_agent
from preloop.services.runner_service import unwrap_agent_config
from preloop.services.subscription_flow_use import flow_may_use_subscription
from sqlalchemy.orm import Session


def _model_slots(config: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield the supported nested model selections on a flow."""
    routing = config.get("model_routing")
    for rules in (
        routing.get("rules") if isinstance(routing, dict) else None,
        config.get("model_by_label"),
    ):
        if isinstance(rules, list):
            yield from (rule for rule in rules if isinstance(rule, dict))
    retry = config.get("retry_on_no_progress")
    if isinstance(retry, dict) and retry.get("enabled"):
        yield retry


def _affected_slots(
    config: dict[str, Any], harness: str, ids: set[str], fallback_keys: set[str]
) -> Iterator[tuple[dict[str, Any], str, str]]:
    """Identify the exact nested keys and harnesses a replacement must serve."""
    for slot in _model_slots(config):
        if str(slot.get("ai_model_id")) in ids:
            yield slot, "ai_model_id", str(slot.get("agent_type") or harness)
    if (
        config.get("harness_fallback") == "fallback_server"
        and str(config.get("fallback_model_identifier")) in fallback_keys
    ):
        yield config, "fallback_model_identifier", HARNESS_SERVER_FALLBACK_AGENT_TYPE


def offboard_fallback_keys(
    catalog: list[models.AIModel], ids: set[str]
) -> dict[str, set[str]]:
    """Resolve fallback identifiers in the executor's account-first catalog order."""
    keys = {key: {key} for key in ids}
    seen: set[str] = set()
    for model in catalog:
        if model.account_id is None or not model_usable_for_agent(
            model, HARNESS_SERVER_FALLBACK_AGENT_TYPE
        ):
            continue
        name = model.model_identifier
        if name not in seen and str(model.id) in ids:
            keys[str(model.id)].add(name)
        seen.add(name)
    return keys


def blocks_model_removal(
    db: Session, *, account_id: UUID | str, model: models.AIModel
) -> bool:
    """Keep disabled and wrapped selections, including a named hosted fallback."""
    from preloop.services.runner_service import resolve_fallback_server_model

    model_id = str(model.id)
    if crud.crud_flow.has_unsupported_dependency(
        db, account_id=account_id, model_ids={model_id}, fallback_keys={model_id}
    ):
        return True
    name = model.model_identifier
    if not name or not crud.crud_flow.has_unsupported_dependency(
        db, account_id=account_id, fallback_keys={name}
    ):
        return False
    # Multiple models can share a name. Follow the executor's selection order.
    selected = resolve_fallback_server_model(db, account_id=account_id, wanted=name)
    return selected is not None and selected.id == model.id


AGENT_PAGE_SIZE = 100


def _agent_targets(
    db: Session,
    user: models.User,
    agent: models.ManagedAgent,
    *,
    after: UUID | None,
    target_id: UUID | None,
) -> tuple[list[OffboardTarget], UUID | None]:
    """Page verified new-session targets, reading enrollments in batches."""
    if not can_access_consumers(db, user, "view_agents"):
        return [], None
    result: list[OffboardTarget] = []
    cutoff = (datetime.now(UTC) - AGENT_CONTROL_PRESENCE_TTL).replace(tzinfo=None)
    limit = AGENT_PAGE_SIZE + 1
    while batch := crud.crud_managed_agent.list_offboard_targets(
        db,
        source=agent,
        supported_kinds=SUPPORTED_CONTROL_AGENT_KINDS
        - CONTROL_NEW_SESSION_UNSUPPORTED_KINDS,
        heartbeat_since=cutoff,
        after_id=after,
        target_id=target_id,
        limit=limit,
    ):
        visible = filter_viewable(db, user, VISIBLE_MANAGED_AGENT, batch)
        latest = crud.crud_managed_agent_enrollment.list_latest_by_agents(
            db,
            account_id=str(user.account_id),
            agent_ids=[str(row.id) for row in visible],
        )
        for row in visible:
            picks = latest[str(row.id)]
            if any(
                control_enrollment_verified(enrollment)
                for enrollment in (
                    picks.get("cli_managed_config") or picks.get("any"),
                    picks.get("runtime_plugin_control"),
                )
            ):
                if len(result) == AGENT_PAGE_SIZE:
                    return result, result[-1].id
                result.append(OffboardTarget(id=row.id, name=row.display_name))
        if len(batch) < limit:
            break
        after = batch[-1].id
    return result, None


def _affected_models(
    db: Session, agent: models.ManagedAgent, catalog: list[models.AIModel]
) -> set[str]:
    """Include explicit bindings, legacy enrollment slots, and shared credential rows."""
    from preloop.api.endpoints.account import (
        _managed_agent_configured_models_from_cache,
    )

    agent_id, account_id = str(agent.id), str(agent.account_id)
    bindings = crud.crud_managed_agent_ai_model_binding.list_for_agent(
        db, account_id=account_id, agent_id=agent_id
    )
    latest = None
    if not bindings:
        picks = crud.crud_managed_agent_enrollment.list_latest_by_agents(
            db, account_id=account_id, agent_ids=[agent_id]
        ).get(agent_id, {})
        enrollment = (
            picks.get("cli_managed_config")
            or picks.get("runtime_plugin_control")
            or picks.get("any")
        )
        if enrollment:
            latest = crud.crud_managed_agent_enrollment._to_summary(enrollment)
    ids = {
        str(binding.ai_model_id)
        for binding in _managed_agent_configured_models_from_cache(
            agent_id=agent_id,
            binding_rows=bindings,
            latest_enrollment=latest,
            account_models=catalog,
        )
        if binding.ai_model_id
    }
    for model in catalog:
        meta = model.meta_data or {}
        if any(
            meta.get(key) == agent_id
            for key in (
                "managed_agent_id",
                "onboarding_model_owner",
                "onboarding_subscription_owner",
            )
        ):
            ids.add(str(model.id))
    secrets = {
        model.credentials_secret_id
        for model in catalog
        if str(model.id) in ids and model.credentials_secret_id is not None
    }
    return ids | {
        str(model.id) for model in catalog if model.credentials_secret_id in secrets
    }


def offboard_flows(
    db: Session,
    user: models.User,
    agent: models.ManagedAgent,
    choice: OffboardFlowChoice | None = None,
    *,
    agent_cursor: UUID | None = None,
) -> OffboardFlowPlan:
    """Preview dependencies or apply the reviewed choice within the caller's transaction."""
    catalog = crud.crud_ai_model.get_selectable_for_account(
        db, account_id=user.account_id, include_built_in=built_in_models_enabled()
    )
    ids = _affected_models(db, agent, [row for row in catalog if row.account_id])
    fallback_keys = set().union(*offboard_fallback_keys(catalog, ids).values())
    if crud.crud_flow.has_unsupported_dependency(
        db,
        account_id=user.account_id,
        agent_id=agent.id,
        model_ids=ids,
        fallback_keys=fallback_keys,
    ):
        raise HTTPException(409, "The agent or one of its models is still in use.")
    flows = crud.crud_flow.list_offboard_dependencies(
        db,
        account_id=user.account_id,
        agent_id=agent.id,
        model_ids=ids,
        fallback_keys=fallback_keys,
        for_update=choice is not None,
    )
    visible = (
        filter_viewable(db, user, VISIBLE_FLOW, flows)
        if can_access_consumers(db, user, "view_flows")
        else []
    )
    plan = OffboardFlowPlan(
        handback_pending=any(
            str(model.id) in ids and model.credentials_status == "return_pending"
            for model in catalog
        ),
        flows=[],
        models=[],
        agents=[],
        hidden_flows=len(flows) - len(visible),
        can_edit=len(visible) == len(flows)
        and can_access_consumers(db, user, "edit_flows"),
    )
    harnesses: set[str] = set()
    model_flows = []
    for flow in visible:
        config = unwrap_agent_config(flow.agent_config) or {}
        if not isinstance(config, dict):
            config = {}
        uses_agent = config.get("target_agent_id") == str(agent.id)
        selected = {
            harness
            for _, _, harness in _affected_slots(
                config, flow.agent_type, ids, fallback_keys
            )
        }
        if str(flow.ai_model_id) in ids:
            selected.add(flow.agent_type)
        if selected:
            model_flows.append(flow)
            harnesses.update(selected)
        plan.flows.append(
            OffboardFlow(
                id=flow.id,
                name=flow.name,
                uses_agent=uses_agent,
                uses_model=bool(selected),
                is_enabled=flow.is_enabled,
            )
        )
    plan.flows.sort(key=lambda row: (row.name.casefold(), row.id))
    need_targets = plan.can_edit and (choice is None or choice.action == "retarget")
    if need_targets and any(row.uses_agent for row in plan.flows):
        plan.agents, plan.next_agent_cursor = _agent_targets(
            db,
            user,
            agent,
            after=agent_cursor,
            target_id=choice.agent_id if choice else None,
        )
    if (
        need_targets
        and model_flows
        and can_access_consumers(db, user, "view_ai_models")
    ):
        for model in filter_viewable(db, user, VISIBLE_AI_MODEL, catalog):
            if (
                str(model.id) not in ids
                and hosted_model_selectable(model)
                and model.credentials_status in {None, "active"}
                and all(model_usable_for_agent(model, harness) for harness in harnesses)
                and (
                    not model.is_principal_bound_oauth
                    or all(
                        flow_may_use_subscription(db, flow, model)
                        for flow in model_flows
                    )
                )
            ):
                plan.models.append(OffboardTarget(id=model.id, name=model.name))
        plan.models.sort(key=lambda row: (row.name.casefold(), row.id))
    if choice is None:
        return plan
    _apply_choice(db, user, agent, choice, plan, visible, ids, fallback_keys)
    return plan


def _apply_choice(
    db: Session,
    user: models.User,
    agent: models.ManagedAgent,
    choice: OffboardFlowChoice,
    plan: OffboardFlowPlan,
    visible: list[models.Flow],
    ids: set[str],
    fallback_keys: set[str],
) -> None:
    """Validate the choice against the locked flows and flush their updates."""
    if not plan.can_edit:
        raise HTTPException(403, "Editing every affected flow requires permission")
    if {row.id for row in plan.flows} != choice.flow_ids:
        raise HTTPException(
            409, "The affected flows changed. Review the offboard choices again."
        )
    if choice.action == "retarget":
        for required, target, options in (
            (any(row.uses_agent for row in plan.flows), choice.agent_id, plan.agents),
            (any(row.uses_model for row in plan.flows), choice.model_id, plan.models),
        ):
            if required and target not in {row.id for row in options}:
                raise HTTPException(
                    422, "Select an eligible replacement for each affected target"
                )
    for flow in visible:
        if choice.action == "disable":
            patch = schemas.FlowUpdate(is_enabled=False)
        else:
            from preloop.api.endpoints.flows import prepare_flow_update

            document = deepcopy(flow.agent_config or {})
            config = unwrap_agent_config(document)
            if not isinstance(config, dict):
                config = {}
            if config.get("target_agent_id") == str(agent.id):
                config["target_agent_id"] = str(choice.agent_id)
            for slot, key, _ in _affected_slots(
                config, flow.agent_type, ids, fallback_keys
            ):
                slot[key] = str(choice.model_id)
            patch = schemas.FlowUpdate()
            if document != (flow.agent_config or {}):
                patch.agent_config = document
            if str(flow.ai_model_id) in ids:
                patch.ai_model_id = choice.model_id
            prepare_flow_update(db=db, flow=flow, flow_in=patch, current_user=user)
        crud.crud_flow.update(
            db, db_obj=flow, flow_in=patch, account_id=user.account_id, commit=False
        )
        crud.crud_audit_log.log_action(
            db,
            account_id=user.account_id,
            user_id=user.id,
            action="flow_updated",
            resource_type="flow",
            resource_id=str(flow.id),
            status="success",
            details={
                "offboard_agent_id": str(agent.id),
                "offboard_action": choice.action,
            },
            commit=False,
        )
