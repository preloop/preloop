"""Conversation transactions serialize admission across clients and workers."""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    and_,
    case,
    func,
    or_,
    select,
    tuple_,
    update,
)
from sqlalchemy.orm import Session
from sqlalchemy.dialects.postgresql import insert

from preloop.models.crud.model_alias import usage_alias
from preloop.models import models
from preloop.models.crud.api_usage import unpriced_execution_condition
from preloop.schemas.flow_conversation import InteractiveSettings
from preloop.services.conversation_progress import Activity, working_notice


# Set on a turn whose answer the server wrote in place of the model's.
REPLACED = "replaced"
# Set on a turn the server answered itself, so no workspace has seen it.
SERVED = "served"
# Set on a turn whose workspace has to be told about the turns before it.
EARLIER = "earlier"
WAITING = "Waiting for you. The container will stop after the idle timeout."
#: The conversation is answered and its workspace is still on the way.
COMING = "Waiting for you. A workspace is starting for your next message."
#: The conversation is answered and no workspace was started for it.
NO_WORKSPACE = "Waiting for you. A workspace starts with your next message."


def _matching_execution() -> ColumnElement[bool]:
    """Require the current run to belong to the thread's own flow."""
    thread, run = models.FlowConversation, models.FlowExecution
    return or_(
        thread.execution_id.is_(None),
        select(run.id)
        .where(run.id == thread.execution_id, run.flow_id == thread.flow_id)
        .correlate(thread)
        .exists(),
    )


def current_execution(
    db: Session, row: models.FlowConversation
) -> models.FlowExecution | None:
    """Load lifecycle state only for an already authorized conversation.

    A panel owner need not be a session reader. Resolve the persisted binding
    directly instead of granting access to the execution detail endpoint.
    """
    thread, run, flow = models.FlowConversation, models.FlowExecution, models.Flow
    query = (
        select(run)
        .join(thread, thread.execution_id == run.id)
        .join(flow, flow.id == run.flow_id)
        .where(
            thread.id == row.id,
            thread.owner_user_id == row.owner_user_id,
            thread.account_id == row.account_id,
            flow.account_id == row.account_id,
            thread.flow_id == flow.id,
            run.id == row.execution_id,
            run.flow_id == row.flow_id,
        )
        .execution_options(populate_existing=True)
    )
    subject = db.info.get("artifact_reader")
    if isinstance(subject, dict) and (
        str(row.owner_user_id) != subject.get("user_id")
        or str(row.account_id) != subject.get("account_id")
    ):
        query = query.where(flow.builtin_agent.is_(False))
    return db.scalar(query)


def ordinary_conversation() -> ColumnElement[bool]:
    """Exclude personal threads from shared navigation witnesses."""
    flow, thread = models.Flow, models.FlowConversation
    return and_(
        _matching_execution(),
        select(flow.id)
        .where(
            flow.id == thread.flow_id,
            flow.account_id == thread.account_id,
            flow.builtin_agent.is_(False),
        )
        .correlate(thread)
        .exists(),
    )


def get(
    db: Session, conversation_id: UUID, account_id: UUID, *, lock: bool = False
) -> models.FlowConversation | None:
    """Read within an account, optionally taking the admission lock."""
    query = (
        db.query(models.FlowConversation)
        .filter(
            _matching_execution(),
            select(models.Flow.id)
            .where(
                models.Flow.id == models.FlowConversation.flow_id,
                models.Flow.account_id == account_id,
            )
            .exists(),
        )
        .filter_by(id=conversation_id, account_id=account_id)
    )
    if lock:
        query = query.populate_existing().with_for_update()
    return query.first()


def owned(
    db: Session, account_id: UUID, owner_id: UUID, conversation_ids: Sequence[UUID]
) -> set[UUID]:
    """Tell which of these conversations were started by one person.

    Args:
        db: Database session.
        account_id: Account the conversations must belong to.
        owner_id: The person.
        conversation_ids: Candidate ids. Ids of anything else match nothing.

    Returns:
        The ids among the candidates whose stored owner is this person.
    """
    if not conversation_ids:
        return set()
    thread = models.FlowConversation
    return set(
        db.scalars(
            select(thread.id).where(
                thread.id.in_(conversation_ids),
                thread.account_id == account_id,
                thread.owner_user_id == owner_id,
            )
        )
    )


