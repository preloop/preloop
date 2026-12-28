"""Workspace slots that the Preloop agent's conversations hold.

An answered conversation keeps its container until the idle timeout, so its
next answer starts at once. That is a courtesy. It must not make somebody wait
who has asked a question, because the conversation goes on without it: the next
message starts a workspace from the saved work.

Callers hold the account's admission lock, so two workers never free the same
slot twice.
"""

from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models

from .flow_conversation import _LIVE_RUN, UNUSED, WARM

#: Why such a workspace stopped.
YIELDED = "yielded"
YIELDED_NOTICE = (
    "The workspace closed to make room for another conversation. "
    "Send a message to go on."
)
#: A workspace that was asked to stop frees its slot within this time. After it
#: another one is asked, so one stuck container cannot hold up a question.
CLOSING_SECONDS = 30


class Slot(NamedTuple):
    """One live run of the agent and the conversation it serves."""

    run_id: UUID
    status: str
    claimed: bool
    queued: bool
    stop_requested_at: datetime | None
    thread: models.FlowConversation
    #: When the conversation moved to a newer run. This one is closing.
    left_at: datetime | None = None

    @property
    def deadline(self) -> datetime | None:
        """When its workspace stops by itself."""
        if self.left_at is not None:
            return self.left_at
        due = self.thread.idle_deadline
        return due.replace(tzinfo=UTC) if due else None

    def waiting(self) -> bool:
        """Whether a person's question waits here for a slot."""
        return (
            self.status == "PENDING"
            and self.queued
            and not self.claimed
            and self.thread.state == "starting"
            and self.thread.turns > 0
            and not self.thread.end_requested
        )

    def closing(self, now: datetime) -> bool:
        """Whether its workspace was just told to stop, by whoever it was."""
        since = now - timedelta(seconds=CLOSING_SECONDS)
        asked = (self.stop_requested_at, self.deadline)
        return self.claimed and any(at and since < at <= now for at in asked)

    def idle(self, now: datetime) -> bool:
        """Whether its workspace runs and nobody waits for anything in it."""
        due = self.deadline
        return (
            self.status == "RUNNING"
            and self.stop_requested_at is None
            and self.left_at is None
            and self.thread.state in {"waiting", WARM}
            and not self.thread.end_requested
            and due is not None
            and due > now
        )


def live(db: Session, flow_id: UUID) -> list[Slot]:
    """Read the agent's live runs in one account, each with its conversation.

    A run names its conversation, so conversations are read by primary key and
    the cost follows the runs that are active now, not the conversations kept.

    Args:
        db: Database session.
        flow_id: The account's host flow of the agent.
    """
    thread, run = models.FlowConversation, models.FlowExecution
    named: dict[UUID, tuple[UUID, str, bool, bool, datetime | None]] = {}
    started: dict[UUID, datetime | None] = {}
    # A conversation has two runs while its old workspace closes and the next
    # message already waits for a new one.
    owners: dict[UUID, UUID] = {}
    found: Any = db.execute(
        select(
            run.id,
            run.status,
            run.orchestrator_worker_id,
            run.agent_session_reference,
            run.queued_reason,
            run.stop_requested_at,
            run.start_time,
            run.trigger_event_details["_conversation_id"].astext,
        ).where(run.flow_id == flow_id, run.status.in_(_LIVE_RUN))
    )
    for item in found.all():
        run_id, status, worker, reference, reason, stop, began, identity = tuple(item)
        try:
            owners[run_id] = UUID(identity or "")
            started[run_id] = began.replace(tzinfo=UTC) if began else None
            named[run_id] = (
                run_id,
                status,
                bool(worker or reference),
                reason is not None,
                stop,
            )
        except ValueError:
            continue
    if not named:
        return []
    rows = {
        row.id: row
        for row in db.scalars(
            select(thread)
            .where(thread.id.in_(set(owners.values())), thread.flow_id == flow_id)
            .execution_options(populate_existing=True)
        )
    }
    slots = []
    for run_id, identity in owners.items():
        row = rows.get(identity)
        if row is None:
            continue
        if row.execution_id == run_id:
            slots.append(Slot(*named[run_id], row))
        elif row.execution_id in named and named[run_id][2]:
            # Told to stop when the conversation moved on to its new run.
            slots.append(Slot(*named[run_id], row, left_at=started[row.execution_id]))
    return slots


def open_reviews(
    db: Session, rows: list[models.FlowConversation], now: datetime
) -> set[UUID]:
    """Tell which conversations have a change that waits for a decision.

    Confirming one needs the live run, so its workspace has to stay.
    """
    if not rows:
        return set()
    hold, plan = models.AgentHold, models.ActionPlan
    names = {str(row.id): row.id for row in rows}
    held = db.scalars(
        select(hold.payload["conversation_id"].astext).where(
            hold.account_id == rows[0].account_id,
            hold.user_id.in_({row.owner_user_id for row in rows}),
            hold.status.in_(("held", "ready", "applying")),
            hold.expires_at > now,
        )
    )
    planned = db.scalars(
        select(plan.conversation_id).where(
            plan.conversation_id.in_(names.values()),
            plan.status.in_(("preview", "awaiting", "applying")),
            plan.expires_at > now,
        )
    )
    return {names[name] for name in held if name in names} | set(planned)


