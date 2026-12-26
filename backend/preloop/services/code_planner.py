"""Plan typed, read-only calls against the owner's fixed turn and snapshot."""

import asyncio
import json
import re
from functools import partial
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4, uuid5

from fastapi import HTTPException
from fastmcp.exceptions import ToolError
from pydantic import ValidationError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import action_plan, crud_flow, crud_user
from preloop.plugins.account_hooks import VISIBLE_FLOW, filter_viewable
from preloop.schemas.invitation import InvitationCreate
from preloop.services import agent_reads
from preloop.services import management_tools as bridge
from preloop.services import plan_workflows
from preloop.services.agent_holds import digest
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.management_auth import Admission
from preloop.services.operation_classifier import CORE_ROUTES, OperationClass
from preloop.services.policy_evaluator import evaluate_policy
from preloop.services.tool_set_access import builtin_enabled_for_replay
from preloop.tools import code_mode
from preloop.tools.builtin_defs import CALL_OPERATION, CODE_MODE

PAUSE = CORE_ROUTES["PUT", "/api/v1/flows/{flow_id}"][0]
RETIRE = CORE_ROUTES["POST", "/api/v1/flows/{flow_id}/retire"][0]
INVITE = CORE_ROUTES["POST", "/api/v1/invitations"][0]
FLOW = CORE_ROUTES["GET", "/api/v1/flows/{flow_id}"][0]
METADATA = {
    CORE_ROUTES["GET", "/api/v1/" + path][0]
    for path in ("flows/summary", "issues-count")
}
REFUSED = "At least one proposed change is outside your access."
CHANGED = "The selected objects or their versions changed. Review the change again."


def targets(
    db: Session, user: models.User, selector: dict[str, Any]
) -> list[dict[str, Any]]:
    """Resolve the bounded selector without exposing invisible or built-in flows."""
    rows = action_plan.candidates(db, user.account_id, selector)
    if len(rows) > 1000:
        raise ToolError(code_mode.NARROW)
    visible = {
        f.id for f in filter_viewable(db, user, VISIBLE_FLOW, [f for f, _ in rows])
    }
    result: list[dict[str, Any]] = []
    for flow, last in rows:
        if flow.id not in visible:
            continue
        if len(result) == code_mode.MAX_CHANGES:
            raise ToolError(code_mode.OVERFLOW)
        retire = selector["action"] == "flow.retire"
        if retire and crud_flow.dependents(db, flow=flow):
            raise ToolError(
                "Other flows depend on a selected flow. Review it in Flows."
            )
        result.append(
            dict(
                action=selector["action"],
                target=str(flow.id),
                version=flow.config_revision,
                name=flow.name,
                last_run=last.replace(tzinfo=UTC).isoformat() if last else None,
                enabled=flow.is_enabled,
                arguments={
                    "path": {"flow_id": str(flow.id)},
                    "body": {"config_revision": flow.config_revision}
                    if retire
                    else {"is_enabled": False},
                },
            )
        )
    if "name" in selector and len(result) != 1:
        raise ToolError("Choose one visible flow by its full name.")
    return result


def selection(db: Session, user: models.User, text: str) -> dict[str, Any] | None:
    """Bind dry-run authority before retrieval. Unclear wording grants nothing."""
    dry = text.lower().startswith("dry run:")
    query = text[8:].strip() if dry else text
    parts = re.split(r" and invite ", query, flags=re.I)
    match = re.fullmatch(
        r'(pause|retire) (?:all |every )?flows? (?:starting with "([^"\n]+)"|(?:idle for (?:over )?|(?:that (?:has|have) not run in ))([1-9]\d{0,3}) days)\.?',
        parts[0],
        re.I,
    )
    if not match and not dry:
        return None
    from preloop.services.builtin_conversation import eligibility

    access = eligibility(db, user)
    if (
        not access["available"]
        or not {CALL_OPERATION, CODE_MODE}.issubset(access["effective_tools"])
        or (
            (match or not query.lower().startswith("invite "))
            and not access["can_pause"]
        )
        or (
            (len(parts) > 1 or query.lower().startswith("invite "))
            and not access["can_invite"]
        )
    ):
        raise HTTPException(403, REFUSED)
    if len(parts) > 2:
        return {}
    selector = {}
    if match:
        selector["action"] = "flow." + match[1].lower()
        if match[2]:
            selector["prefix"] = match[2]
        else:
            selector["cutoff"] = (
                datetime.now(UTC).replace(tzinfo=None) - timedelta(days=int(match[3]))
            ).isoformat()
    elif single := re.fullmatch(
        r'(pause|retire) (?:flow )?"?([^"\n]+?)"?\.?', parts[0], re.I
    ):
        selector = {"name": single[2], "action": "flow." + single[1].lower()}
    elif not parts[0].lower().startswith("invite "):
        return {}
    try:
        selected = targets(db, user, selector) if selector else []
        if not selector or len(parts) == 2:
            address = InvitationCreate(
                email=(parts[-1] if selector else query[7:]).strip().removesuffix(".")
            ).email
            selected.append(
                dict(
                    action="person.invite",
                    target=address,
                    arguments={"body": {"email": address}},
                )
            )
    except ValidationError:
        return {}
    except ToolError as exc:
        raise HTTPException(422, str(exc)) from exc
    if len(selected) > code_mode.MAX_CHANGES:
        raise HTTPException(422, code_mode.OVERFLOW)
    return dict(
        action="code.preview", selector=selector, targets=selected, condition=query
    )