def list_conversations(
    db: Session,
    account_id: UUID,
    *,
    flow_id: UUID | None = None,
    owner_id: UUID | None = None,
    builtin_flow_id: UUID | None = None,
    viewable: Callable[[list[models.Flow]], list[models.Flow]] | None = None,
    offset: int = 0,
    limit: int = 50,
) -> list[tuple[models.FlowConversation, str, bool]]:
    """Page authorized identities and labels without reading any messages.

    An owner alone never grants access to a private flow. A resource authorizer
    can further narrow the set of flows before the visible offset is applied.
    """
    thread, flow = models.FlowConversation, models.Flow
    visible: ColumnElement[bool] = flow.builtin_agent.is_(False)
    if owner_id is not None and builtin_flow_id is not None:
        visible |= (flow.id == builtin_flow_id) & (thread.owner_user_id == owner_id)
    query = (
        db.query(thread, flow.name, flow.builtin_agent)
        .join(flow, thread.flow_id == flow.id)
        .filter(
            thread.account_id == account_id,
            flow.account_id == account_id,
            visible,
            started(),
            _matching_execution(),
        )
        .order_by(thread.created_at.desc(), thread.id.desc())
    )
    if flow_id is not None:
        query = query.filter(thread.flow_id == flow_id)
    if viewable is not None:
        # The plugin accepts flow objects. Probe only flows that can affect this
        # page, in batches. Each denial removes the entire flow from later probes.
        allowed: set[UUID] = set()
        while True:
            prefix = query.with_entities(thread.flow_id).limit(offset + limit)
            candidates = (
                db.query(flow)
                .filter(
                    flow.account_id == account_id,
                    flow.id.in_(prefix),
                    flow.id.notin_(allowed),
                )
                .limit(100)
                .all()
            )
            if not candidates:
                break
            allowed.update(row.id for row in viewable(candidates))
            denied = {row.id for row in candidates} - allowed
            if denied:
                query = query.filter(thread.flow_id.notin_(denied))
            elif len(candidates) < 100:
                break
        query = query.filter(thread.flow_id.in_(allowed))
    return [
        (row, name, builtin) for row, name, builtin in query.offset(offset).limit(limit)
    ]


def page_checkpoints(
    db: Session, rows: list[models.FlowConversation]
) -> dict[tuple[str, str], UUID]:
    """Return usable latest checkpoint ids without fetching encrypted bodies."""
    if not rows:
        return {}
    artifact = models.FlowArtifact
    keys = [(row.flow_id, row.execution_id, str(row.id)) for row in rows]
    latest = (
        db.query(
            artifact.thread_id,
            artifact.kind,
            artifact.id,
            artifact.ciphertext.isnot(None).label("stored"),
            artifact.expires_at,
        )
        .filter(
            artifact.account_id == rows[0].account_id,
            tuple_(artifact.flow_id, artifact.execution_id, artifact.thread_id).in_(
                keys
            ),
            artifact.kind.in_(("native_session", "workspace")),
        )
        .distinct(artifact.thread_id, artifact.kind)
        .order_by(
            artifact.thread_id,
            artifact.kind,
            artifact.created_at.desc(),
            artifact.updated_at.desc(),
        )
    )
    now = datetime.now(UTC)
    return {
        (item.thread_id, item.kind): item.id
        for item in latest
        if item.stored and item.expires_at > now
    }


#: A workspace started before the person sent anything. It has no turns, so it
#: is not a conversation: no list, count or limit of conversations includes it.
WARM = "warm"
#: The origin of such a row. The first message replaces it with the console.
UNUSED = "workspace"
WARM_READY = "The workspace is ready."
#: How long an unused workspace waits, and the most one may be extended to.
WARM_SECONDS = 120
WARM_MAX_SECONDS = 600
_LIVE_RUN = ("PENDING", "INITIALIZING", "STARTING", "RUNNING")


def started() -> ColumnElement[bool]:
    """Leave out workspaces nobody has written in, also after they ended."""
    return models.FlowConversation.origin != UNUSED


def warm_workspace(
    db: Session, flow: models.Flow, owner_id: UUID
) -> models.FlowConversation | None:
    """Lock this person's unused, still running workspace, if there is one."""
    thread, run = models.FlowConversation, models.FlowExecution
    return db.scalar(
        select(thread)
        .join(run, run.id == thread.execution_id)
        .where(
            thread.account_id == flow.account_id,
            thread.flow_id == flow.id,
            thread.owner_user_id == owner_id,
            thread.state == WARM,
            thread.turns == 0,
            thread.end_requested.is_(False),
            thread.idle_deadline > datetime.now(UTC),
            run.flow_id == flow.id,
            run.stop_requested_at.is_(None),
            run.status.in_(_LIVE_RUN),
        )
        .order_by(thread.created_at.desc())
        .limit(1)
        .with_for_update(of=thread)
        .execution_options(populate_existing=True)
    )


