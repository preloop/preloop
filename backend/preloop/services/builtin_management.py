"""Supply the management bridge with one immutable, owner-authorized effect."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from fastmcp.exceptions import ToolError
from preloop.models import models
from preloop.models.crud import (
    agent_settings,
    crud_flow,
    crud_flow_execution,
    flow_conversation,
)
from preloop.services import builtin_conversation as agent
from preloop.services.action_catalogue import definitions
from preloop.services.agent_cancellation import cancel_owner
from preloop.services.agent_guard import Change, Effect
from preloop.services.agent_holds import Projection, WritePlan, digest
from preloop.services.db_executor import run_db_async
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.management_auth import Admission, parse_runtime_key_id
from preloop.services.management_tools import intent_key
from preloop.services.operation_classifier import CORE_ROUTES
from sqlalchemy.orm import Session

# Only bounded, reviewed reads. In particular no configuration exports,
# credential retrieval, generic execution logs or approval links.
READS = frozenset(
    CORE_ROUTES["GET", "/api/v1/" + path][0]
    for path in (
        "issues",
        "issues-count",
        "issues/{issue_id}",
        "flows/summary",
    )
)
FLOW = CORE_ROUTES["GET", "/api/v1/flows/{flow_id}"][0]
INVITATIONS = CORE_ROUTES["GET", "/api/v1/invitations"][0]


def plan_for(
    row: models.FlowConversation,
    message: models.FlowConversationMessage,
    state: dict[str, Any],
) -> tuple[frozenset[str], dict[str, WritePlan]]:
    """Offer no mutation for ambiguous, compound, absent or unsupported intent."""
    intent = message.agent_intent or {}
    if intent.get("action") == "code.preview":
        operations = READS
        plans = {}
        for target in intent["targets"]:
            ids, selected = _target(row, target, state)
            operations = operations | ids
            plans.update(selected)
        return operations, plans
    return _target(row, intent, state)


def _target(
    row: models.FlowConversation, intent: dict[str, Any], state: dict[str, Any]
) -> tuple[frozenset[str], dict[str, WritePlan]]:
    """Build the same checked projection for a single or selected operation."""
    action = next(
        (a for a in definitions().actions if a.id == intent.get("action")), None
    )
    if (
        not action
        or action.id not in {"flow.pause", "flow.retire", "person.invite"}
        or not action.operation_id
    ):
        return READS, {}
    invite = action.id == "person.invite"
    retire = action.id == "flow.retire"
    read = INVITATIONS if invite else FLOW
    args = intent["arguments"]
    target = intent["target"]
    revision = state["revision"]
    account, owner, thread, turn = row.account_id, row.owner_user_id, row.id, row.turns

    def project(current: Any) -> Projection:
        """Bind the preview to the resolved target, exact version and governance."""
        if invite:
            if (
                not isinstance(current, dict)
                or not isinstance(current.get("invitations"), list)
                or any(entry.get("email") == target for entry in current["invitations"])
            ):
                raise ToolError(
                    "Check existing invitations before inviting this person."
                )
            change = Change(target, "Invite " + target, "absent", None, args["body"])
        else:
            if (
                not isinstance(current, dict)
                or current.get("id") != target
                or current.get("revision") != intent["version"]
                or current.get("name") != intent["name"]
            ):
                raise ToolError("The flow changed. Choose it again.")
            change = Change(
                target,
                intent["name"],
                str(intent["version"]),
                {
                    "is_enabled": current["is_enabled"],
                    **({"retired": False} if retire else {}),
                },
                {"is_enabled": False, "retired": True} if retire else args["body"],
            )
        return Projection(
            (change,),
            (Effect(frozenset({target}), revision, revision),),
            requires_consent=action.id in state["held"],
        )

    def verify(db: Session, changes: tuple[Change, ...]) -> bool:
        """Keep the live policy, human turn and projected object locked to commit."""
        from preloop.models.crud import crud_user

        user = crud_user.get(db, id=owner)
        live = flow_conversation.get(db, thread, account, lock=True)
        if (
            not user
            or not live
            or live.turns != turn
            or live.end_requested
            or live.state in {"ended", "failed"}
        ):
            return False
        current = agent.eligibility(db, user)
        if not current["available"] or current["revision"] != revision:
            return False
        if invite:
            # The invitation handler serializes seats and rechecks duplicates.
            return True
        flow = crud_flow.get(db, id=target, account_id=account, for_update=True)
        return bool(
            flow
            and flow.config_revision == intent["version"]
            and flow.retired_at is None
            and (retire or flow.is_enabled)
            and flow.name == intent["name"]
        )

    plan = WritePlan(read, args.get("path", {}), {}, project, verify)
    return READS | {read, action.operation_id}, {
        intent_key(action.operation_id, args): plan
    }


def admission(
    db: Session,
    caller: UserContext,
    *,
    human_release: UUID | None = None,
    session: str | None = None,
    reviewing: bool = False,
) -> Admission | None:
    """Bind the authenticated runtime key to its server-held owner's current turn."""
    if (
        not caller.builtin_agent
        or not caller.flow_execution_id
        or not caller.user_id
        or not caller.flow_id
    ):
        return None
    try:
        account = UUID(caller.account_id)
        execution = UUID(caller.flow_execution_id)
    except ValueError:
        return None
    row = agent_settings.by_execution(db, account, execution)
    if (
        not row
        or str(row.owner_user_id) != caller.user_id
        or str(row.flow_id) != caller.flow_id
        or row.end_requested
        or (
            row.state not in {"starting", "working"}
            and not (human_release and row.state == "waiting")
        )
    ):
        return None
    proof = session if human_release else row.broker_session
    if not proof:
        return None
    run = crud_flow_execution.get(
        db, id=execution, account_id=str(account), refresh=True
    )
    if not run or not run.runtime_attempt_id or run.status != "RUNNING":
        return None
    attempt = UUID(str(run.runtime_attempt_id))
    try:
        user = agent.live_owner(db, row, attempt_id=attempt)
    except HTTPException:
        if not reviewing:
            cancel_owner(db, account, row.owner_user_id)
        return None
    state = agent.eligibility(db, user)
    if not state["available"] or not state["effective_tools"]:
        return None
    message = flow_conversation.messages(db, row.id, after=row.turns - 1, limit=1)[0]
    operations, plans = plan_for(row, message, state)
    return Admission(
        account,
        user.id,
        agent.AGENT,
        row.id,
        digest([state["revision"], str(message.request_id)]),
        proof,
        operations,
        human_release=human_release,
        available_tools=frozenset(state["effective_tools"]),
        plans=plans,
        turn=row.turns,
        batch=message.agent_intent
        if (message.agent_intent or {}).get("action") == "code.preview"
        else None,
        reserved=frozenset({str(row.flow_id)}),
        attempt_id=attempt,
        preloop_agent=True,
        account_enabled=True,
        new_console=True,
    )


