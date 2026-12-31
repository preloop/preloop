"""Client-neutral hosted conversation and execution-scoped runtime endpoints."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import jwt
from anyio import from_thread
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.api.auth import get_current_active_user
from preloop.api.loop_safety import run_db_off_loop
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import crud_flow, crud_flow_execution
from preloop.models.crud import flow_conversation as crud
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import (
    AuthorizationContext,
    VISIBLE_FLOW,
    filter_viewable,
    get_authorizer,
)
from preloop.schemas.flow_conversation import (
    ConversationStart,
    ConversationSend,
    ConversationResponse,
    ConversationMessage,
    RuntimeTurnUpdate,
)
from preloop.schemas.session_reader import TurnWindow
from preloop.services import (
    agent_answer,
    agent_guide,
    agent_openers,
    agent_request,
    agent_setup,
    agent_workspace,
    session_reader,
)
from preloop.services import builtin_conversation as agent
from preloop.services.agent_cancellation import cancel_owner
from preloop.models.crud import agent_settings
from preloop.models.crud.agent_slots import YIELDED
from preloop.services.agent_visibility import agent_fact_allowed
from preloop.services.flow_conversations import (
    admission_notice,
    budget_notice,
    interactive_settings,
    reconcile,
    reconcile_page,
    START_FAILED,
    resume_checkpoint,
)
from preloop.services.flow_trigger_service import FlowDispatchError, FlowTriggerService
from preloop.services.kill_switch import FLOW_DENIAL_MESSAGE, FlowHaltActiveError
from preloop.utils.permissions import ensure_permission_in_oss, require_permission
from preloop.utils.audit import log_config_change

router = APIRouter()


def visible_flow(db: Session, user: models.User, flow_id: UUID) -> models.Flow:
    """Enforce account and resource visibility for reads and writes."""
    flow = crud_flow.get(
        db, id=flow_id, account_id=user.account_id, include_builtin=True
    )
    if not flow or not filter_viewable(db, user, VISIBLE_FLOW, [flow]):
        raise HTTPException(404, "Flow not found")
    if flow.builtin_agent and (
        not agent.instance_enabled()
        or not agent.new_console(db, user)
        or not agent.rollout(db, user)
        or not agent.personal(user)
        or not agent_fact_allowed(db, user, "view_runtime_sessions")
    ):
        raise HTTPException(404, "Flow not found")
    return flow


def conversation(
    db: Session, user: models.User, conversation_id: UUID, *, write: bool = False
) -> models.FlowConversation:
    """Authorize the thread before exposing any text or runtime state."""
    row = crud.get(db, conversation_id, user.account_id, lock=write)
    if row is None:
        raise HTTPException(404, "Conversation not found")
    flow = visible_flow(db, user, row.flow_id)
    if flow.builtin_agent is True and (
        row.owner_user_id != user.id
        or (not write and agent.history_flow_id(db, user) != flow.id)
    ):
        raise HTTPException(404, "Conversation not found")
    if write:
        ensure_permission_in_oss(db, user, "execute_flows")
        if row.owner_user_id != user.id:
            raise HTTPException(
                403,
                "Only the person who started this conversation can send messages or end it.",
            )
    reconcile(db, row)
    if write:
        row = crud.get(db, conversation_id, user.account_id, lock=True)
    return row


def response(
    db: Session,
    row: models.FlowConversation,
    *,
    after: int = 0,
    user: models.User | None = None,
) -> ConversationResponse:
    """Return an ordered page; after_turn lets clients load long threads."""
    result = ConversationResponse.model_validate(row)
    result.can_write = user is not None and row.owner_user_id == user.id
    flow = crud_flow.get(
        db, id=row.flow_id, account_id=row.account_id, include_builtin=True
    )
    result.builtin_agent = flow is not None and flow.builtin_agent is True
    if result.builtin_agent and user:
        result.can_write = (
            result.can_write
            and agent.eligibility(db, user)["available"]
            and not row.end_requested
        )
    result.flow_name = flow.name if flow else "Flow conversation"
    result.messages = [
        ConversationMessage.model_validate(item)
        for item in crud.messages(db, row.id, after=after)
    ]
    return result


def audit(
    db: Session,
    user: models.User,
    row: models.FlowConversation,
    action: str,
    input_source: str | None = None,
) -> None:
    """Record the human initiator without copying conversation text into audit.

    A dictated turn is recorded with its voice origin; no audio is stored.
    """
    log_config_change(
        db,
        user=user,
        config_type="flow_conversation",
        action=action,
        new_value={
            "id": str(row.id),
            "flow_id": str(row.flow_id),
            "execution_id": str(row.execution_id),
            "turn": row.turns,
            "owner_user_id": str(row.owner_user_id),
            "origin": row.origin,
            **({"input_source": input_source} if input_source else {}),
        },
    )


async def dispatch(
    db: Session,
    row: models.FlowConversation,
    user: models.User,
    native: dict[str, Any] | None = None,
) -> None:
    """Dispatch through ordinary flow authorization, concurrency and gateway policy."""
    details: dict[str, Any] = {}
    # Only a turn of the private agent failed, never its conversation.
    keep = bool(await run_db_off_loop(lambda: crud_flow.private_ids(db, [row.flow_id])))
    previous = row.execution_id if native else None
    if previous:
        details["_resume"] = {
            "execution_id": str(previous),
            "cli_session": native,
            "resume_root": str(
                await run_db_off_loop(lambda: crud.executions(db, row.id)[0])
            ),
        }
    try:
        await FlowTriggerService(db).trigger_flow(
            flow_id=row.flow_id,
            trigger_event_data=details,
            source_execution_id=previous,
            triggered_by=member_name(user),
            authorization_context=AuthorizationContext(
                account_id=user.account_id, db=db, user=user
            ),
            conversation_id=row.id,
        )
    except FlowHaltActiveError as exc:
        notice = FLOW_DENIAL_MESSAGE + (
            ". Ask again after the halt is lifted."
            if keep
            else ". Start a new conversation after the halt is lifted."
        )
        await run_db_off_loop(lambda: crud.fail_dispatch(db, row, notice, keep=keep))
        raise HTTPException(403, notice) from exc
    except FlowDispatchError as exc:
        notice = (
            START_FAILED
            if keep
            else f"Execution {exc.execution_id} was created but dispatch failed. "
            "This conversation cannot continue. Inspect the execution "
            "before starting a new conversation."
        )
        await run_db_off_loop(lambda: crud.fail_dispatch(db, row, notice, keep=keep))
        raise HTTPException(503, notice) from exc
    except PermissionError as exc:
        db.rollback()
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc


def read_request(
    db: Session,
    user: models.User,
    text: str,
    *,
    flow_id: UUID | None,
    conversation_id: UUID,
    request_id: UUID,
    starting: bool = False,
    model_id: UUID | None = None,
) -> dict[str, Any] | None:
    """Read the person's message with the default model, before any lock.

    The request is metered and commits its reservation, so it runs before
    the account and conversation locks are taken and never for a message
    that a fixed pattern already resolves, a repeated request, another
    person's conversation or an agent that is unavailable. Nothing is read,
    and so nothing is charged, for a send the routes below would refuse for
    the conversation's state, its model or its limits: those are checked
    here first, and the routes authorize the send again afterwards. Only a
    checkpoint that has expired is found by the send alone, because looking
    for it loads the checkpoint.

    Args:
        db: Session to read with.
        user: The person sending the message.
        text: Their message.
        flow_id: The host the route was called on, if it names one.
        conversation_id: The conversation the message belongs to.
        request_id: The send's own id.
        starting: The message starts the conversation.
        model_id: The model the panel showed, when the send is pinned to it.

    Returns:
        The checked intent for ``turn_intent``, or None when nothing was
        read. None grants nothing.
    """
    if not agent.instance_enabled() or not agent.personal(user) or not text.strip():
        return None
    if not agent_request.enabled() or not agent_request.plain(text):
        return None
    if agent_openers.opens_only(text) or not agent_request.worth_reading(text):
        # Nothing to grant, so the first answer need not wait for a model.
        return None
    existing = crud.get(db, conversation_id, user.account_id)
    if existing is None and not starting:
        # Nothing is read for a conversation that does not exist.
        return None
    if existing is not None and existing.owner_user_id != user.id:
        return None
    state = agent.eligibility(db, user)
    if not state["available"] or not state["flow_id"]:
        return None
    if flow_id is not None and flow_id != state["flow_id"]:
        return None
    if model_id is not None and model_id != state["model_id"]:
        # The send is refused for a changed model. It costs no reading.
        return None
    if existing is not None and (
        existing.owner_user_id != user.id
        or existing.flow_id != state["flow_id"]
        or existing.end_requested
        or existing.turns >= existing.max_turns
        or existing.state
        not in ({crud.WARM} if starting else {"waiting", "stopped", "failed"})
        or crud.find_request(db, existing.id, request_id) is not None
        or (
            not starting
            and not crud.restartable(existing)
            and admission_notice(existing)
        )
        or _over_limit(db, existing)
    ):
        return None
    if not agent.has_room(db, user, existing, state, text):
        # The send is refused for the day's amount. It costs no reading.
        return None
    if not agent.allowance_has_room(db, user, existing, state, text):
        # The send would be refused for the allowance. It costs no reading.
        return None
    try:
        if agent.fixed_intent(db, user, text):
            return None
    except HTTPException:
        # The send itself reports this refusal.
        return None
    return agent_request.read(
        db,
        user,
        text,
        state,
        flow_id=state["flow_id"],
        conversation_id=conversation_id,
    )


def _over_limit(db: Session, row: models.FlowConversation) -> bool:
    """Whether the send would be refused for the conversation's limits.

    Args:
        db: Session to read with.
        row: The conversation the message belongs to.

    Returns:
        True when its host is gone or its previous run has used up the
        token, request, spend or wall-clock limit.
    """
    flow = crud_flow.get(
        db, id=row.flow_id, account_id=row.account_id, include_builtin=True
    )
    return flow is None or budget_notice(db, row, flow) is not None


def _usage(reading: dict[str, Any] | None) -> dict[str, Any] | None:
    """Count the request that read the message against the turn's bound."""
    return {"model_requests": 1} if reading is not None else None