def count_warm(db: Session) -> int:
    """Count unused workspaces of every account, starting from active runs.

    A run names its conversation, so rows are read by their primary key and the
    cost follows the runs that are active now, not the conversations kept.
    """
    thread, run = models.FlowConversation, models.FlowExecution
    named = db.execute(
        select(run.id, run.trigger_event_details["_conversation_id"].astext).where(
            run.status.in_(_LIVE_RUN)
        )
    )
    runs: dict[UUID, UUID] = {}
    for run_id, conversation_id in named:
        try:
            runs[UUID(conversation_id or "")] = run_id
        except ValueError:
            continue
    if not runs:
        return 0
    rows = db.execute(
        select(thread.id, thread.execution_id).where(
            thread.id.in_(runs), thread.state == WARM
        )
    )
    return sum(runs[row_id] == execution_id for row_id, execution_id in rows)


def extend_warm(db: Session, row: models.FlowConversation) -> None:
    """Keep an unused workspace a little longer, within its fixed lifetime."""
    limit = row.created_at.replace(tzinfo=UTC) + timedelta(seconds=WARM_MAX_SECONDS)
    row.idle_deadline = min(limit, datetime.now(UTC) + timedelta(seconds=WARM_SECONDS))
    db.commit()


def messages(
    db: Session, conversation_id: UUID, *, after: int = 0, limit: int = 100
) -> list[models.FlowConversationMessage]:
    """Read turns in order; callers authorize the conversation first."""
    return (
        db.query(models.FlowConversationMessage)
        .filter(
            models.FlowConversationMessage.conversation_id == conversation_id,
            models.FlowConversationMessage.turn > after,
        )
        .order_by(models.FlowConversationMessage.turn)
        .limit(limit)
        .all()
    )


def _turn(
    db: Session, conversation_id: UUID, turn: int, *, lock: bool
) -> models.FlowConversationMessage | None:
    """Load one admitted turn, optionally under its row lock."""
    query = db.query(models.FlowConversationMessage).filter_by(
        conversation_id=conversation_id, turn=turn
    )
    if lock:
        query = query.populate_existing().with_for_update()
    return query.first()


def turn_usage(db: Session, conversation_id: UUID, turn: int) -> dict[str, Any]:
    """Return what the server counted and recorded for one agent turn."""
    message = _turn(db, conversation_id, turn, lock=False)
    return dict(message.agent_usage or {}) if message else {}


def recorded(
    db: Session, conversation_id: UUID, key: str, *, keep: int
) -> list[dict[str, Any]]:
    """Collect one kind of server-recorded entry across a conversation.

    Reads at most the ``keep`` latest turns through the unique
    ``(conversation_id, turn)`` index, newest first.

    Args:
        db: Session to read with.
        conversation_id: The conversation whose turns are read.
        key: The list, ``reads`` or ``forms``.
        keep: The most turns read and the most entries returned.

    Returns:
        Distinct entries, the latest turn's first.
    """
    message = models.FlowConversationMessage
    rows = db.scalars(
        select(message.agent_usage)
        .where(
            message.conversation_id == conversation_id,
            message.agent_usage.isnot(None),
        )
        .order_by(message.turn.desc())
        .limit(keep)
    )
    found: list[dict[str, Any]] = []
    for usage in rows:
        for entry in (usage or {}).get(key, []):
            if entry not in found and len(found) < keep:
                found.append(entry)
    return found


def count_turn(
    db: Session,
    conversation_id: UUID,
    turn: int,
    key: str,
    *,
    limit: int,
    amount: int = 1,
) -> int:
    """Count against one bound of a turn, serialized across workers.

    Args:
        db: A session whose transaction this call may commit.
        conversation_id: The conversation that owns the turn.
        turn: The admitted turn number.
        key: The bound, for example ``tools`` or ``cards``.
        limit: The most this turn may reach for the bound.
        amount: How much this call adds.

    Returns:
        The new total. Zero, with nothing counted, when the turn is unknown
        or the amount would pass the limit.
    """
    message = _turn(db, conversation_id, turn, lock=True)
    if message is None:
        return 0
    usage = dict(message.agent_usage or {})
    total = int(usage.get(key, 0)) + amount
    if total > limit:
        return 0
    usage[key] = total
    message.agent_usage = usage
    db.commit()
    return total


def record_turn_entry(
    db: Session,
    conversation_id: UUID,
    turn: int,
    key: str,
    entry: dict[str, Any],
    *,
    keep: int,
) -> None:
    """Remember one server-authored entry of a turn, once, up to ``keep``.

    Args:
        db: A session whose transaction this call commits.
        conversation_id: The conversation that owns the turn.
        turn: The admitted turn number.
        key: The list, ``reads`` or ``forms``.
        entry: Server data only. Never text from a model or a request value.
        keep: The most entries the list holds.
    """
    message = _turn(db, conversation_id, turn, lock=True)
    if message is None:
        return
    usage = dict(message.agent_usage or {})
    entries = list(usage.get(key, []))
    if entry not in entries and len(entries) < keep:
        entries.append(entry)
        usage[key] = entries
        message.agent_usage = usage
    db.commit()