async def admit(caller: UserContext) -> Admission | None:
    """Avoid database work for ordinary tools, users and legacy executions."""
    if not agent.instance_enabled() or not caller.flow_execution_id:
        return None
    return await run_db_async(lambda db: admission(db, caller))


def runtime_caller(
    db: Session, hold: models.AgentHold | models.ActionPlan
) -> UserContext:
    """Resolve the original credential for both review and release."""
    from preloop.models.crud import crud_api_key, tool_sets

    key_id = parse_runtime_key_id(hold.payload.get("runtime_key_id"))
    key = crud_api_key.get(db, id=key_id, account_id=str(hold.account_id))
    if not key or key.id != key_id or not key.is_valid() or key.user_id != hold.user_id:
        raise ToolError("The runtime has ended.")
    ctx = key.context_data or {}
    if (
        ctx.get("builtin_agent") is not True
        or ctx.get("conversation_id") != hold.payload["conversation_id"]
    ):
        raise ToolError("The runtime changed.")
    caller = UserContext(
        str(hold.user_id),
        str(hold.account_id),
        "owner",
        flow_id=ctx["flow_id"],
        flow_execution_id=ctx["flow_execution_id"],
        runtime_session_id=ctx.get("runtime_session_id"),
        api_key_id=str(key.id),
        api_key_scopes=tuple(key.scopes),
        credential_type=key.credential_type,
        allowed_flow_tools=[item["tool_name"] for item in ctx["allowed_mcp_tools"]],
    )
    caller.builtin_agent = True
    caller.tool_set_slug = hold.payload.get("tool_set")
    caller.tool_surface = tool_sets.resolve(
        db, hold.account_id, key.tool_set_id, caller.tool_set_slug, user_id=hold.user_id
    )
    return caller


def release(
    bridge: Any,
    hold: models.AgentHold,
    proof: str,
    db: Session,
    verify_review: Callable[[Session, models.User, models.AgentHold], None],
) -> dict[str, Any]:
    """Recheck the original live credential and the fresh human session independently."""
    from copy import copy

    from anyio import from_thread
    from preloop.services.agent_holds import Decisions

    caller = runtime_caller(db, hold)
    request_id = hold.request_id
    decision = Decisions(
        hold.digest, hold.user_id, frozenset(), hold.expires_at, verify_review
    )

    async def verify(context: UserContext) -> Admission | None:
        """Only this local dispatcher can supply the fresh owner proof."""
        return await run_db_async(
            lambda session: admission(
                session, context, human_release=request_id, session=proof
            )
        )

    # Never install a human decision on the shared MCP bridge.
    dispatcher = copy(bridge)
    dispatcher.admit = verify
    result: dict[str, Any] = from_thread.run(
        dispatcher.release, caller, request_id, decision
    )
    return result