def _first_usage(
    db: Session, user: models.User, text: str, reading: dict[str, Any] | None
) -> dict[str, Any]:
    """Collect what goes with the first message of a conversation.

    Args:
        db: The session of the admission.
        user: The person who sent the message.
        text: Their message.
        reading: What the request reader resolved, if it ran.

    Returns:
        The same record for a new conversation and a claimed workspace.
    """
    return {
        **(_usage(reading) or {}),
        **_context(db, user, text, first=True),
    }


def _context(
    db: Session, user: models.User, text: str, *, first: bool
) -> dict[str, Any]:
    """Collect what the server already knows that this message needs."""
    return {
        **agent_openers.prepare(db, user, text, first=first),
        **agent_guide.rule_tools(
            db, user, text, agent_setup.permission_check(db, user)
        ),
    }


class AgentSend(ConversationSend):
    """Pin Send to the default whose payer the panel displayed."""

    model_config = ConfigDict(extra="forbid")
    model_id: UUID


class AgentStart(AgentSend):
    """The first message, and the workspace started for it if there is one."""

    workspace_id: UUID | None = None


class AgentWorkspaceRequest(BaseModel):
    """Name the model whose payer the panel displayed."""

    model_config = ConfigDict(extra="forbid")
    model_id: UUID


class AgentWorkspace(BaseModel):
    """The waiting workspace, or null when the first Send has to start one."""

    workspace_id: UUID | None