#: How long a repeated first message is recognised without its workspace.
_REPEAT_WINDOW = timedelta(hours=1)


def find_first_request(
    db: Session, account_id: UUID, owner_id: UUID, request_id: UUID
) -> tuple[models.FlowConversation, models.FlowConversationMessage] | None:
    """Find the conversation a person's first message already started.

    A claimed workspace keeps its own ID, so the request ID alone does not name
    the conversation. Reads this account's recent conversations by their index
    and one turn of each by its unique key.

    Args:
        db: Database session.
        account_id: The person's account.
        owner_id: The person.
        request_id: The ID of the first message.

    Returns:
        The conversation and its first message, or None.
    """
    thread, message = models.FlowConversation, models.FlowConversationMessage
    since = datetime.now(UTC).replace(tzinfo=None) - _REPEAT_WINDOW
    found = db.execute(
        select(thread, message)
        .join(message, and_(message.conversation_id == thread.id, message.turn == 1))
        .where(
            thread.account_id == account_id,
            thread.owner_user_id == owner_id,
            thread.created_at > since,
            message.request_id == request_id,
        )
        .limit(1)
    ).first()
    return (found[0], found[1]) if found else None


def find_request(
    db: Session, conversation_id: UUID, request_id: UUID
) -> models.FlowConversationMessage | None:
    """Find a previously admitted request while holding the conversation lock."""
    return (
        db.query(models.FlowConversationMessage)
        .filter_by(conversation_id=conversation_id, request_id=request_id)
        .first()
    )


def create(
    db: Session,
    *,
    conversation_id: UUID,
    flow: models.Flow,
    owner: models.User,
    policy: InteractiveSettings,
    origin: str = "console",
    warm: bool = False,
) -> models.FlowConversation:
    """Create a conversation, or a workspace that waits for one, uncommitted."""
    values = dict(
        id=conversation_id,
        account_id=flow.account_id,
        flow_id=flow.id,
        owner_user_id=owner.id,
        max_turns=policy.max_turns,
        idle_timeout_seconds=policy.idle_timeout_seconds,
        turns=0,
        state=WARM if warm else "starting",
        notice="Starting your conversation.",
        end_requested=False,
        origin=UNUSED if warm else origin,
        idle_deadline=datetime.now(UTC) + timedelta(seconds=WARM_SECONDS)
        if warm
        else None,
    )
    db.execute(
        insert(models.FlowConversation)
        .values(**values)
        .on_conflict_do_nothing(index_elements=["id"])
    )
    row = get(db, conversation_id, flow.account_id, lock=True)
    if row is None or row.flow_id != flow.id or row.owner_user_id != owner.id:
        raise ValueError("This request ID already belongs to another conversation.")
    return row


def admit(
    db: Session,
    row: models.FlowConversation,
    *,
    text: str,
    request_id: UUID,
    starting: bool,
    input_source: str = "typed",
    broker_session: str | None = None,
    intent: dict[str, object] | None = None,
    usage: dict[str, Any] | None = None,
) -> models.FlowConversationMessage:
    """Reserve exactly one turn; callers hold the conversation row lock.

    ``usage`` starts the turn's server-kept counters, for example with the
    model request that read the message.
    """
    row.broker_session = broker_session
    row.stop_reason = None
    row.turns += 1
    row.state = "starting" if starting else "working"
    row.notice = (
        "Starting your conversation."
        if starting
        else "The agent is working. Wait for its answer before sending another message."
    )
    row.idle_deadline = None
    message = models.FlowConversationMessage(
        conversation_id=row.id,
        request_id=request_id,
        turn=row.turns,
        text=text,
        input_source=input_source,
        agent_intent=intent,
        agent_usage=usage,
        answer="",
        status="pending",
        execution_id=None if starting else row.execution_id,
    )
    db.add(message)
    db.flush()
    return message


def claim_warm(
    db: Session,
    row: models.FlowConversation,
    *,
    text: str,
    request_id: UUID,
    input_source: str,
    broker_session: str | None,
    intent: dict[str, object] | None,
    usage: dict[str, Any] | None = None,
    answer: str = "",
) -> None:
    """Turn a waiting workspace into a conversation with its first turn.

    The caller holds the row lock, so an idle stop and a Send cannot both win.
    With an ``answer`` the server already answered, and the workspace waits for
    the message after it.
    """
    from .session_binding import bind_run

    ready = row.notice == WARM_READY
    row.origin = "console"
    row.created_at = datetime.now(UTC).replace(tzinfo=None)
    admit(
        db,
        row,
        text=text,
        request_id=request_id,
        starting=False,
        input_source=input_source,
        broker_session=broker_session,
        intent=intent,
        usage=usage,
    )
    if not ready:
        row.state = "starting"
        row.notice = "Starting your conversation."
    db.flush()
    bind_run(db, row.account_id, str(row.execution_id))
    if answer:
        serve(db, row, answer)
        await_next(db, row, ready=ready)
    db.commit()