def rule(
    db: Session, caller: UserContext, grant: Admission, name: str, args: dict[str, Any]
) -> dict[str, Any]:
    """Evaluate the actual tool without creating a workflow or recording a call."""
    if not grant.enabled(caller, name) or not builtin_enabled_for_replay(
        db, str(grant.account_id), name, caller, scoped=caller.tool_surface is not None
    ):
        raise ToolError(REFUSED)
    trace: list[dict[str, Any]] = []
    policy = evaluate_policy(
        db,
        tool_name=name,
        tool_source="builtin",
        tool_args=args,
        account_id=grant.account_id,
        user_id=grant.user_id,
        execution_id=UUID(caller.flow_execution_id)
        if caller.flow_execution_id
        else None,
        subject_context={
            "api_key_id": grant.runtime_id(caller),
            "flow_id": caller.flow_id,
            "runtime_session_id": caller.runtime_session_id,
        },
        record=False,
        trace=trace,
    )
    if policy.action not in {"allow", "require_approval"} or any(
        item.get("error") for item in trace
    ):
        raise ToolError(REFUSED)
    surface = (
        caller.tool_surface.decision(None, name, args) if caller.tool_surface else None
    )
    if surface and surface[0] not in {"allow", "require_approval"}:
        raise ToolError(REFUSED)
    required = policy.action == "require_approval" or bool(
        surface and surface[0] == "require_approval"
    )
    workflow_id = policy.approval_workflow_id
    if required and policy.action == "allow":
        from preloop.models.crud import crud_approval_workflow

        default = crud_approval_workflow.get_default(db, str(grant.account_id))
        workflow_id = default.id if default else None
    return {
        "workflow": required,
        **(
            {"route": plan_workflows.route(db, grant.account_id, workflow_id)}
            if required
            else {}
        ),
        "revision": digest(
            [
                policy.action,
                str(policy.approval_workflow_id),
                policy.rule_description,
                str(surface),
                json.dumps(
                    getattr(policy, "rule_context", None), sort_keys=True, default=str
                ),
            ]
        ),
        "label": policy.rule_description or "Account rules",
    }


def snapshot(db: Session, grant: Admission) -> dict[str, dict[str, Any]]:
    """Validate query membership using the original cutoff and current visibility."""
    batch = grant.batch
    if not batch or not batch["selector"]:
        return {}
    user = crud_user.get(db, id=grant.user_id)
    if not user or user.account_id != grant.account_id:
        raise ToolError(REFUSED)
    current = targets(db, user, batch["selector"])
    if current != [t for t in batch["targets"] if t["action"] != "person.invite"]:
        raise ToolError(CHANGED)
    return {t["target"]: t for t in current}


def _selected(grant: Admission) -> list[dict[str, Any]] | None:
    """Expand only the server's frozen human selection, never a model selector."""
    if not grant.batch:
        return None
    ids = {"flow.pause": PAUSE, "flow.retire": RETIRE, "person.invite": INVITE}
    return [
        {"operation_id": ids[t["action"]], **t["arguments"]}
        for t in grant.batch["targets"]
    ]