@router.post("/agent/workspace")
def prepare_agent_workspace(
    body: AgentWorkspaceRequest,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> AgentWorkspace:
    """Start a workspace while the person is still writing the first message.

    It makes no model request, is no conversation and stops by itself. A
    refusal is not an error: Send works the same without it.
    """
    agent.human(current_user, authorization)
    none = AgentWorkspace(workspace_id=None)
    if not settings.agent_warm_workspaces_max or not agent.workspace_host(
        db, current_user, body.model_id
    ):
        return none
    policy = agent_settings.get(db, current_user.account_id)
    if policy and policy.flow_id:
        host = crud_flow.get(
            db,
            id=policy.flow_id,
            account_id=current_user.account_id,
            include_builtin=True,
        )
        waiting = host and crud.warm_workspace(db, host, current_user.id)
        if waiting:
            crud.extend_warm(db, waiting)
            return AgentWorkspace(workspace_id=waiting.id)
    if not agent_workspace.has_room(db, current_user.account_id):
        return none
    flow = agent.start_host(db, current_user, body.model_id)
    row = crud.create(
        db,
        conversation_id=uuid4(),
        flow=flow,
        owner=current_user,
        policy=interactive_settings(flow.agent_type, flow.agent_config),
        warm=True,
    )
    try:
        from_thread.run(dispatch, db, row, current_user)
    except HTTPException:
        return none
    return AgentWorkspace(workspace_id=row.id)


def _first_conversation(db: Session, user: models.User, body: AgentStart) -> UUID:
    """Name the conversation a first message will belong to, before any lock.

    Args:
        db: Session to read with.
        user: The person sending the message.
        body: The first message, with the workspace the panel prepared.

    Returns:
        The prepared workspace while it waits, or once it took this message.
        Otherwise the request ID, which names a new conversation.
    """
    sent = crud.find_first_request(db, user.account_id, user.id, body.request_id)
    if sent:
        return sent[0].id
    if body.workspace_id is None:
        return body.request_id
    row = crud.get(db, body.workspace_id, user.account_id)
    if row is not None and row.owner_user_id == user.id and row.state == crud.WARM:
        return row.id
    return body.request_id


def _served(text: str, usage: dict[str, Any]) -> str:
    """Answer a greeting from the account's own next steps, without a model.

    They are what the answer is about, and the server has them before a
    workspace could even start.
    """
    return agent_openers.greeting(text, usage) if agent_openers.greets(text) else ""


def _await_next(
    db: Session, user: models.User, row: models.FlowConversation, answer: str
) -> None:
    """Store a served answer and start a workspace for the message after it.

    One starts only where a real run keeps its place, as before a first
    message. Without it the next message starts its own.

    Args:
        db: The session of the admission.
        user: The person who sent the message.
        row: The new conversation with its first turn admitted.
        answer: What the person reads.
    """
    crud.serve(db, row, answer)
    # A refused launch rolls back, and the answer must not go with it.
    db.commit()
    # The commit let go of the lock that makes the count below exact.
    agent_settings.get(db, user.account_id, lock=True)
    if not agent_workspace.has_room(db, user.account_id):
        db.commit()
        return
    row.state = "starting"
    # The launch reads the row again, and this session flushes nothing itself.
    db.flush()
    try:
        from_thread.run(dispatch, db, row, user)
    except HTTPException:
        # The answer stands. The next message says what stops a workspace.
        crud.save(db, row, state="stopped", notice=crud.NO_WORKSPACE, stop_reason=None)
        return
    crud.await_next(db, row)


def _claim(
    db: Session,
    user: models.User,
    flow: models.Flow,
    body: AgentStart,
    session: str,
    reading: dict[str, Any] | None = None,
) -> ConversationResponse | None:
    """Use the waiting workspace for this first message, if it still waits.

    The caller holds the settings lock, so a repeated message sees the one that
    came first, whether or not it names the workspace again.
    """
    if sent := crud.find_first_request(db, user.account_id, user.id, body.request_id):
        row, first = sent
        if first.text != body.message or first.input_source != body.input_source:
            raise HTTPException(
                409, "This request ID was already used for a different first message."
            )
        return response(db, row, user=user)
    if body.workspace_id is None:
        return None
    row = crud.get(db, body.workspace_id, user.account_id, lock=True)
    if row is None or row.owner_user_id != user.id or row.flow_id != flow.id:
        return None
    waiting = crud.warm_workspace(db, flow, user.id)
    if waiting is None or waiting.id != row.id:
        return None
    if not agent.private_rollout():
        try:
            from_thread.run(
                FlowTriggerService(db)._authorize_flow_run,
                flow,
                AuthorizationContext(account_id=user.account_id, db=db, user=user),
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
    agent.require_room(db, user, None, body.message)
    usage = _first_usage(db, user, body.message, reading)
    crud.claim_warm(
        db,
        row,
        text=body.message,
        request_id=body.request_id,
        input_source=body.input_source,
        broker_session=session,
        intent=agent.turn_intent(db, user, body.message, reading),
        usage=usage,
        answer=_served(body.message, usage),
    )
    audit(db, user, row, "started", body.input_source)
    return response(db, row, user=user)


@router.post("/agent/conversations")
def start_agent_conversation(
    body: AgentStart,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> ConversationResponse:
    """Start a private conversation without accepting a client-selected flow."""
    session = agent.human(current_user, authorization)
    if not body.message.strip():
        raise HTTPException(422, "Enter a message in the console.")
    reading = read_request(
        db,
        current_user,
        body.message,
        flow_id=None,
        conversation_id=_first_conversation(db, current_user, body),
        request_id=body.request_id,
        starting=True,
        model_id=body.model_id,
    )
    flow = agent.start_host(db, current_user, body.model_id)
    if claimed := _claim(db, current_user, flow, body, session, reading):
        return claimed
    start = ConversationStart.model_validate(
        body.model_dump(exclude={"model_id", "workspace_id"})
    )
    return _start(db, current_user, flow, start, session, reading)


@router.post("/flows/{flow_id}/conversations", response_model=ConversationResponse)
@require_permission("execute_flows")
def start_conversation(
    flow_id: UUID,
    body: ConversationStart,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> ConversationResponse:
    """Start a hosted conversation; the first request ID is its stable identity."""
    ensure_permission_in_oss(db, current_user, "execute_flows")
    flow = visible_flow(db, current_user, flow_id)
    session = None
    reading = None
    if flow.builtin_agent:
        session = agent.human(current_user, authorization)
        if body.origin != "console" or not body.message.strip():
            raise HTTPException(422, "Enter a message in the console.")
        reading = read_request(
            db,
            current_user,
            body.message,
            flow_id=flow_id,
            conversation_id=body.request_id,
            request_id=body.request_id,
            starting=True,
        )
        agent_settings.get(db, current_user.account_id, lock=True)
        agent.require_admission(db, current_user, flow_id)
    return _start(db, current_user, flow, body, session, reading)


def _start(
    db: Session,
    current_user: models.User,
    flow: models.Flow,
    body: ConversationStart,
    session: str | None,
    reading: dict[str, Any] | None = None,
) -> ConversationResponse:
    """Admit and dispatch the first turn after route-specific authorization."""
    flow_id = flow.id
    try:
        policy = interactive_settings(flow.agent_type, flow.agent_config)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not policy.enabled:
        raise HTTPException(409, "Enable interactive conversations on this flow first.")
    if not settings.flow_artifact_direct_upload:
        raise HTTPException(
            409,
            "Interactive conversations require direct workspace and native-session checkpoint storage.",
        )
    existing = crud.get(db, body.request_id, current_user.account_id)
    if existing:
        if existing.flow_id != flow_id or existing.owner_user_id != current_user.id:
            raise HTTPException(
                409, "This request ID already belongs to another conversation."
            )
        first = crud.find_request(db, existing.id, body.request_id)
        if first and (
            first.text != body.message or first.input_source != body.input_source
        ):
            raise HTTPException(
                409, "This request ID was already used for a different first message."
            )
        return response(db, existing, user=current_user)
    if session:
        # Before a workspace starts for a message the day cannot pay for.
        agent.require_room(db, current_user, None, body.message)
    try:
        row = crud.create(
            db,
            conversation_id=body.request_id,
            flow=flow,
            owner=current_user,
            policy=policy,
            origin=body.origin,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    first = crud.find_request(db, row.id, body.request_id)
    if first:
        if first.text != body.message or first.input_source != body.input_source:
            raise HTTPException(
                409, "This request ID was already used for a different first message."
            )
        return response(db, row, user=current_user)
    usage = _first_usage(db, current_user, body.message, reading) if session else None
    crud.admit(
        db,
        row,
        text=body.message,
        request_id=body.request_id,
        starting=True,
        input_source=body.input_source,
        intent=agent.turn_intent(db, current_user, body.message, reading)
        if session
        else None,
        usage=usage,
        broker_session=session,
    )
    if answer := _served(body.message, usage) if usage else "":
        _await_next(db, current_user, row, answer)
    else:
        # Keep orchestration on the application loop so local execution tasks
        # survive.
        from_thread.run(dispatch, db, row, current_user)
    audit(db, current_user, row, "started", body.input_source)
    return response(db, row, user=current_user)


@router.get("/flow-conversations", response_model=list[ConversationResponse])
def list_conversations(
    flow_id: UUID | None = None,
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> list[ConversationResponse]:
    """List visible conversation identities for console, mobile and chat clients."""

    def viewable(flows: list[models.Flow]) -> list[models.Flow]:
        """Check candidate flows once per resource, before paging."""
        return filter_viewable(db, current_user, VISIBLE_FLOW, flows)

    rows = crud.list_conversations(
        db,
        current_user.account_id,
        flow_id=flow_id,
        owner_id=current_user.id,
        builtin_flow_id=agent.history_flow_id(db, current_user),
        viewable=viewable if get_authorizer() is not None else None,
        offset=offset,
    )
    reconcile_page(db, [row for row, _, _ in rows])
    writable = (
        any(builtin for _, _, builtin in rows)
        and agent.eligibility(db, current_user)["available"]
    )
    result = []
    for row, name, builtin in rows:
        item = ConversationResponse.model_validate(row)
        item.can_write = row.owner_user_id == current_user.id and (
            not builtin or (writable and not row.end_requested)
        )
        item.flow_name = name
        item.builtin_agent = builtin
        result.append(item)
    return result


@router.get(
    "/flow-conversations/{conversation_id}", response_model=ConversationResponse
)
def get_conversation(
    conversation_id: UUID,
    after_turn: int = Query(0, ge=0),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> ConversationResponse:
    """Poll durable state and streamed answers; reloads and tabs share this thread."""
    return response(
        db,
        conversation(db, current_user, conversation_id),
        after=after_turn,
        user=current_user,
    )


def _panel_thread(
    db: Session, user: models.User, conversation_id: UUID
) -> tuple[models.FlowConversation, models.Flow]:
    """Lock in account order and accept only the owner's bound private host."""
    policy = agent_settings.get(db, user.account_id, lock=True)
    state = agent.eligibility(db, user)
    host = state["panel_flow_id"] or state["history_flow_id"]
    if not policy or not host or host != policy.flow_id:
        raise HTTPException(404, "Conversation unavailable.")
    if not agent.private_rollout() and not state["can_end"]:
        raise HTTPException(403, "Flow execution permission required.")
    row = crud.get(db, conversation_id, user.account_id, lock=True)
    if not row or row.owner_user_id != user.id or row.flow_id != host:
        raise HTTPException(404, "Conversation unavailable.")
    flow = crud_flow.get(db, id=host, account_id=user.account_id, include_builtin=True)
    if not flow or not flow.builtin_agent:
        raise HTTPException(404, "Conversation unavailable.")
    reconcile(db, row)
    row = crud.get(db, conversation_id, user.account_id, lock=True)
    if not row or row.owner_user_id != user.id or row.flow_id != host:
        raise HTTPException(404, "Conversation unavailable.")
    return row, flow


@router.post("/agent/conversations/{conversation_id}/messages")
def send_agent_message(
    conversation_id: UUID,
    body: AgentSend,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> ConversationResponse:
    """Continue only this signed-in person's private agent conversation."""
    session = agent.human(current_user, authorization)
    reading = read_request(
        db,
        current_user,
        body.message,
        flow_id=None,
        conversation_id=conversation_id,
        request_id=body.request_id,
        model_id=body.model_id,
    )
    row, flow = _panel_thread(db, current_user, conversation_id)
    state = agent.require_admission(db, current_user, flow.id)
    if body.model_id != state["model_id"]:
        raise HTTPException(409, "The default model changed. Review it before sending.")
    if not body.message.strip():
        raise HTTPException(422, "Enter a message in the console.")
    return _send(db, current_user, row, flow, body, session, reading)


@router.post(
    "/flow-conversations/{conversation_id}/messages",
    response_model=ConversationResponse,
)
@require_permission("execute_flows")
def send_message(
    conversation_id: UUID,
    body: ConversationSend,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> ConversationResponse:
    """Admit one input or explicitly refuse it; stopped threads resume natively."""
    reading = None
    if authorization.removeprefix("Bearer ").count(".") == 2:
        # Only a person's own session can reach the private agent. Anything
        # else is refused below, by the same checks as before.
        try:
            agent.human(current_user, authorization)
        except HTTPException:
            pass
        else:
            reading = read_request(
                db,
                current_user,
                body.message,
                flow_id=None,
                conversation_id=conversation_id,
                request_id=body.request_id,
            )
    row = conversation(db, current_user, conversation_id, write=True)
    flow = visible_flow(db, current_user, row.flow_id)
    session = None
    if flow.builtin_agent:
        session = agent.human(current_user, authorization)
        agent.require_admission(db, current_user, row.flow_id)
        if not body.message.strip():
            raise HTTPException(422, "Enter a message in the console.")
    return _send(db, current_user, row, flow, body, session, reading)


def _send(
    db: Session,
    current_user: models.User,
    row: models.FlowConversation,
    flow: models.Flow,
    body: ConversationSend,
    session: str | None,
    reading: dict[str, Any] | None = None,
    *,
    server: bool = False,
) -> ConversationResponse:
    """Apply the same idempotency, runtime limits and checkpoint checks.

    ``server`` marks a turn whose text this server wrote. It never counts as
    something the person typed, and no client can set it.
    """
    source = "server" if server else body.input_source
    duplicate = crud.find_request(db, row.id, body.request_id)
    if duplicate:
        if duplicate.text != body.message or duplicate.input_source != source:
            raise HTTPException(
                409, "This request ID was already used for a different message."
            )
        return response(db, row, user=current_user)
    private = bool(session and flow.builtin_agent)
    # Its work may still be on the way to storage, so nothing is restored.
    closing = private and crud.closing(row)
    if closing:
        # A run that no worker has taken yet would only start to stop again.
        crud.withdraw_run(db, row)
    if private and crud.restartable(row):
        row.state = "stopped"
    notice = admission_notice(row)
    if notice:
        raise HTTPException(409, notice)
    if private:
        # Before anything waits in line for an answer the day cannot pay for.
        agent.require_room(db, current_user, row, body.message)
    if not (session and flow.builtin_agent and agent.private_rollout()):
        try:
            from_thread.run(
                FlowTriggerService(db)._authorize_flow_run,
                flow,
                AuthorizationContext(
                    account_id=current_user.account_id, db=db, user=current_user
                ),
            )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
    limit = budget_notice(db, row, flow)
    if limit:
        crud.save(
            db,
            row,
            state="failed",
            notice=limit,
            end_requested=True,
            stop_reason="limit",
        )
        raise HTTPException(409, limit)
    native = None
    fresh = False
    if row.state == "stopped":
        try:
            native = None if closing else resume_checkpoint(db, row)
            fresh = closing
        except ValueError as exc:
            if not private:
                crud.save(db, row, state="failed", notice=str(exc))
                raise HTTPException(410, str(exc)) from exc
            # A new workspace reads the earlier turns from this conversation.
            fresh = True
    coming = row.state == "waiting" and row.notice == crud.COMING
    if private:
        crud.fail_open_turn(db, row)
    usage = _usage(reading) if session else None
    if session:
        # What the server saw since the last answer goes with this turn.
        agent_guide.advance(db, row.id, commit=False)
        told = agent_guide.facts(db, row.id, row.turns + 1)
        if read := agent_guide.replaced(db, row.id, row.turns):
            told.append(read)
        if told:
            usage = {**(usage or {}), "facts": told}
        if not server:
            unseen = crud.served_only(db, row)
            context = _context(db, current_user, body.message, first=fresh or unseen)
            if unseen and not fresh:
                # A new workspace is told by its first message instead.
                context[crud.EARLIER] = True
            usage = {**(usage or {}), **context} or None
    crud.admit(
        db,
        row,
        text=body.message,
        request_id=body.request_id,
        starting=native is not None or fresh,
        input_source=source,
        intent=agent.turn_intent(db, current_user, body.message, reading)
        if session and not server
        else None,
        usage=usage,
        broker_session=session,
    )
    if native or fresh:
        from_thread.run(dispatch, db, row, current_user, native)
    else:
        if coming:
            # Its container has not reported yet: nothing is working on this.
            row.state, row.notice = "starting", "Starting your conversation."
        db.commit()
    audit(db, current_user, row, "message_sent", source)
    return response(db, row, user=current_user)


@router.post("/agent/conversations/{conversation_id}/stop")
def stop_agent_turn(
    conversation_id: UUID,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> ConversationResponse:
    """Stop the open turn; the conversation takes the next message after it."""
    agent.human(current_user, authorization)
    row, _ = _panel_thread(db, current_user, conversation_id)
    if crud.stop_turn(db, row):
        audit(db, current_user, row, "turn_stopped")
    return response(db, row, user=current_user)


class AgentContinue(BaseModel):
    """Start the next turn after the last guided step. It carries no text."""

    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    model_id: UUID


@router.post("/agent/conversations/{conversation_id}/continue")
def continue_agent_conversation(
    conversation_id: UUID,
    body: AgentContinue,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> ConversationResponse:
    """Continue once the server saw every step done. Counts and costs as a turn."""
    session = agent.human(current_user, authorization)
    row, flow = _panel_thread(db, current_user, conversation_id)
    state = agent.require_admission(db, current_user, flow.id)
    if body.model_id != state["model_id"]:
        raise HTTPException(409, "The default model changed. Review it before sending.")
    if crud.find_request(db, row.id, body.request_id) is None:
        steps = agent_guide.advance(db, row.id, commit=False)
        if not agent_guide.finished(steps):
            raise HTTPException(409, "The steps are not finished yet.")
    message = ConversationSend(message=agent_guide.CONTINUE, request_id=body.request_id)
    return _send(db, current_user, row, flow, message, session, server=True)


@router.post("/agent/conversations/{conversation_id}/end")
def end_agent_conversation(
    conversation_id: UUID,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> ConversationResponse:
    """End the owner's private thread, even after reaching the daily limit."""
    agent.human(current_user, authorization)
    row, flow = _panel_thread(db, current_user, conversation_id)
    return _end(db, current_user, row, flow)


@router.post(
    "/flow-conversations/{conversation_id}/end", response_model=ConversationResponse
)
@require_permission("execute_flows")
def end_conversation(
    conversation_id: UUID,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> ConversationResponse:
    """End a conversation; the runtime saves its checkpoint before shutdown."""
    row = conversation(db, current_user, conversation_id, write=True)
    return _end(db, current_user, row, visible_flow(db, current_user, row.flow_id))


def _end(
    db: Session,
    current_user: models.User,
    row: models.FlowConversation,
    flow: models.Flow,
) -> ConversationResponse:
    """End only the authorized conversation and cancel its pending holds."""
    if flow.builtin_agent:
        agent_settings.cancel(
            db, row.account_id, "You ended this conversation.", thread_id=row.id
        )
    crud.save(
        db,
        row,
        end_requested=True,
        state="ended" if row.state in {"stopped", "failed"} else row.state,
        notice="You ended this conversation.",
        stop_reason="ended",
    )
    audit(db, current_user, row, "ended")
    return response(db, row, user=current_user)


def runtime_conversation(
    conversation_id: UUID,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
) -> models.FlowConversation:
    """Accept only a capability bound to the current execution and conversation."""
    try:
        claims = jwt.decode(
            authorization.removeprefix("Bearer "),
            settings.security.secret_key,
            algorithms=["HS256"],
            audience="flow-conversation",
            options={
                "require": ["exp", "account_id", "conversation_id", "execution_id"]
            },
        )
        if claims["conversation_id"] != str(conversation_id):
            raise ValueError("conversation mismatch")
        row = crud.get(db, conversation_id, UUID(claims["account_id"]), lock=True)
        if row is None or str(row.execution_id) != claims["execution_id"]:
            raise ValueError("runtime mismatch")
        execution = crud_flow_execution.get(
            db, id=row.execution_id, account_id=row.account_id
        )
        if not execution or execution.status in {
            "SUCCEEDED",
            "FAILED",
            "STOPPED",
            "CANCELLED",
            "ABORTED",
        }:
            raise HTTPException(
                409,
                "This execution has stopped. Its runtime can no longer update the conversation.",
            )
        flow = crud_flow.get(db, id=row.flow_id)
        if flow and flow.builtin_agent is True:
            if not claims.get("builtin_attempt"):
                raise ValueError("Missing runtime attempt")
            attempt = UUID(claims["builtin_attempt"])
            if execution.runtime_attempt_id != attempt:
                raise HTTPException(409, "This runtime was replaced.")
            if row.end_requested and row.stop_reason == "turn_limit":
                return row
            try:
                agent.live_owner(db, row, attempt_id=attempt)
            except HTTPException:
                if not row.end_requested:
                    cancel_owner(db, row.account_id, row.owner_user_id)
                raise
        return row
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise HTTPException(
            401, "This runtime capability is invalid or expired."
        ) from exc


@router.get("/flow-conversations/{conversation_id}/runtime")
def runtime_poll(
    row: models.FlowConversation = Depends(runtime_conversation),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Deliver the admitted turn or request checkpointing and shutdown."""
    expired = row.idle_deadline is not None and row.idle_deadline.replace(
        tzinfo=UTC
    ) <= datetime.now(UTC)
    stop = row.end_requested or expired or row.state in {"failed", "ended"}
    if expired and row.state == crud.WARM:
        # Nobody wrote here. Close it, so a Send that comes now starts its own.
        crud.save(
            db, row, state="ended", end_requested=True, stop_reason="unused_workspace"
        )
    elif row.state == crud.WARM and not stop and row.notice != crud.WARM_READY:
        crud.save(db, row, notice=crud.WARM_READY)
    elif row.state == "waiting" and not stop and row.notice == crud.COMING:
        crud.save(db, row, notice=crud.WAITING)
    elif expired and not row.end_requested and row.stop_reason != YIELDED:
        crud.save(
            db,
            row,
            notice="The idle timeout passed. Saving the checkpoint before stopping.",
            stop_reason="idle_timeout",
        )
    turn = crud.messages(db, row.id, after=max(0, row.turns - 1), limit=1)
    return {
        "stop": stop,
        # The runtime takes a stopped turn too, to give it up in order.
        "interrupt": bool(turn) and turn[0].status == crud.STOPPING,
        "turn": row.turns,
        "message": (
            agent_guide.history(db, row)
            if (turn[0].agent_usage or {}).get(crud.EARLIER)
            else ""
        )
        + agent_guide.message(turn[0].text, turn[0].agent_usage)
        if turn and turn[0].status in {"pending", crud.STOPPING} and not stop
        else None,
    }


@router.post("/flow-conversations/{conversation_id}/runtime")
def runtime_update(
    body: RuntimeTurnUpdate,
    row: models.FlowConversation = Depends(runtime_conversation),
    db: Session = Depends(get_db_session),
) -> dict[str, bool]:
    """Persist an answer snapshot before the next input can be accepted."""
    update = body.model_dump()
    flow = crud_flow.get(
        db, id=row.flow_id, account_id=row.account_id, include_builtin=True
    )
    private = bool(flow and flow.builtin_agent is True)
    if private:
        update["keep"] = True
        shown = agent_answer.checked(
            db,
            row,
            turn=body.turn,
            answer=body.answer,
            # A stopped answer stays as far as it came.
            finished=body.finished and not (body.error or body.interrupted),
        )
        update["answer"], update["replaced"] = shown.text, shown.replaced
        if shown.unanswered:
            update.update(error=True, reason="no_answer")
    try:
        crud.runtime_turn(db, row, **update)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    stop = row.end_requested
    if private and (body.finished or body.error):
        agent.release_unfunded(db, row)
    return {"stop": stop}


@router.get("/flow-conversations/{conversation_id}/turns")
@require_permission("view_runtime_sessions")
def conversation_turns(
    conversation_id: UUID,
    limit: int = Query(50, ge=1, le=50),
    before: int | None = Query(None, ge=1),
    after: int | None = Query(None, ge=0),
    around: int | None = Query(None, ge=1),
    changed_since: int | None = Query(None, ge=0),
    count_only: bool = False,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> TurnWindow:
    """Read the tail or seek by turn without replaying a whole conversation."""
    if sum(value is not None for value in (before, after, around, changed_since)) > 1:
        raise HTTPException(422, "Choose one turn position")
    scope = session_reader.reader_scope(db, current_user)
    summary = session_reader.resolve(
        db, current_user, f"thread-{conversation_id}", scope=scope
    )
    row = crud.get(db, conversation_id, current_user.account_id)
    if not row:
        raise HTTPException(404, "Conversation not found")
    try:
        page = crud.turn_window(
            db,
            row,
            limit=limit,
            before=before,
            after=after,
            around=around,
            changed_since=changed_since,
            count_only=count_only,
            costs=scope.costs,
        )
    except LookupError as exc:
        raise HTTPException(404, "Turn not found") from exc
    return TurnWindow.model_validate(
        {**page, "control": summary.control, "cost_withheld": not scope.costs}
    )
