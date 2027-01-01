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
from preloop.services.approval_rule_context import SOURCE_TOOL_DEFAULT_WORKFLOW
from preloop.services.grant_introspection import grant_denial_reason
from preloop.services.model_content_policy import evaluate_model_io, load_model_io_rules
from preloop.services.policy import load_policy_from_string
from preloop.services.policy.loader import _detect_condition_type
from preloop.services.policy.schema import PolicyDocument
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
    condition_type: Literal["simple", "cel", "auto"] = "simple"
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
    #: without one is a new rule and goes last, where saving appends it.
    draft_rule_id: str | None = Field(None, max_length=64)
    tool_configuration_id: UUID | None = None
    draft_before_rule_id: UUID | None = None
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
        if self.draft_before_rule_id and (
            self.draft_rule_id
            or not self.draft_with_stored_rules
            or not self.draft_rule
        ):
            raise ValueError("An insertion point requires a new draft in stored order")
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
    fallback_source: Literal["policy", "native"] | None = None


def _place_draft_rule(
    stored_rules: list[Any],
    draft_rules: list[Any],
    draft_rule_id: str | None,
    before_id: UUID | None = None,
) -> list[Any]:
    """Put the draft where it will run once saved.

    An edited rule keeps its place in the order; a new rule is appended,
    which is where saving puts it. A disabled draft (``draft_rules`` empty)
    removes the rule it edits, as saving it disabled would.
    """
    if before_id is not None:
        for index, rule in enumerate(stored_rules):
            if str(rule.id) == str(before_id) and rule.is_enabled:
                return stored_rules[:index] + draft_rules + stored_rules[index:]
        raise ValueError("The original approval rule has changed.")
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
    validated_draft: PolicyDocument | None = None,
) -> PolicyEvaluationResponse:
    """Use the production matchers with recording explicitly disabled.

    A model sample is separate from tool arguments: model-I/O rules do not
    run against a serialized tool call in production either.
    """
    policy = validated_draft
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
    if request.draft_yaml is not None and policy is None:
        policy, validation = load_policy_from_string(request.draft_yaml)
        if policy is None:
            raise ValueError("; ".join(error.message for error in validation.errors))
    if policy is not None:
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
            custom_config=tool.custom_config if tool else None,
        )
        for index, condition in enumerate(tool.conditions or [] if tool else []):
            if not condition.enabled:
                continue
            rules.append(
                models.ToolAccessRule(
                    id=f"draft-{index + 1}",
                    priority=index,
                    action=condition.action,
                    condition_expression=condition.expression,
                    condition_type="cel"
                    if condition.condition_type == "cel"
                    else _detect_condition_type(condition.expression),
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
            draft = request.draft_rule.model_dump()
            if draft["condition_type"] == "auto":
                draft["condition_type"] = _detect_condition_type(
                    draft["condition_expression"] or ""
                )
            rules = [
                models.ToolAccessRule(
                    id="draft-1",
                    priority=0,
                    approval_workflow_id=None,
                    **draft,
                )
            ]

    live_order = request.stored or bool(
        request.draft_rule and request.draft_with_stored_rules
    )
    sensitive_config = (
        policy.sensitive_data
        if policy
        else await run_in_threadpool(
            load_sensitive_data_config, db, account_id, strict=True
        )
        if live_order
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
        server_name="preloop-mcp" if request.server == "builtin" else request.server,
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

    if live_order and request.model_text is None:
        from preloop.services.kill_switch import tools_halted

        if await run_in_threadpool(tools_halted, db, account_id):
            return PolicyEvaluationResponse(
                decision="deny", description="Emergency stop blocks tool calls."
            )
        if server is not None:
            from preloop.models.crud import crud_mcp_tool, crud_rest_api
            from preloop.services.effective_access import rest_restriction
            from preloop.services.mcp_tool_collisions import upstream_tool_name

            if server.status != "active":
                return PolicyEvaluationResponse(
                    decision="deny", description=f"Server is {server.status}"
                )
            upstream = upstream_tool_name(server.tool_prefix, request.name)
            discovered = await run_in_threadpool(
                crud_mcp_tool.get_by_server_and_name, db, server.id, upstream
            )
            if discovered and discovered.shadowed:
                return PolicyEvaluationResponse(
                    decision="deny", description="Another tool shadows this name."
                )
            if server.transport == "rest-api":
                methods = await run_in_threadpool(
                    crud_rest_api.published_methods, db, server_ids=[server.id]
                )
                reason = rest_restriction(methods.get(server.id, {}), upstream)
                if reason:
                    return PolicyEvaluationResponse(decision="deny", description=reason)
    source = "mcp" if server is not None else request.context.get("tool_source")
    if live_order:
        if request.tool_configuration_id is not None:
            config = await run_in_threadpool(
                crud_tool_configuration.get,
                db,
                id=request.tool_configuration_id,
                account_id=str(account_id),
            )
            if (
                not config
                or config.tool_name != request.name
                or (source and config.tool_source != source)
                or (str(config.mcp_server_id or "") != str(server.id if server else ""))
            ):
                raise ValueError("Tool configuration does not match this tool")
        else:
            selected = (
                await run_in_threadpool(
                    crud_tool_configuration.get_for_server,
                    db,
                    account_id=str(account_id),
                    tool_name=request.name,
                    mcp_server_id=str(server.id) if server else None,
                    **({"tool_source": "agent"} if source == "agent" else {}),
                )
                if request.server == "builtin" or server is not None
                else []
            )
            if len(selected) > 1:
                raise ValueError(
                    "Stored tool configuration is ambiguous for this server and name"
                )
            config = selected[0] if selected else None
        if config is not None and config.is_enabled is False:
            return PolicyEvaluationResponse(
                decision="deny", description="Stored tool is disabled"
            )

        preview = None
        if request.draft_rule:
            stored_rules = (
                await run_in_threadpool(
                    crud_tool_access_rule.get_multi_by_config,
                    db,
                    config_id=str(config.id),
                    account_id=str(account_id),
                    enabled_only=False,
                )
                if config
                else []
            )
            rules = [
                rule
                for rule in _place_draft_rule(
                    stored_rules,
                    rules,
                    request.draft_rule_id,
                    request.draft_before_rule_id,
                )
                if rule.is_enabled is not False
            ]
            preview = (
                config
                or models.ToolConfiguration(
                    id=uuid4(),
                    tool_name=request.name,
                    tool_source=source or "builtin",
                    approval_workflow_id=None,
                ),
                rules,
            )
        decision = await run_in_threadpool(
            evaluate_policy,
            db,
            tool_name=request.name,
            tool_args=request.args,
            account_id=account_id,
            user_id=user_id,
            tool_configuration_id=config.id if config is not None else None,
            resolve_tool_configuration=config is not None,
            subject_context=request.context,
            server_name=request.server,
            extra_bindings=bindings or None,
            record=False,
            trace=trace,
            **({"tool_source": source} if source else {}),
            **({"mcp_server_id": server.id} if server else {}),
            **({"preview_rules": preview} if preview is not None else {}),
        )
    else:
        from preloop.services.code_call_profiles import (
            inspection_root,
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
                if binding is not None and profile is not None:
                    bindings[inspection_root(profile)] = binding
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
        checked_rules=[
            RuleCheck(
                id=row["id"],
                expression=row["expression"],
                matched=row["matched"],
                error=row["error"],
            )
            for row in trace
        ],
        also_matched_rule_ids=getattr(decision, "also_matched_rule_ids", also),
        sensitive_data_decision=sensitive.action,
    )
    if (
        live_order
        and not matched
        and (
            not getattr(decision, "matched", True)
            or getattr(decision, "source", None) == SOURCE_TOOL_DEFAULT_WORKFLOW
        )
    ):
        result.fallback_source = (
            "native" if source == "agent" and not decision.matched else "policy"
        )
    # Blocking sensitive-data decisions precede ordinary access rules; notify/redact
    # proceed and do not override an access-rule deny or approval.
    if sensitive.action in {"deny", "require_approval"} or (
        result.decision == "allow" and sensitive.action in {"notify", "redact"}
    ):
        result.fallback_source = None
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
            result.fallback_source = None
            result.decision, result.matched_rule = model.action, model.rule_id
    return result
