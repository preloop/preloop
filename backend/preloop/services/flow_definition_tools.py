"""Scoped flow definitions, run history, verified proposals and decision feedback."""

from datetime import UTC, datetime, timedelta

import hashlib
import json
from collections.abc import Callable
from typing import Any, TypedDict, cast
from uuid import UUID

from fastapi import HTTPException
from fastmcp import Context
from fastmcp.exceptions import ToolError
from fastmcp.tools import FunctionTool
from pydantic import ValidationError
from sqlalchemy.orm import Session

from preloop.api.auth.key_scopes import is_read_only_review_api_key, mcp_scope_allowed
from preloop.api.flow_preconditions import if_match_condition, require_flow_revision
from preloop.api.loop_safety import run_db_off_loop
from preloop.models import models
from preloop.models.crud import (
    crud_api_key,
    crud_flow,
    crud_budget_policy,
    execution_outcome,
    flow_history,
    crud_user,
    flow_change_proposal,
)
from preloop.models.db.session import get_session_factory
from preloop.models.schemas.flow import FLOW_LIMIT_FIELDS, FlowUpdate
from preloop.models.schemas.flow_revision import flow_etag
from preloop.plugins.account_hooks import VISIBLE_FLOW, filter_viewable
from preloop.schemas.flow_change import (
    FLOW_DEFINITION_TOOLS,
    InspectFlows,
    ProposeFlowChange,
    ReadFlowProposal,
    ExecutionSummary,
    FlowHistory,
    FlowReviewThresholds,
    ProposalFeedback,
    VerifiedProposal,
    VerifiedEvidence,
    RunSettings,
    ProposalReceipt,
    ProposalReview,
    FieldChange,
)
from preloop.services.flow_review_scope import visible_targets
from preloop.services.approval_helper import require_approval
from preloop.services.dynamic_fastmcp import (
    DynamicFastMCP,
    _correlation_id_var,
    _justification_var,
    _rule_workflow_id_var,
)
from preloop.services.dynamic_fastmcp_http import get_current_user_context
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.mcp_config_service import DEFAULT_TOOL_SERVER, MCPConfigService
from preloop.services.model_gateway_events import redact_sensitive_text
from preloop.utils.permissions import ensure_permission_in_oss, require_permission
from preloop.utils.redaction import redact_agent_config
from preloop.utils.secret_scrubbing import scrub_secrets

Request = (
    InspectFlows
    | ProposeFlowChange
    | ReadFlowProposal
    | ExecutionSummary
    | FlowHistory
    | ProposalFeedback
)
PAGE_SIZE = 50


class TargetScope(TypedDict):
    """Ownership predicates shared by history, evidence and proposal lookups."""

    account_id: UUID
    flow_id: UUID
    project_id: UUID | None