def serve(db: Session, row: models.FlowConversation, answer: str) -> None:
    """Answer the turn just admitted with the server's own words, uncommitted.

    No model is asked and no workspace has to run for it. The caller holds the
    row lock and decides whether a workspace starts for the next message.

    Args:
        db: Database session.
        row: The conversation, whose latest turn is still pending.
        answer: What the person reads.
    """
    message = _turn(db, row.id, row.turns, lock=False)
    assert message is not None
    message.answer, message.status = answer, "completed"
    message.agent_usage = {**(message.agent_usage or {}), SERVED: True}
    row.broker_session = None
    row.state, row.notice, row.idle_deadline = "stopped", NO_WORKSPACE, None
    db.flush()


def await_next(
    db: Session, row: models.FlowConversation, *, ready: bool = False
) -> None:
    """Let a workspace wait for the message after a served turn. Commits."""
    save(
        db,
        row,
        state="waiting",
        notice=WAITING if ready else COMING,
        idle_deadline=datetime.now(UTC) + timedelta(seconds=row.idle_timeout_seconds),
    )


def served_only(db: Session, row: models.FlowConversation) -> bool:
    """Whether the server answered every turn so far, so no model saw one.

    Only the first turn is ever served, so more turns settle it unread.
    """
    return row.turns == 1 and turn_usage(db, row.id, 1).get(SERVED) is True


def bind_execution(
    db: Session, row: models.FlowConversation, execution_id: UUID
) -> None:
    """Bind the reserved turn before dispatch can reach a worker."""
    from .session_binding import bind_run

    row.execution_id = execution_id
    db.query(models.FlowConversationMessage).filter_by(
        conversation_id=row.id, turn=row.turns
    ).update({"execution_id": execution_id})
    db.flush()
    bind_run(db, row.account_id, str(execution_id))


def save(db: Session, row: models.FlowConversation, **changes: object) -> None:
    """Persist a transition under the caller's admission lock."""
    _apply(row, changes)
    db.add(row)
    db.commit()


def save_page(
    db: Session,
    rows: list[models.FlowConversation],
    changes: dict[UUID, dict[str, object]],
) -> None:
    """Commit recovered states together and reload expired rows in one read."""
    if not changes or not rows:
        return
    ids = [row.id for row in rows]
    account_id = rows[0].account_id
    for row in rows:
        if row.id in changes:
            _apply(row, changes[row.id])
    db.commit()
    thread = models.FlowConversation
    db.query(thread).filter(thread.account_id == account_id, thread.id.in_(ids)).all()


def _apply(row: models.FlowConversation, changes: dict[str, object]) -> None:
    """Clear the broker session on every terminal transition."""
    if changes.get("state") in {"failed", "ended", "stopped"} or changes.get(
        "end_requested"
    ):
        row.broker_session = None
    for key, value in changes.items():
        setattr(row, key, value)


#: What a person reads when a model request is refused or cannot be made, by the
#: code the runtime reports. The runtime sends the code, never the words.
TURN_FAILURES = {
    "daily_cap": (
        "What is left of today's amount for the Preloop agent does not cover "
        "another answer. It resets at midnight UTC. To continue now, set a model "
        "with your own API key in Models and start a new conversation."
    ),
    "daily_held": (
        "Other requests in progress are using the rest of today's amount for the "
        "Preloop agent. Ask again in a few minutes."
    ),
    "allowance": (
        "The allowance for built-in models cannot cover this turn. Built-in "
        "allowance in Spend shows when it renews and how to add credit. To "
        "continue now, set your own model in Models and start a new conversation."
    ),
    "budget": (
        "A budget on this account stopped this turn. An account admin can review "
        "it in Budgets. Then ask again."
    ),
    "request_limit": (
        "This question took more steps than one turn allows. Ask again to go on "
        "from here, or ask for one part of it."
    ),
    "no_answer": "The agent stopped before it had an answer. Ask again.",
    "model_unavailable": (
        "The model could not be reached. Ask again in a moment, or choose another "
        "model in Models."
    ),
}


def restartable(row: models.FlowConversation) -> bool:
    """Whether a private conversation without a workspace takes a new message.

    Only the turn failed, or the workspace is closing. A conversation that
    ended or used up its own limits stays closed.
    """
    return (
        (row.state in {"stopped", "failed"} or closing(row))
        and not row.end_requested
        and row.stop_reason != "limit"
        and row.turns < row.max_turns
    )


def closing(row: models.FlowConversation, now: datetime | None = None) -> bool:
    """Whether the workspace of an answered conversation is shutting down.

    Its idle time is over, or it made room for another conversation. It takes
    no more messages and may not have saved its work yet.
    """
    due = row.idle_deadline
    return (
        row.state == "waiting"
        and not row.end_requested
        and due is not None
        and due.replace(tzinfo=UTC) <= (now or datetime.now(UTC))
    )