async def inspect_calls(
    service: bridge.ManagementBridge,
    caller: UserContext,
    grant: Admission,
    allowed: frozenset[str],
    plan_id: UUID,
    calls: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Pre-read, validate and project ordered calls without invoking any write."""
    selected = _selected(grant)
    if selected is not None and calls != selected:
        raise ToolError("Use api.each() for this exact selection.")
    read_pages = sum(
        service.checked_operation(call["operation_id"], allowed).kind
        == OperationClass.READ
        for call in calls
    )
    if read_pages > code_mode.MAX_PAGES:
        raise ToolError(code_mode.NARROW)
    if len(calls) - read_pages > code_mode.MAX_CHANGES:
        raise ToolError(code_mode.OVERFLOW)
    pages = 0
    count = 0
    seen: set[str] = set()
    frozen = []
    current = await bridge.run_db_async(lambda db: snapshot(db, grant))
    for index, call in enumerate(calls):
        operation = call["operation_id"]
        op = service.checked_operation(operation, allowed)
        args = {k: v for k, v in call.items() if k != "operation_id"}
        service._arguments(operation, args)
        key = uuid5(plan_id, str(index))
        scope = bridge.request_scope(caller, grant, op, key, args)
        is_read = op.kind == OperationClass.READ
        tool_args = call if is_read else {**call, "request_id": str(key)}
        policy = await bridge.run_db_async(
            partial(
                rule, caller=caller, grant=grant, name=CALL_OPERATION, args=tool_args
            )
        )
        if is_read:
            pages += 1
            if (
                pages > code_mode.MAX_PAGES
                or not isinstance(args.get("query", {}).get("limit", 50), int)
                or args.get("query", {}).get("limit", 50) > 50
            ):
                raise ToolError(code_mode.NARROW)
            if operation not in METADATA or policy["workflow"]:
                raise ToolError(REFUSED)
            data = await service.http.dispatch(grant, op, args)
            frozen.append(dict(read=True, digest=digest(data), policy=policy))
            continue
        plan = grant.plans.get(bridge.intent_key(operation, args))
        if not plan:
            raise ToolError("Cannot verify intent or read the target. Use the console.")
        read = service.checked_operation(plan.read_operation_id, allowed)
        if read.kind != OperationClass.READ or read.method != "GET":
            raise ToolError(REFUSED)
        read_args = {"path": plan.read_path, "query": plan.read_query}
        service._arguments(read.operation_id, read_args)
        read_policy = await bridge.run_db_async(
            partial(
                rule,
                caller=caller,
                grant=grant,
                name=CALL_OPERATION,
                args={"operation_id": read.operation_id, **read_args},
            )
        )
        if read_policy["workflow"]:
            raise ToolError(REFUSED)
        target = current.get(str(plan.read_path.get("flow_id")))
        if target and read.operation_id == FLOW:
            before = {
                "id": target["target"],
                "revision": target["version"],
                "name": target["name"],
                "is_enabled": target["enabled"],
            }
        else:
            pages += 1
            if pages > code_mode.MAX_PAGES:
                raise ToolError(code_mode.NARROW)
            before = await service.http.dispatch(grant, read, read_args)
        _, payload = service.project(grant, op, args, scope, plan, before)
        if not payload:
            frozen.append(dict(read=True, digest=digest(before), policy=policy))
            continue
        changes = payload["changes"]
        count += len(changes)
        if count > code_mode.MAX_CHANGES:
            raise ToolError(code_mode.OVERFLOW)
        for change in changes:
            if change["id"] in seen:
                raise ToolError(
                    "Review repeated changes to the same target separately."
                )
            seen.add(change["id"])
        frozen.append(
            dict(
                read=False,
                read_policy=read_policy,
                plan_id=str(plan_id),
                index=index,
                digest=digest(payload),
                payload=payload,
                policy=policy,
                last_run=target.get("last_run") if target else None,
            )
        )
    return frozen


async def preview(
    service: bridge.ManagementBridge,
    caller: UserContext,
    grant: Admission,
    allowed: frozenset[str],
    source: str,
) -> dict[str, Any]:
    """Interpret once, then persist an immutable, signed and expiring dry run."""
    if not grant.enabled(caller, CALL_OPERATION):
        raise ToolError(REFUSED)
    calls = code_mode.parse(source, _selected(grant))
    if (
        await bridge.run_db_async(
            lambda db: action_plan.recent(db, grant.account_id, grant.user_id)
        )
        >= 10
    ):
        raise ToolError("Too many dry runs. Try again in a minute.")
    plan_id = uuid4()
    now = datetime.now(UTC)
    expires = now + timedelta(minutes=10)
    try:
        async with asyncio.timeout(30):
            policy = await bridge.run_db_async(
                lambda db: rule(db, caller, grant, CODE_MODE, {"source": source})
            )
            if policy["workflow"]:
                raise ToolError("Dry run requires independent approval.")
            frozen = await inspect_calls(
                service, caller, grant, allowed, plan_id, calls
            )
    except TimeoutError:
        raise ToolError(code_mode.NARROW) from None
    payload = {
        **grant.scope(),
        "id": str(plan_id),
        "turn": grant.turn,
        "runtime_key_id": grant.runtime_id(caller),
        "tool_set": caller.tool_set_slug,
        "manifest": service.manifest.version,
        "created_at": now.isoformat(),
        "expires_at": expires.isoformat(),
        "condition": (grant.batch or {}).get("condition", "Selected operations"),
        "source": source,
        "policy": policy,
        "calls": calls,
        "frozen": frozen,
    }
    signature = digest(payload)
    changes = [
        c for item in frozen if not item["read"] for c in item["payload"]["changes"]
    ]
    result = {
        "status": "preview",
        "plan_id": str(plan_id),
        "digest": signature,
        "total": len(changes),
        "href": f"/console/sessions/thread-{grant.conversation_id}?mode=live",
    }

    def store(db: Session) -> None:
        """Save the complete list only after every check succeeds."""
        action_plan.save(
            db,
            models.ActionPlan(
                id=plan_id,
                account_id=grant.account_id,
                user_id=grant.user_id,
                conversation_id=grant.conversation_id,
                expires_at=expires,
                digest=signature,
                payload=payload,
                status="preview" if changes else "empty",
                result={},
            ),
        )

    await bridge.run_db_async(store)
    if len(json.dumps(changes).encode()) <= 60000:
        # The model sees names with any secret-shaped value masked. The
        # stored plan and the person's review keep the exact values.
        result["changes"] = agent_reads.scan(changes)
    return result
