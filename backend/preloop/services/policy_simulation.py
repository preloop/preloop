"""Read-only policy simulation using the firewall's decision cores."""

import time
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from preloop.models import models
from preloop.models.crud import (
    crud_ai_model,
    crud_mcp_server,
    crud_tool_access_rule,
    crud_tool_configuration,
)
from preloop.models.schemas.grant_introspection import GrantSample, IntrospectionConfig
from preloop.services.grant_introspection import grant_denial_reason
from preloop.services.model_content_policy import evaluate_model_io, load_model_io_rules
from preloop.services.policy import load_policy_from_string
from preloop.services.policy.loader import _detect_condition_type
from preloop.services.policy_evaluator import (
    _also_matched_rule_ids,
    _evaluate_loaded_access_rules,
    evaluate_policy,
)
from preloop.services.sensitive_data.policy_store import (
    detector_config_from,
    load_sensitive_data_config,
)
from preloop.services.sensitive_data.tool_policy import (
    compile_model_io_rules,
    evaluate_tool_target,
)


class DraftToolRule(BaseModel):
    """Unsaved rule with the same actions as a tool access rule."""

    action: Literal["allow", "deny", "require_approval"]
    condition_expression: str | None = Field(None, max_length=10000)
    condition_type: Literal["simple", "cel"] = "simple"
    description: str | None = Field(None, max_length=10000)
    is_enabled: bool = True


class PolicyEvaluationRequest(BaseModel):
    """One sample tool call and exactly one policy source."""

    name: str = Field(min_length=1, max_length=255)
    server: str = Field("builtin", min_length=1, max_length=255)
    args: dict[str, Any] = Field(default_factory=dict)
    context: dict[str, Any] = Field(default_factory=dict)
    draft_rule: DraftToolRule | None = None
    #: Test the draft inside the tool's stored, ordered rules, as it would
    #: run once saved: an earlier live rule can decide the call first.
    draft_with_stored_rules: bool = False
    #: The stored rule the draft edits; it takes that rule's place. A draft
    #: without one is new. Without an explicit position it goes last.
    draft_rule_id: str | None = Field(None, max_length=64)
    draft_index: int | None = Field(None, ge=0)
    draft_configuration_id: UUID | None = None
    draft_yaml: str | None = Field(None, max_length=1000000)
    stored: bool = False
    model_target: Literal["model.request", "model.response"] = "model.request"
    model_text: str | None = Field(None, max_length=100000)
    grant: GrantSample | None = None

    @model_validator(mode="after")
    def validate_source(self) -> "PolicyEvaluationRequest":
        """Avoid silently choosing between conflicting sources."""
        if (
            sum([self.stored, self.draft_rule is not None, self.draft_yaml is not None])
            != 1
        ):
            raise ValueError("Provide exactly one of stored, draft_rule or draft_yaml")
        return self


class RuleCheck(BaseModel):
    """Condition result in evaluation order, including fail-closed errors."""

    id: str
    expression: str | None = None
    matched: bool
    error: str | None = None


class PolicyEvaluationResponse(BaseModel):
    """Simulation outcome; never dispatches a tool or creates an approval."""

    decision: str
    matched_rule: str | None = None
    description: str | None = None
    checked_rules: list[RuleCheck] = Field(default_factory=list)
    also_matched_rule_ids: list[str] = Field(default_factory=list)
    sensitive_data_decision: str | None = None
    model_decision: str | None = None


def _place_draft_rule(
    stored_rules: list[Any],
    draft_rules: list[Any],
    draft_rule_id: str | None,
    draft_index: int | None = None,
) -> list[Any]:
    """Put the draft where it will run once saved.

    An explicit index places the draft among its siblings. Otherwise an
    edited rule keeps its place and a new rule is appended. A disabled draft
    (``draft_rules`` empty) removes the rule it edits, as saving it disabled would.
    """
    if draft_index is not None:
        siblings = [rule for rule in stored_rules if str(rule.id) != draft_rule_id]
        if draft_index > len(siblings):
            raise ValueError("The selected rule position is unavailable.")
        return siblings[:draft_index] + draft_rules + siblings[draft_index:]
    placed: list[Any] = []
    replaced = False
    for rule in stored_rules:
        if draft_rule_id is not None and str(rule.id) == draft_rule_id:
            placed.extend(draft_rules)
            replaced = True
            continue
        placed.append(rule)
    if not replaced:
        placed.extend(draft_rules)
    return placed