def fail_open_turn(db: Session, row: models.FlowConversation) -> None:
    """Close a turn whose run is gone, uncommitted. No runtime will do it."""
    message = models.FlowConversationMessage
    db.execute(
        update(message)
        .where(
            message.conversation_id == row.id,
            message.status.in_(("pending", "working", STOPPING)),
        )
        .values(
            status=case((message.status == STOPPING, "interrupted"), else_="failed")
        )
        .execution_options(synchronize_session="fetch")
    )


def waiting_in_line(
    db: Session, row: models.FlowConversation
) -> list[models.FlowConversation]:
    """Lock this person's other turns whose run has not started yet."""
    thread = models.FlowConversation
    return list(
        db.scalars(
            select(thread)
            .where(
                thread.account_id == row.account_id,
                thread.flow_id == row.flow_id,
                thread.owner_user_id == row.owner_user_id,
                thread.id != row.id,
                thread.state == "starting",
                thread.turns > 0,
                thread.end_requested.is_(False),
            )
            .order_by(thread.created_at)
            .limit(20)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
    )


def refuse_unstarted(db: Session, row: models.FlowConversation, reason: str) -> bool:
    """Fail a turn that still waits in line, and keep its conversation.

    Args:
        db: Database session.
        row: The conversation, locked by the caller.
        reason: Why it cannot run, a key of ``TURN_FAILURES``.

    Returns:
        False when a worker already has its run, which then reports itself.
    """
    if not withdraw_run(db, row):
        return False
    fail_open_turn(db, row)
    earlier = _turn(db, row.id, row.turns - 1, lock=False)
    if earlier and earlier.execution_id:
        row.execution_id = earlier.execution_id
    save(
        db,
        row,
        state="stopped",
        notice=TURN_FAILURES[reason],
        stop_reason=reason,
        idle_deadline=None,
    )
    return True


def fail_dispatch(
    db: Session, row: models.FlowConversation, notice: str, *, keep: bool = False
) -> None:
    """Keep the admitted turn and any committed execution visible after refusal.

    ``keep`` leaves the conversation open for the next message.
    """
    db.query(models.FlowConversationMessage).filter_by(
        conversation_id=row.id, turn=row.turns, status="pending"
    ).update({"status": "failed"})
    save(
        db,
        row,
        state="stopped" if keep else "failed",
        notice=notice,
        stop_reason="dispatch_failed",
        idle_deadline=None,
    )


#: The person stopped this turn and its runtime has not confirmed it yet.
STOPPING = "stopping"


def stop_turn(db: Session, row: models.FlowConversation) -> bool:
    """Ask the runtime to give up the open turn and keep the conversation.

    The person's broker session goes first, so nothing the agent still attempts
    in this turn can read or change the account.

    Args:
        db: Database session.
        row: The conversation, locked by the caller.

    Returns:
        False when no turn is open, or it is already being stopped.
    """
    from .agent_settings import close_holds

    if row.state not in {"starting", "working"} or row.end_requested:
        return False
    message = db.scalar(
        select(models.FlowConversationMessage).where(
            models.FlowConversationMessage.conversation_id == row.id,
            models.FlowConversationMessage.turn == row.turns,
            models.FlowConversationMessage.status.in_(("pending", "working")),
        )
    )
    if message is None:
        return False
    message.status = STOPPING
    close_holds(db, row)
    row.broker_session = None
    if withdraw_run(db, row):
        _settle_unstarted(db, row, message)
    db.commit()
    return True


def withdraw_run(db: Session, row: models.FlowConversation) -> bool:
    """Stop this turn's run if no worker has taken it, for example in a queue.

    The row lock decides against a worker that takes the run at this moment:
    then the runtime gives the turn up itself, as for any other Stop.
    """
    from preloop.models.crud import crud_flow_execution

    run = models.FlowExecution
    waiting = db.scalar(
        select(run.id)
        .where(
            run.id == row.execution_id,
            run.status == "PENDING",
            run.orchestrator_worker_id.is_(None),
            run.launch_requested_at.is_(None),
            run.agent_session_reference.is_(None),
        )
        .with_for_update(skip_locked=True)
    )
    return waiting is not None and crud_flow_execution.mark_stopped(
        db,
        execution_id=waiting,
        error_message="Stopped before it started.",
        confirm_if_never_launched=True,
        commit=False,
    )


def _settle_unstarted(
    db: Session,
    row: models.FlowConversation,
    message: models.FlowConversationMessage,
) -> None:
    """Close a turn whose run never started.

    An earlier run still holds the conversation's saved work, so the next
    message resumes from it. Without one there is nothing to continue.
    """
    message.status = "interrupted"
    row.idle_deadline = None
    earlier = _turn(db, row.id, row.turns - 1, lock=False)
    if earlier and earlier.execution_id:
        row.execution_id = earlier.execution_id
        row.state = "stopped"
        row.notice = "You stopped this message. Send another one to go on."
        return
    row.state, row.end_requested, row.stop_reason = "ended", True, "ended"
    row.notice = "You stopped this before it started. Start a new conversation."


def runtime_turn(
    db: Session,
    row: models.FlowConversation,
    *,
    turn: int,
    answer: str,
    finished: bool,
    error: bool,
    interrupted: bool = False,
    reason: str | None = None,
    activity: Activity | None = None,
    tool: str | None = None,
    replaced: bool = False,
    keep: bool = False,
) -> None:
    """Persist a retryable answer snapshot and release the input gate.

    Args:
        db: Database session.
        row: The conversation, locked by the caller.
        turn: The turn this snapshot belongs to.
        answer: The answer so far.
        finished: The turn is over.
        error: The turn failed.
        interrupted: The person ended the conversation during the turn.
        reason: Why it failed, a key of ``TURN_FAILURES``, when that is known.
        activity: The step the runtime reports.
        tool: The tool it uses at that step.
        replaced: The server wrote this answer, not the model.
        keep: A failed turn leaves the conversation open for the next message.

    Raises:
        ValueError: The turn is not the active one, or cannot be interrupted.
    """
    message = (
        db.query(models.FlowConversationMessage)
        .filter_by(conversation_id=row.id, turn=turn, execution_id=row.execution_id)
        .first()
    )
    if message is None or turn != row.turns:
        raise ValueError("This turn no longer belongs to the active runtime.")
    if message.status in {"completed", "failed", "interrupted"}:
        return
    stopping = message.status == STOPPING
    if interrupted and not (row.end_requested or stopping):
        raise ValueError("Nobody asked to interrupt this turn.")
    message.answer = answer
    if replaced:
        message.agent_usage = {**(message.agent_usage or {}), REPLACED: True}
    message.status = "failed" if error else "completed" if finished else "working"
    if stopping and not (finished or error):
        message.status = STOPPING
    if interrupted:
        message.status = "interrupted"
    row.state = "working"
    row.notice = working_notice(activity, tool)
    if finished or error:
        if row.broker_session and (
            error or row.turns >= row.max_turns or row.end_requested
        ):
            from .agent_settings import close_holds

            close_holds(db, row)
        row.broker_session = None
    if error:
        row.notice = TURN_FAILURES.get(
            reason or "",
            "The agent could not finish this turn. "
            + ("Ask again." if keep else "Start a new conversation."),
        )
        row.stop_reason = reason if reason in TURN_FAILURES else "failed"
    if error and not keep:
        row.state = "failed"
    elif finished or error:
        if row.turns >= row.max_turns or row.end_requested:
            row.end_requested = True
            row.stop_reason = "turn_limit" if row.turns >= row.max_turns else "ended"
            row.notice = (
                "The turn limit was reached. Saving the conversation."
                if row.stop_reason == "turn_limit"
                else "Ending the conversation."
            )
        else:
            row.state = "waiting"
            if not error:
                row.notice = WAITING
            row.idle_deadline = datetime.now(UTC) + timedelta(
                seconds=row.idle_timeout_seconds
            )
    db.commit()


def executions(db: Session, conversation_id: UUID) -> list[UUID]:
    """Return every execution whose gateway usage belongs to this conversation."""
    return [
        item[0]
        for item in db.query(models.FlowConversationMessage.execution_id)
        .filter(
            models.FlowConversationMessage.conversation_id == conversation_id,
            models.FlowConversationMessage.execution_id.is_not(None),
        )
        .group_by(models.FlowConversationMessage.execution_id)
        .order_by(func.min(models.FlowConversationMessage.turn))
        .all()
    ]


def earlier_execution(
    db: Session, row: models.FlowConversation, execution_id: UUID
) -> models.FlowExecution | None:
    """Load the run of an earlier turn of an already authorized conversation.

    A conversation points to its newest run only, so the run that saved a
    checkpoint is found by the turn it answered.

    Args:
        db: Session to read with.
        row: The conversation.
        execution_id: The run that answered one of its turns.

    Returns:
        The run, or None when it answered no turn here or its flow is another.
    """
    message, run = models.FlowConversationMessage, models.FlowExecution
    return db.scalar(
        select(run)
        .where(
            run.id == execution_id,
            run.flow_id == row.flow_id,
            select(message.id)
            .where(
                message.conversation_id == row.id,
                message.execution_id == run.id,
            )
            .exists(),
        )
        .execution_options(populate_existing=True)
    )


def turn_window(
    db: Session,
    row: models.FlowConversation,
    *,
    limit: int,
    before: int | None,
    after: int | None,
    around: int | None,
    changed_since: int | None,
    count_only: bool,
    costs: bool,
) -> dict[str, object]:
    """Return bounded previews, including changes to the same incomplete answer."""
    from sqlalchemy import or_, select

    from .runtime_session import _exclude_internal_usage_condition

    from preloop.schemas.session_reader import Turn
    from preloop.services.session_search_index import redact_text

    message = models.FlowConversationMessage
    condition = message.conversation_id == row.id
    total, watermark = db.execute(
        select(func.count(), func.coalesce(func.max(message.reader_revision), 0)).where(
            condition
        )
    ).one()
    result: dict[str, object] = {"total": total, "watermark": watermark, "items": []}
    if count_only:
        return result
    query = select(
        message.id,
        message.created_at,
        message.execution_id,
        message.turn,
        message.status,
        func.left(message.text, 513).label("prompt"),
        func.left(message.answer, 1025).label("answer"),
    ).where(condition)
    if before is not None:
        query = query.where(message.turn < before)
    if after is not None:
        query = query.where(message.turn > after)
    if around is not None:
        query = query.where(message.turn >= max(1, around - limit // 2))
    if changed_since is not None:
        query = query.where(message.reader_revision > changed_since)
    forward = after is not None or around is not None or changed_since is not None
    rows = list(
        db.execute(
            query.order_by(message.turn if forward else message.turn.desc()).limit(
                limit + 1
            )
        )
    )
    overflow = len(rows) > limit
    if overflow:
        rows.pop()
    if not forward:
        rows.reverse()
    if around is not None and not any(item.turn == around for item in rows):
        raise LookupError("Turn not found")
    if changed_since is not None and (overflow or changed_since > watermark):
        return {**result, "reset": True}
    if rows and changed_since is None:
        if rows[0].turn > 1:
            result["next_before"] = str(rows[0].turn)
        if rows[-1].turn < row.turns:
            result["next_after"] = str(rows[-1].turn)
    if not rows:
        return result
    # Match the explicit execution first, then its admitted turn interval.
    # Multiple container runs must never duplicate the thread's spend.
    usage = models.ApiUsage
    intervals = (
        select(
            message.id,
            message.execution_id,
            message.created_at,
            func.lead(message.created_at)
            .over(partition_by=message.execution_id, order_by=message.turn)
            .label("until"),
        )
        .where(condition)
        .subquery()
    )
    i = intervals.c
    unit = case(
        (
            usage.estimated_cost.is_not(None),
            func.upper(func.coalesce(usage.currency, "USD")),
        )
    )
    metrics = (
        select(
            i.id,
            usage_alias(db, row.account_id).label("model_alias"),
            func.sum(usage.total_tokens).over(partition_by=i.id).label("tokens"),
            func.sum(usage.estimated_cost).over(partition_by=i.id).label("cost"),
            func.min(unit).over(partition_by=i.id).label("low"),
            func.max(unit).over(partition_by=i.id).label("high"),
            func.count()
            .filter(unpriced_execution_condition())
            .over(partition_by=i.id)
            .label("unpriced"),
            func.count()
            .filter(usage.cost_source == "subscription")
            .over(partition_by=i.id)
            .label("covered"),
            func.count().over(partition_by=i.id).label("requests"),
        )
        .select_from(intervals)
        .join(usage, usage.flow_execution_id == i.execution_id)
        .where(
            i.id.in_([item.id for item in rows]),
            usage.account_id == row.account_id,
            usage.action_type == "model_gateway",
            _exclude_internal_usage_condition(),
            usage.timestamp >= i.created_at,
            or_(i.until.is_(None), usage.timestamp < i.until),
        )
        .distinct(i.id)
        .order_by(i.id, usage.timestamp.desc(), usage.id.desc())
    )
    measured = {metric.id: metric for metric in db.execute(metrics)}
    turns = []
    for item in rows:
        metric = measured.get(item.id)
        turn = Turn(
            model=metric.model_alias if metric else None,
            total_tokens=metric.tokens if metric else None,
            estimated_cost=None,
            id=item.id,
            turn=item.turn,
            status=item.status,
            execution_id=item.execution_id,
            timestamp=item.created_at.replace(tzinfo=UTC),
            prompt=redact_text(item.prompt)[0][:512],
            answer=redact_text(item.answer)[0][:1024],
            truncated=len(item.prompt) > 512 or len(item.answer) > 1024,
        )
        if costs and metric:
            turn.unpriced_requests = metric.unpriced
            turn.covered_requests = metric.covered
            turn.request_count = metric.requests
            turn.currency = (
                (metric.low or "USD") if metric.low == metric.high else "MIXED"
            )
            turn.estimated_cost = metric.cost if metric.low == metric.high else None
        turns.append(turn)
    result["items"] = turns
    return result