def _asked(db: Session, execution: models.FlowExecution) -> UUID | None:
    """Name the agent's flow when this run carries a person's question."""
    details = execution.trigger_event_details
    if not isinstance(details, dict) or not details.get("_conversation_id"):
        return None
    thread, flow = models.FlowConversation, models.Flow
    try:
        identity = UUID(str(details["_conversation_id"]))
    except ValueError:
        return None
    return db.scalar(
        select(flow.id)
        .join(thread, thread.flow_id == flow.id)
        .where(
            thread.id == identity,
            thread.execution_id == execution.id,
            thread.turns > 0,
            # An answered conversation whose workspace is still on the way.
            thread.state != "waiting",
            flow.id == execution.flow_id,
            flow.builtin_agent.is_(True),
        )
    )


def is_question(db: Session, execution_id: object) -> bool:
    """Whether this run carries a person's question to the agent."""
    thread, flow, run = models.FlowConversation, models.Flow, models.FlowExecution
    found = db.scalar(
        select(flow.builtin_agent)
        .join(run, run.flow_id == flow.id)
        .join(thread, thread.flow_id == flow.id)
        .where(run.id == execution_id, thread.execution_id == run.id, thread.turns > 0)
    )
    return found is True


def make_room(
    db: Session, execution: models.FlowExecution, *, free: int, admitted: bool
) -> int:
    """Stop the workspaces that a person's question would otherwise wait behind.

    Unused workspaces go first, then the conversation that has been idle for
    the longest time. A conversation with a running or queued turn or an open
    review stays, and runs of other flows are never looked at.

    The slot counts until its container is gone. So when a question takes the
    account's last slot, one idle conversation closes at once, and the next
    question finds a free slot instead of waiting for a container to stop.

    Uncommitted. The caller commits together with its admission decision.

    Args:
        db: Database session that holds the account's admission lock.
        execution: The run being admitted or held back.
        free: Slots the account has left after this decision.
        admitted: Whether the run got its slot.

    Returns:
        How many workspaces were asked to stop.
    """
    if free > 0 or (flow_id := _asked(db, execution)) is None:
        return 0
    now = datetime.now(UTC)
    slots = live(db, flow_id)
    wanted = 1 if admitted else sum(slot.waiting() for slot in slots)
    wanted -= sum(slot.closing(now) for slot in slots)
    idle = [slot for slot in slots if slot.idle(now)]
    if admitted:
        # Nobody waits yet, and an unused workspace answers its owner faster.
        idle = [slot for slot in idle if slot.thread.state != WARM]
    if wanted <= 0 or not idle:
        return 0
    kept = open_reviews(db, [slot.thread for slot in idle], now)
    idle.sort(key=lambda slot: (slot.thread.state != WARM, slot.deadline))
    stopped = 0
    for slot in idle:
        if stopped == wanted:
            break
        if slot.thread.id not in kept and _stop(db, slot.thread.id, now):
            stopped += 1
    return stopped


def _stop(db: Session, conversation_id: UUID, now: datetime) -> bool:
    """Bring one idle deadline forward, unless a message is arriving right now."""
    thread = models.FlowConversation
    row = db.scalar(
        select(thread)
        .where(
            thread.id == conversation_id,
            thread.state.in_(("waiting", WARM)),
            thread.end_requested.is_(False),
            thread.idle_deadline > now,
        )
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    if row is None:
        return False
    row.idle_deadline = now
    if row.state != WARM:
        row.stop_reason, row.notice = YIELDED, YIELDED_NOTICE
    return True


class Wait(NamedTuple):
    """What fills the account while one person's question waits."""

    #: Running flows, for the caller to reduce to what the person may see.
    flows: list[models.Flow]
    #: This person's other conversations that hold a workspace, oldest first.
    own: list[models.FlowConversation]
    #: Whether something else in the account holds a workspace as well.
    others: bool
    #: Whether a workspace is stopping, so a slot is about to be free.
    closing: bool
    #: Which of the person's own conversations have an open review.
    reviews: set[UUID]


def waiting_behind(db: Session, row: models.FlowConversation) -> Wait:
    """Read what holds the slots a waiting question needs.

    Args:
        db: Database session.
        row: The waiting conversation, already authorized for its owner.
    """
    from preloop.models.crud import crud_flow_execution

    now = datetime.now(UTC)
    slots = [
        slot
        for slot in live(db, row.flow_id)
        if slot.claimed and slot.run_id != row.execution_id
    ]
    closing = [slot for slot in slots if slot.closing(now)]
    staying = [slot for slot in slots if slot not in closing]
    own = [
        slot.thread
        for slot in staying
        if slot.thread.owner_user_id == row.owner_user_id
        and slot.left_at is None
        and slot.thread.origin != UNUSED
        and not slot.thread.end_requested
    ]
    # An answered one first: ending it interrupts nothing.
    own.sort(key=lambda item: (item.state != "waiting", item.created_at))
    running = crud_flow_execution.admitted_flow_ids(db, account_id=row.account_id)
    flow_ids = [item for item in running if item != row.flow_id]
    known = {
        flow.id: flow
        for flow in db.scalars(select(models.Flow).where(models.Flow.id.in_(flow_ids)))
    }
    return Wait(
        flows=[known[item] for item in flow_ids if item in known],
        own=own,
        others=len(own) < len(staying),
        closing=bool(closing),
        reviews=open_reviews(db, own, now),
    )