async def simulate_policy(
    request: PolicyEvaluationRequest,
    *,
    db: Session,
    account_id: UUID,
    user_id: UUID,
) -> PolicyEvaluationResponse:
    """Use the production matchers with recording explicitly disabled.

    A model sample is separate from tool arguments: model-I/O rules do not
    run against a serialized tool call in production either.
    """
    policy = None
    config = None
    rules: list[Any] = []
    trace: list[dict[str, Any]] = []
    context = {
        **request.context,
        "tool_name": request.name,
        "args": request.args,
        "user_id": str(user_id),
        "account_id": str(account_id),
        "execution_id": None,
        "trigger_event": {},
    }
    if request.draft_yaml is not None:
        policy, validation = load_policy_from_string(request.draft_yaml)
        if policy is None:
            raise ValueError("; ".join(error.message for error in validation.errors))
        tools = [
            t
            for t in policy.tools or []
            if t.name == request.name and t.source == request.server
        ]
        if len(tools) > 1:
            raise ValueError("More than one draft tool has this server and name")
        tool = tools[0] if tools else None
        config = models.ToolConfiguration(
            id=uuid4(),
            approval_workflow_id=tool.approval_workflow if tool else None,
        )
        for index, condition in enumerate(tool.conditions or [] if tool else []):
            rules.append(
                models.ToolAccessRule(
                    id=f"draft-{index + 1}",
                    priority=index,
                    action=condition.action,
                    condition_expression=condition.expression,
                    condition_type=condition.condition_type,
                    description=condition.description,
                    is_enabled=True,
                    approval_workflow_id=None,
                )
            )
        if tool and not tool.enabled:
            return PolicyEvaluationResponse(
                decision="deny", description="Tool disabled in draft policy"
            )
    elif request.draft_rule is not None:
        config = models.ToolConfiguration(id=uuid4(), approval_workflow_id=None)
        if request.draft_rule.is_enabled:
            rules = [
                models.ToolAccessRule(
                    id="draft-1",
                    priority=0,
                    approval_workflow_id=None,
                    **request.draft_rule.model_dump(),
                )
            ]

    sensitive_config = (
        policy.sensitive_data
        if policy
        else await run_in_threadpool(
            load_sensitive_data_config, db, account_id, strict=True
        )
        if request.stored
        else None
    )
    detector_config = detector_config_from(sensitive_config)
    sensitive = await run_in_threadpool(
        evaluate_tool_target,
        config=sensitive_config,
        detector_config=detector_config,
        target="tool.args",
        payload=request.args,
        tool_name=request.name,
        server_name=request.server,
        managed_agent_id=request.context.get("managed_agent_id"),
        record=False,
    )
    from preloop.services.policy_evaluator import EXTRA_BINDINGS_KEY

    bindings: dict[str, Any] = {}
    if sensitive.scan:
        bindings["pii"] = sensitive.scan.bindings()
    if request.grant is not None:
        bindings["grant"] = request.grant.model_dump()
    context[EXTRA_BINDINGS_KEY] = bindings
    declared_server = (
        next(
            (
                server
                for server in policy.mcp_servers or []
                if server.name == request.server
            ),
            None,
        )
        if policy is not None
        else None
    )
    server = (
        await run_in_threadpool(
            crud_mcp_server.get_by_name,
            db,
            name=request.server,
            account_id=str(account_id),
        )
        if declared_server is None and request.server != "builtin"
        else None
    )
    auth_config = (
        declared_server.auth_config
        if declared_server is not None
        else getattr(server, "auth_config", None)
    )
    server_introspection = (
        auth_config.get("introspection") if isinstance(auth_config, dict) else None
    )
    if server_introspection is not None:
        if request.grant is None:
            raise ValueError(
                "Provide a synthetic grant sample for introspection simulation"
            )
        reason = grant_denial_reason(
            bindings["grant"],
            IntrospectionConfig.model_validate(server_introspection),
            now=time.time(),
        )
        if reason:
            return PolicyEvaluationResponse(decision="deny", description=reason)

    if request.draft_rule is not None and request.draft_with_stored_rules:
        if request.draft_configuration_id is not None:
            current = await run_in_threadpool(
                crud_tool_configuration.get,
                db,
                id=str(request.draft_configuration_id),
                account_id=str(account_id),
            )
            if (
                current is None
                or current.tool_name != request.name
                or (
                    current.tool_source == "mcp"
                    and (server is None or current.mcp_server_id != server.id)
                )
                or (
                    current.tool_source != "mcp"
                    and current.tool_source != request.server
                )
            ):
                raise ValueError("The original tool configuration is unavailable.")
            selected = [current]
        elif request.server == "builtin" or server is not None:
            selected = await run_in_threadpool(
                crud_tool_configuration.get_for_server,
                db,
                account_id=str(account_id),
                tool_name=request.name,
                mcp_server_id=str(server.id) if server is not None else None,
            )
        else:
            selected = []
        positioned = request.draft_index is not None
        if positioned and len(selected) > 1:
            raise ValueError("Stored configuration is ambiguous for this tool.")
        stored_rules = []
        if len(selected) == 1:
            config = selected[0]
            if positioned and config.is_enabled is False:
                return PolicyEvaluationResponse(
                    decision="deny", description="Tool disabled"
                )
            stored_rules = await run_in_threadpool(
                crud_tool_access_rule.get_multi_by_config,
                db,
                config_id=str(config.id),
                account_id=str(account_id),
                enabled_only=False,
            )
        if positioned:
            existing = next(
                (r for r in stored_rules if str(r.id) == request.draft_rule_id),
                None,
            )
            if request.draft_rule_id and existing is None:
                raise ValueError("The rule being edited no longer exists.")
            if rules:
                draft = rules[0]
                if (
                    existing is None
                    or draft.condition_expression != existing.condition_expression
                    or draft.condition_type != existing.condition_type
                ):
                    draft.condition_type = _detect_condition_type(
                        draft.condition_expression or ""
                    )
        # Disabled siblings still occupy a position in the editor.
        rules = [
            rule
            for rule in _place_draft_rule(
                stored_rules, rules, request.draft_rule_id, request.draft_index
            )
            if rule.is_enabled is not False
        ]

    if request.stored:
        # Select the exact server's configuration rather than the first same-name tool.
        selected = (
            await run_in_threadpool(
                crud_tool_configuration.get_for_server,
                db,
                account_id=str(account_id),
                tool_name=request.name,
                mcp_server_id=str(server.id) if server is not None else None,
            )
            if request.server == "builtin" or server is not None
            else []
        )
        if len(selected) > 1:
            raise ValueError(
                "Stored tool configuration is ambiguous for this server and name"
            )
        if selected and selected[0].is_enabled is False:
            return PolicyEvaluationResponse(
                decision="deny", description="Stored tool is disabled"
            )
        # The API dependency supplies a sync Session; use sync CRUD throughout.
        decision = await run_in_threadpool(
            evaluate_policy,
            db,
            tool_name=request.name,
            tool_args=request.args,
            account_id=account_id,
            user_id=user_id,
            tool_configuration_id=selected[0].id if selected else None,
            resolve_tool_configuration=bool(selected),
            subject_context=request.context,
            server_name=request.server,
            extra_bindings=bindings or None,
            record=False,
            trace=trace,
        )
    else:
        from preloop.services.code_call_profiles import (
            inspection_input,
            route_profile,
            inspect_arguments,
        )
        from preloop.services.mcp_tool_collisions import upstream_tool_name

        if server is not None:
            route = inspection_input(
                config, server.id, upstream_tool_name(server.tool_prefix, request.name)
            )
            if route:
                profile = await run_in_threadpool(route_profile, db, account_id, route)
                binding = await run_in_threadpool(
                    inspect_arguments, profile, request.args
                )
                if binding is not None:
                    bindings["code"] = binding
        decision = _evaluate_loaded_access_rules(
            rules=rules,
            tool_config=config,
            tool_name=request.name,
            tool_args=request.args,
            context=context,
            account_id=account_id,
            user_id=user_id,
            execution_id=None,
            record=False,
            trace=trace,
        )
    matched = next((r["id"] for r in trace if r["matched"] or r["error"]), None)
    also = _also_matched_rule_ids(
        rules,
        start_index=next(
            (i + 1 for i, r in enumerate(rules) if str(r.id) == matched), len(rules)
        ),
        tool_args=request.args,
        context=context,
    )
    result = PolicyEvaluationResponse(
        decision=decision.action,
        matched_rule=matched,
        description=decision.rule_description,
        checked_rules=trace,
        also_matched_rule_ids=getattr(decision, "also_matched_rule_ids", also),
        sensitive_data_decision=sensitive.action,
    )
    # Blocking sensitive-data decisions precede ordinary access rules; notify/redact
    # proceed and do not override an access-rule deny or approval.
    if sensitive.action in {"deny", "require_approval"} or (
        result.decision == "allow" and sensitive.action in {"notify", "redact"}
    ):
        result.decision = sensitive.action
        result.matched_rule = sensitive.rule.id if sensitive.rule else None
        result.description = (
            sensitive.rule.description if sensitive.rule else None
        ) or sensitive.reason
    if request.model_text is not None:
        model_rules = (
            list(policy.model_io or [])
            if policy
            else await run_in_threadpool(load_model_io_rules, db, account_id)
            if request.stored
            else []
        )
        model_rules += compile_model_io_rules(
            sensitive_config, managed_agent_id=request.context.get("managed_agent_id")
        )
        ai_model = None
        if request.context.get("model"):
            ai_model = await run_in_threadpool(
                crud_ai_model.get,
                db,
                id=request.context["model"],
                account_id=str(account_id),
            )
            if ai_model is None:
                raise ValueError("Model not found in this account")
        model = await run_in_threadpool(
            evaluate_model_io,
            rules=model_rules,
            ai_model=ai_model,
            session_id=request.context.get("runtime_session_id"),
            target=request.model_target,
            text=request.model_text,
            detector_config=detector_config,
            account_id=account_id,
            user_id=user_id,
            record=False,
        )
        result.model_decision = model.action
        if result.decision in {"allow", "notify", "redact"} and model.action != "allow":
            result.decision, result.matched_rule = model.action, model.rule_id
    return result
