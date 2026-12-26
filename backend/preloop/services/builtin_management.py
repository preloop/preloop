"""Supply the management bridge with one immutable, owner-authorized effect."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from fastmcp.exceptions import ToolError
from preloop.models import models
from preloop.models.crud import agent_settings, flow_conversation
from preloop.services import builtin_conversation as agent
from preloop.services.agent_cancellation import cancel_owner
from preloop.services.agent_holds import WritePlan, digest
from preloop.services.agent_plans import LIMITS, PERSON, Context
from preloop.services.db_executor import run_db_async
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.management_auth import Admission, parse_runtime_key_id
from preloop.services.operation_classifier import CORE_ROUTES
from preloop.services.operation_classifier import OperationClass as Kind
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
# Every reviewed operation that is not reserved for a person. The handler's
# own permission check, the read kind and the write lane decide the rest.
OPERATIONS = frozenset(
    operation for operation, kind in CORE_ROUTES.values() if kind != Kind.PERSON_ONLY
)


def plan_for(
    context: Context, message: models.FlowConversationMessage
) -> tuple[frozenset[str], dict[str, WritePlan]]:
    """Offer no granted change for ambiguous, absent or unsupported intent.

    The grant is fixed here, from what the server resolved out of the
    person's own message when the turn was admitted. It cannot grow.
    """
    intent = message.agent_intent or {}
    batch = intent.get("action") == "code.preview"
    if batch or intent.get("action") == "turn.grant":
        entries = intent.get("targets") or []
        if not batch:
            entries = entries[: LIMITS.direct_writes]
    else:
        entries = [intent]
    operations: frozenset[str] = READS
    plans: dict[str, WritePlan] = {}
    for entry in entries:
        ids, selected = context.curated(entry, proposer=PERSON, batch=batch)
        operations = operations | ids
        plans.update(selected)
    return operations, plans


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
    run = flow_conversation.current_execution(db, row)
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
    # Confirming an open card makes no model call, so the day's money amount
    # does not close it. A stop, lost access or a switched-off agent does.
    usable = state["available"] or (
        human_release is not None and state["reason"] == "daily_cap"
    )
    if not usable or not state["effective_tools"]:
        return None
    message = flow_conversation.messages(db, row.id, after=row.turns - 1, limit=1)[0]
    batch = (message.agent_intent or {}).get("action") == "code.preview"
    context = Context(
        account_id=account,
        owner_id=user.id,
        conversation_id=row.id,
        turn=row.turns,
        revision=state["revision"],
        held=frozenset(state["held"]),
        direct=bool(state["direct_writes"]),
        # Only the person's own words. Never an answer, a tool result or a
        # message the server wrote after a step was done.
        typed=tuple(
            item.text
            for item in flow_conversation.messages(db, row.id, limit=200)
            if item.input_source != "server"
        ),
        release=human_release is not None,
    )
    operations, plans = plan_for(context, message)
    return Admission(
        account,
        user.id,
        agent.AGENT,
        row.id,
        digest([state["revision"], str(message.request_id)]),
        proof,
        # A reviewed dry run keeps the narrow surface it was selected with.
        operations if batch else OPERATIONS,
        human_release=human_release,
        available_tools=frozenset(state["effective_tools"]),
        plans=plans,
        turn=row.turns,
        batch=message.agent_intent if batch else None,
        # The agent's own host and model are never a target it can change.
        reserved=frozenset(
            {str(row.flow_id), *([str(state["model_id"])] if state["model_id"] else [])}
        ),
        attempt_id=attempt,
        preloop_agent=True,
        account_enabled=True,
        new_console=True,
        proposals=None if batch else context,
        limits=LIMITS,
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