def _display(value: Any) -> Any:
    """Scrub arbitrary definition text, including schema property names."""
    if isinstance(value, str):
        return redact_sensitive_text(scrub_secrets(redact_agent_config(value)) or "")[0]
    if isinstance(value, dict):
        return {_display(k): _display(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_display(item) for item in value]
    return value


def _run_settings(flow: models.Flow) -> dict[str, Any]:
    """Read the editable scalar settings without copying their enclosing configs."""
    config = cast(dict[str, Any], flow.agent_config or {})
    limits = config.get("limits") or {}
    schedule = cast(dict[str, Any], flow.schedule_config or {})
    return {
        "timeout_seconds": flow.timeout_seconds,
        # The settings a proposal can change; it has no token limit field.
        **{
            field: limits.get(FLOW_LIMIT_FIELDS[field])
            for field in ("max_budget", "max_iterations")
        },
        "interval_every": schedule.get("every")
        if schedule.get("type") == "interval"
        else None,
    }


def _summary(flow: models.Flow) -> dict[str, Any]:
    """Return the bounded list projection."""
    return {
        "flow_id": str(flow.id),
        "name": _display(flow.name),
        "revision": flow.config_revision,
    }


def _detail(flow: models.Flow) -> dict[str, Any]:
    """Project definition fields without webhook, runner or schedule payloads."""
    schedule = cast(dict[str, Any], flow.schedule_config or {})
    return cast(
        dict[str, Any],
        _display(
            redact_agent_config(
                {
                    **_summary(flow),
                    "prompt_template": flow.prompt_template,
                    "ai_model_id": str(flow.ai_model_id) if flow.ai_model_id else None,
                    "source_preset_id": str(flow.source_preset_id)
                    if flow.source_preset_id
                    else None,
                    "result_schema": flow.result_schema,
                    "validate_result": flow.validate_result,
                    "trigger_event_source": flow.trigger_event_source,
                    "trigger_event_types": flow.trigger_event_types,
                    "schedule": {
                        k: v
                        for k, v in schedule.items()
                        if k
                        in {"type", "expr", "at", "days", "every", "unit", "timezone"}
                    },
                    "run_settings": _run_settings(flow),
                    "allowed_mcp_tools": [
                        {
                            k: v
                            for k, v in tool.items()
                            if k
                            in {
                                "name",
                                "tool_name",
                                "source",
                                "server_id",
                                "server_name",
                            }
                        }
                        if isinstance(tool, dict)
                        else tool
                        for tool in cast(list[Any], flow.allowed_mcp_tools or [])
                    ],
                    "allowed_mcp_servers": flow.allowed_mcp_servers,
                }
            )
        ),
    )


def _digest(canonical: str) -> str:
    """Hash the exact stored review bytes, including resolved author and target."""
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validated_change(
    db: Session, user: models.User, flow: models.Flow, changes: RunSettings
) -> tuple[list[FieldChange], FlowUpdate]:
    """Build the same checked patch at proposal and decision time."""
    from preloop.api.endpoints.flows import prepare_flow_update

    edits = changes.model_dump(mode="json", exclude_unset=True, exclude_none=True)
    if _display(edits) != edits:
        raise ToolError("Cannot propose a change containing redacted content")
    timing = {"type", "expr", "every", "unit", "at", "days", "timezone"}
    schedule = cast(dict[str, Any], flow.schedule_config or {})
    tools = [
        {"name": t} if isinstance(t, str) else t
        for t in cast(list[Any], flow.allowed_mcp_tools or [])
    ]
    before = {
        **_run_settings(flow),
        "prompt_template": flow.prompt_template,
        "schedule": {k: v for k, v in schedule.items() if k in timing},
        "allowed_mcp_tools": tools,
        "trigger_event_source": flow.trigger_event_source,
        "trigger_event_types": flow.trigger_event_types,
        "source_preset_id": str(flow.source_preset_id)
        if flow.source_preset_id
        else None,
        "ai_model_id": str(flow.ai_model_id) if flow.ai_model_id else None,
    }
    diff = [
        FieldChange(field=k, before=before[k], after=v)
        for k, v in sorted(edits.items())
        if before[k] != v
    ]
    if not diff:
        raise ToolError("Proposal does not change any setting")
    for item in diff:
        if _display(item.before) != item.before or _display(item.after) != item.after:
            raise ToolError("Cannot propose a change containing redacted content")
    if "allowed_mcp_tools" in edits:
        # Never copy hidden grant options into a document or discard restrictions.
        safe_keys = {"name", "tool_name", "source", "server_id", "server_name"}
        if any(set(t) - safe_keys for t in tools) or any(
            t not in tools for t in edits["allowed_mcp_tools"]
        ):
            raise ToolError("Changes may only retain or remove existing tool grants")
    if "max_budget" in edits:
        policies = crud_budget_policy.get_policies_for_subject(
            db, user.account_id, "account"
        )
        if any(
            p.hard_limit_usd is not None and edits["max_budget"] > p.hard_limit_usd
            for p in policies
        ):
            raise ToolError("Proposed spend exceeds the account ceiling")
    if "interval_every" in edits:
        if (
            "schedule" in edits
            or flow.trigger_event_source != "schedule"
            or schedule.get("type") != "interval"
        ):
            raise ToolError("An interval edit requires an existing interval trigger")
        edits["schedule_config"] = {**schedule, "every": edits.pop("interval_every")}
    if "schedule" in edits:
        if edits.get("trigger_event_source", flow.trigger_event_source) != "schedule":
            raise ToolError("Schedule edits require a schedule trigger")
        edits["schedule_config"] = {
            **{k: v for k, v in schedule.items() if k not in timing},
            **edits.pop("schedule"),
        }
    if "trigger_event_source" in edits:
        # Keep the protected project and webhook admission configuration intact.
        if flow.trigger_event_source not in {None, "manual", "schedule"}:
            raise ToolError("Cannot replace a scoped trigger")
        if edits["trigger_event_source"] == "manual":
            if schedule.get("payload"):
                raise ToolError("Cannot discard an existing schedule payload")
            if schedule:
                diff.append(
                    FieldChange(field="schedule", before=before["schedule"], after=None)
                )
            edits["schedule_config"] = None
        types = ["schedule"] if edits["trigger_event_source"] == "schedule" else []
        if "trigger_event_types" in edits and edits["trigger_event_types"] != types:
            raise ToolError("Event types must match the selected trigger")
        if (
            "trigger_event_types" not in edits
            and before["trigger_event_types"] != types
        ):
            diff.append(
                FieldChange(
                    field="trigger_event_types",
                    before=before["trigger_event_types"],
                    after=types,
                )
            )
        edits["trigger_event_types"] = types
    elif "trigger_event_types" in edits:
        if not set(edits["trigger_event_types"]).issubset(
            flow.trigger_event_types or []
        ):
            raise ToolError("Cannot broaden event subscriptions")
    preset_id = edits.pop("source_preset_id", None)
    if preset_id:
        if flow.source_preset_id is not None:
            raise ToolError("A proposal cannot replace an existing preset link")
        preset = crud_flow.get(db, id=preset_id)
        if not preset or not preset.is_preset or preset.account_id is not None:
            raise ToolError("Only a public preset may be linked")
        from preloop.services.issue_triage_controller import is_triage_flow, TRIAGE_NAME

        from preloop.services.persistent_workspace import persistent_preset_rejection

        if persistent_preset_rejection(flow.agent_config, preset.name):
            raise ToolError("Preset does not support this execution configuration")
        if is_triage_flow(db, flow) or preset.name == TRIAGE_NAME:
            raise ToolError("Cannot change controller-managed triage identity")
    candidate = {
        k: getattr(flow, k) for k in FlowUpdate.model_fields if hasattr(flow, k)
    }
    candidate["allowed_mcp_tools"] = tools
    try:
        complete = FlowUpdate.model_validate({**candidate, **edits})
        prepare_flow_update(db=db, flow=flow, flow_in=complete, current_user=user)
        patch = FlowUpdate.model_validate(edits)
        prepare_flow_update(db=db, flow=flow, flow_in=patch, current_user=user)
        if preset_id:
            # Linking identifies the source; future sync cannot replace the
            # approved prompt or restore tools removed by the operator.
            patch.source_preset_id = UUID(preset_id)
            patch.prompt_customized = patch.tools_customized = True
    except (ValidationError, HTTPException, ValueError):
        raise ToolError(
            "Resulting flow configuration failed validation or authorization"
        ) from None
    return diff, patch


@require_permission("edit_flows")
def _propose(
    *,
    db: Session,
    current_user: models.User,
    flow: models.Flow,
    caller: models.Flow,
    request: ProposeFlowChange,
    execution_id: UUID,
    project_id: UUID | None,
    end: datetime,
) -> dict[str, Any]:
    """Verify references and store a non-executable document at the exact base."""
    ensure_permission_in_oss(db, current_user, "edit_flows")
    if flow.id == caller.id:
        raise ToolError("A flow cannot propose changes to its own review authority")
    require_flow_revision(if_match_condition(flow_etag(request.base_revision)), flow)
    diff, _ = validated_change(db, current_user, flow, request.changes)
    scope = TargetScope(
        account_id=current_user.account_id, flow_id=flow.id, project_id=project_id
    )
    start = end - timedelta(days=request.evaluation_window_days)
    ids = request.evidence.execution_ids
    if ids and len(
        flow_history.rows(db, **scope, ids=ids, limit=len(ids), start=start, end=end)
    ) != len(set(ids)):
        raise ToolError("Evidence unavailable for this flow and window")
    stats = flow_history.aggregates(db, **scope, start=start, end=end)
    # ID-only citations still need a comparable target for the follow-up.
    metric = request.evidence.metric or "runs_per_day"
    if not stats["runs"] or (metric and stats[metric] is None):
        raise ToolError("No recorded evidence for this metric and window")
    document = VerifiedProposal(
        **scope,
        proposer_flow_id=caller.id,
        proposer_user_id=current_user.id,
        proposer_execution_id=execution_id,
        base_revision=request.base_revision,
        diff=diff,
        requested_changes=request.changes.model_dump(mode="json", exclude_unset=True),
        interval_unit=cast(dict[str, Any], flow.schedule_config or {}).get("unit")
        if "interval_every" in request.changes.model_fields_set
        else None,
        reason=_display(request.reason),
        expected_outcome=_display(request.expected_outcome),
        evaluation_window_days=request.evaluation_window_days,
        evidence=VerifiedEvidence(
            execution_ids=ids,
            metric=metric,
            start=start,
            end=end,
            runs=stats["runs"],
            value=stats.get(metric),
        ),
        access_changes=[item for item in diff if item.field == "allowed_mcp_tools"],
    ).model_dump(mode="json")
    canonical = json.dumps(
        document, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    digest = _digest(canonical)
    if flow_change_proposal.count_for_run(
        db, current_user.account_id, execution_id
    ) >= 3 and not flow_change_proposal.get_proposal(db, **scope, digest=digest):
        raise ToolError("Three proposals already recorded for this execution")
    if not flow_change_proposal.store_proposal(
        db,
        **scope,
        digest=digest,
        document=canonical,
        proposer_flow_id=caller.id,
        proposer_execution_id=execution_id,
    ):
        raise ToolError("Stored proposal integrity check failed")
    return {"digest": digest, "document": document}


def _run_summaries(
    db: Session, account_id: UUID, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Project each run on the page with a bounded set of account-scoped queries."""
    outcomes = execution_outcome.read_many(
        db,
        account_id=account_id,
        project_id=None,
        execution_ids=[row["execution_id"] for row in rows],
    )
    destinations = {
        run_id: item["delivery"]["destination"]
        for run_id, item in outcomes.items()
        if item["delivery"]["destination"]
    }
    states = flow_history.delivery_states(
        db, account_id=account_id, destinations=destinations
    )
    summaries = []
    for row in rows:
        run_id = row["execution_id"]
        outcome = outcomes.get(run_id)
        if outcome is None:
            raise ToolError("Execution unavailable")
        outcome["delivery"]["pull_request_state"] = states.get(run_id)
        summaries.append(_run_summary(row, outcome))
    return summaries


def _run_summary(row: dict[str, Any], outcome: dict[str, Any]) -> dict[str, Any]:
    """Format the safe scalar projection of one run."""
    delivery = outcome["delivery"]
    output = outcome["output"]
    summary = _display(row.pop("summary", None))
    result = {
        key: row.pop(key)
        for key in (
            "early_stop",
            "recorded_actions",
            "actions_taken",
            "issues_created",
            "pull_requests_created",
        )
    }
    return cast(
        dict[str, Any],
        _display(
            {
                **row,
                "flow_revision": outcome["creation_revision"],
                "result": result,
                "output": output,
                "delivery": delivery,
                "outcome": summary[:480]
                if summary
                else f"{row['status']}. Output {output['capture']}. Delivery {delivery['state']}.",
            }
        ),
    )


def _review_signals(
    stats: dict[str, Any], thresholds: FlowReviewThresholds
) -> list[str]:
    """Screen the full window before comparing results with the target prompt."""
    signals = []
    if (
        stats["completed_runs"] >= thresholds.minimum_runs
        and stats["failure_rate"] > thresholds.failure_rate_threshold
    ):
        signals.append("high_failure_rate")
    if (
        stats["successful_no_op_observations"] >= thresholds.minimum_runs
        and stats["successful_no_op_rate"] >= thresholds.no_action_rate_threshold
    ):
        signals.append("high_no_op_rate")
    return signals


def _own_history(request: Request, context: UserContext) -> bool:
    """Only self-history bypasses the explicit tool grant."""
    return isinstance(request, (FlowHistory, ExecutionSummary)) and (
        request.flow_id is None or str(request.flow_id) == context.flow_id
    )


@require_permission("view_flows")
def _scoped(
    *,
    db: Session,
    current_user: models.User,
    context: UserContext,
    request: Request,
    name: str,
) -> dict[str, Any]:
    """Recheck the credential, launch revision and operator grant for every call."""
    ensure_permission_in_oss(db, current_user, "view_flows")
    account_id = current_user.account_id
    own = _own_history(request, context)
    key = crud_api_key.get(db, id=context.api_key_id, account_id=str(account_id))
    if (
        key is None
        or not key.is_valid()
        or key.user_id != current_user.id
        or key.requires_machine_authorization
        or is_read_only_review_api_key(key)
        or not mcp_scope_allowed(key.scopes, "mcp:read" if own else "mcp:write")
    ):
        raise ToolError("Flow credential unavailable")
    binding = key.context_data or {}
    if (
        binding.get("flow_execution_id") != context.flow_execution_id
        or binding.get("flow_id") != context.flow_id
        or (
            not own
            and not MCPConfigService.validate_tool_access(
                DEFAULT_TOOL_SERVER, name, binding.get("allowed_mcp_tools") or []
            )
        )
    ):
        raise ToolError("Flow credential unavailable")
    execution_id = UUID(context.flow_execution_id)
    if isinstance(request, ProposeFlowChange):
        crud_flow.lock_review_pair(
            db,
            account_id=account_id,
            caller_id=UUID(context.flow_id),
            target_id=request.flow_id,
        )
    bound = crud_flow.review_caller(
        db,
        account_id=account_id,
        flow_id=UUID(context.flow_id),
        execution_id=execution_id,
        proposing=isinstance(request, ProposeFlowChange),
        own_history=own,
    )
    if not bound:
        raise ToolError("Flow unavailable to this execution")
    caller, anchor = bound
    if not own and not MCPConfigService.validate_tool_access(
        DEFAULT_TOOL_SERVER,
        name,
        cast(list[dict[str, str]], caller.allowed_mcp_tools or []),
    ):
        raise ToolError("Flow credential unavailable")
    if not filter_viewable(db, current_user, VISIBLE_FLOW, [caller]):
        raise ToolError("Flow unavailable")
    if isinstance(request, ProposalFeedback):
        return _feedback(db, current_user, caller, request)
    if own:
        flow = caller
        project_id = None
        if request.project_id is not None:
            raise ToolError("Omit project_id when reading your own history")
    else:
        page, project_id, after = visible_targets(
            db,
            current_user,
            caller,
            project_id=request.project_id,
            flow_id=request.flow_id,
            after=getattr(request, "after", None),
            limit=PAGE_SIZE if request.flow_id is None else 1,
            lock=isinstance(request, ProposeFlowChange),
        )
        if isinstance(request, InspectFlows) and request.flow_id is None:
            return {
                "project_id": project_id,
                "flows": [_summary(f) for f in page],
                "next_after": after,
            }
        if not page:
            raise ToolError("Flow unavailable in this project")
        flow = page[0]
    scope = TargetScope(account_id=account_id, flow_id=flow.id, project_id=project_id)
    if isinstance(request, FlowHistory):
        start = anchor - timedelta(days=request.days)
        before = (
            (request.before.start_time, request.before.execution_id)
            if request.before
            else None
        )
        if request.compact:
            stats = flow_history.aggregates(db, **scope, start=start, end=anchor)
            return {
                "flow_id": flow.id,
                "start": start,
                "end": anchor,
                "aggregates": stats,
                **flow_history.breakdown(db, **scope, start=start, end=anchor),
                **(
                    {
                        "review_signals": _review_signals(
                            stats, request.review_thresholds
                        )
                    }
                    if request.review_thresholds
                    else {}
                ),
            }
        rows = flow_history.rows(
            db,
            **scope,
            start=start,
            end=anchor,
            limit=request.limit + 1,
            before=before,
            exclude=execution_id,
        )
        last = rows[request.limit - 1] if len(rows) > request.limit else None
        stats = flow_history.aggregates(db, **scope, start=start, end=anchor)
        return {
            "flow_id": flow.id,
            "start": start,
            "end": anchor,
            "aggregates": stats,
            **(
                {"review_signals": _review_signals(stats, request.review_thresholds)}
                if request.review_thresholds
                else {}
            ),
            "executions": _run_summaries(db, account_id, rows[: request.limit]),
            "next_before": {
                "start_time": last["start_time"],
                "execution_id": last["execution_id"],
            }
            if last
            else None,
        }
    if isinstance(request, ExecutionSummary):
        rows = flow_history.rows(
            db, **scope, ids=[request.execution_id], exclude=execution_id
        )
        if not rows:
            raise ToolError("Execution unavailable")
        return _run_summaries(db, account_id, rows)[0]
    if isinstance(request, InspectFlows):
        detail = _detail(flow)
        if not request.include_prompt:
            prompt = detail.pop("prompt_template", None)
            detail["prompt_chars"] = len(prompt) if isinstance(prompt, str) else 0
        return {"project_id": project_id, **detail}
    if isinstance(request, ProposeFlowChange):
        return cast(
            dict[str, Any],
            _propose(
                db=db,
                current_user=current_user,
                flow=flow,
                caller=caller,
                request=request,
                execution_id=execution_id,
                project_id=project_id,
                end=anchor,
            ),
        )
    row = flow_change_proposal.get_proposal(
        db,
        account_id=account_id,
        project_id=project_id,
        flow_id=flow.id,
        digest=request.digest,
    )
    if (
        row is None
        or row.proposer_flow_id != caller.id
        or _digest(row.document) != request.digest
    ):
        raise ToolError("Proposal unavailable in this scope")
    return {
        "digest": request.digest,
        "document": json.loads(row.document),
        "current_revision": flow.config_revision,
    }


def _feedback(
    db: Session, user: models.User, caller: models.Flow, request: ProposalFeedback
) -> dict[str, Any]:
    """Compare equal windows and withhold target evidence after scope revocation."""
    rows = flow_change_proposal.list_reviews(
        db,
        account_id=user.account_id,
        proposer_flow_id=caller.id,
        after=request.after,
        limit=request.limit + 1,
    )
    page = rows[: request.limit]
    targets: dict[UUID | None, set[UUID]] = {}
    for row in page:
        targets.setdefault(row.project_id, set()).add(row.flow_id)
    authorized: set[tuple[UUID | None, UUID]] = set()
    for project_id, flow_ids in targets.items():
        try:
            flows, project, _ = visible_targets(
                db,
                user,
                caller,
                flow_id=None,
                project_id=project_id,
                only_ids=flow_ids,
                limit=len(flow_ids),
            )
        except ToolError:
            continue
        if project == project_id:
            authorized.update((project_id, f.id) for f in flows)
    items = []
    measurements: list[tuple[dict[str, Any], flow_history.AggregateWindow]] = []
    for row in page:
        if _digest(row.document) != row.digest:
            raise ToolError("Proposal integrity check failed")
        if (row.project_id, row.flow_id) not in authorized:
            continue
        document = json.loads(row.document)
        item = {
            "digest": row.digest,
            "flow_id": row.flow_id,
            "status": row.status,
            "note": _display(row.note),
            "applied_revision": row.applied_revision,
            "measurement": None,
        }
        metric = document["evidence"].get("metric")
        if row.status == "applied" and metric and row.decided_at:
            start = row.decided_at.astimezone(UTC).replace(tzinfo=None)
            end = start + timedelta(days=document["evaluation_window_days"])
            complete = end <= datetime.now(UTC).replace(tzinfo=None)
            item["measurement"] = {
                "metric": metric,
                "before": document["evidence"]["value"],
                "after": None,
                "runs": None,
                "start": start,
                "end": end,
                "complete": complete,
            }
            if complete:
                measurements.append(
                    (
                        item["measurement"],
                        flow_history.AggregateWindow(
                            row.flow_id, row.project_id, start, end
                        ),
                    )
                )
        items.append(item)
    windows = list(dict.fromkeys(w for _, w in measurements))
    values = dict(
        zip(
            windows,
            flow_history.window_aggregates(
                db, account_id=user.account_id, windows=windows
            ),
            strict=True,
        )
    )
    for measurement, window in measurements:
        stats = values[window]
        measurement.update(after=stats[measurement["metric"]], runs=stats["runs"])
    return {
        "proposals": items,
        "next_after": rows[request.limit - 1].id if len(rows) > request.limit else None,
    }


async def _dispatch(name: str, request: Request, ctx: Context | None) -> dict[str, Any]:
    """Apply the MCP policy gate and open a fresh scoped CRUD session."""
    context = get_current_user_context()
    if (
        not context
        or not context.account_id
        or not context.api_key_id
        or not context.user_id
        or not context.flow_id
        or not context.flow_execution_id
        or context.runtime_principal_type != "flow_execution"
        or context.runtime_principal_id != context.flow_execution_id
        or (
            name not in (context.allowed_flow_tools or [])
            and not _own_history(request, context)
        )
    ):
        raise ToolError("An explicitly authorized flow execution is required")
    approved, denial = await require_approval(
        tool_name=name,
        tool_source="builtin",
        account_id=context.account_id,
        arguments={"request": request.model_dump(mode="json", exclude_unset=True)},
        ctx=ctx,
        workflow_id=_rule_workflow_id_var.get(None),
        correlation_id=_correlation_id_var.get(None),
        justification=_justification_var.get(None),
    )
    if not approved:
        raise ToolError(denial or "Tool call denied")

    def run() -> dict[str, Any]:
        """Resolve the active account member inside the request transaction."""
        with get_session_factory()() as db:
            user = crud_user.get(db, id=context.user_id, account_id=context.account_id)
            if user is None or not user.is_active:
                raise ToolError("Flow principal unavailable")
            try:
                return cast(
                    dict[str, Any],
                    _scoped(
                        db=db,
                        current_user=user,
                        context=context,
                        request=request,
                        name=name,
                    ),
                )
            except ValidationError:
                raise ToolError("Invalid stored flow configuration") from None
            except HTTPException as exc:
                if exc.status_code == 412:
                    raise ToolError("Flow base revision has changed") from None
                raise ToolError("Flow access denied") from None

    return await run_db_off_loop(run)


async def inspect_flows(
    request: InspectFlows, ctx: Context | None = None
) -> dict[str, Any]:
    """List or inspect current definitions visible in the bound project."""
    return await _dispatch("inspect_flows", request, ctx)


async def propose_flow_change(
    request: ProposeFlowChange, ctx: Context | None = None
) -> ProposalReceipt:
    """Persist the canonical proposal for review."""
    return ProposalReceipt.model_validate(
        await _dispatch("propose_flow_change", request, ctx)
    )


async def get_flow_change_proposal(
    request: ReadFlowProposal, ctx: Context | None = None
) -> ProposalReview:
    """Read the immutable document with fresh authorization."""
    return ProposalReview.model_validate(
        await _dispatch("get_flow_change_proposal", request, ctx)
    )


async def list_flow_executions(
    request: FlowHistory, ctx: Context | None = None
) -> dict[str, Any]:
    """List bounded execution history and aggregate measurements."""
    return await _dispatch("list_flow_executions", request, ctx)


async def get_flow_execution_summary(
    request: ExecutionSummary, ctx: Context | None = None
) -> dict[str, Any]:
    """Read the recorded outcome for one run."""
    return await _dispatch("get_flow_execution_summary", request, ctx)


async def list_flow_change_decisions(
    request: ProposalFeedback, ctx: Context | None = None
) -> dict[str, Any]:
    """Read earlier decisions and comparable measurements."""
    return await _dispatch("list_flow_change_decisions", request, ctx)


def register_flow_definition_tools(mcp: DynamicFastMCP) -> None:
    """Register the exact tool inputs advertised by the catalog."""
    handlers: tuple[Callable[..., Any], ...] = (
        inspect_flows,
        propose_flow_change,
        get_flow_change_proposal,
        list_flow_executions,
        get_flow_execution_summary,
        list_flow_change_decisions,
    )
    for handler, definition in zip(handlers, FLOW_DEFINITION_TOOLS, strict=True):
        tool = FunctionTool.from_function(
            handler, description=definition["description"]
        )
        tool.parameters = definition["schema"]
        mcp.add_tool(tool)
