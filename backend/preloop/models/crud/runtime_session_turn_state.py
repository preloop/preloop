"""Derive ``runtime_session.turn_state`` on write.

One agent state per session, so lists and headers stop guessing "working"
from recency. The state moves on the rows that already describe a turn:

* ``user_prompt`` opens a turn: ``working``. It is the only row that moves a
  finished turn (``your_turn``) back to working;
* ``tool_end`` keeps an open turn ``working`` and changes nothing else, so a
  late PostToolUse after Stop does not reopen the turn;
* a pending approval for the session means ``waiting_for_approval``; it
  stays until the last pending approval is resolved, even across a turn
  end, and then the state returns to ``working`` or ``your_turn`` by the
  turn's own bounds;
* a pending call whose agent has gone holds nothing up, so it does not count;
* ``turn_end`` and ``waiting_for_input`` mean ``your_turn``;
* ``session_end`` means ``ended`` while ``ended_at`` is set. Reopening a
  session clears the turn (:func:`reset_turn`).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from sqlalchemy import ColumnElement, and_, event, func, or_
from sqlalchemy.orm import Session

from preloop.models import models

RuntimeSession = models.RuntimeSession
ApprovalRequest = models.ApprovalRequest

TURN_STATE_WORKING = "working"
TURN_STATE_WAITING_FOR_APPROVAL = "waiting_for_approval"
TURN_STATE_YOUR_TURN = "your_turn"
TURN_STATE_ENDED = "ended"
TURN_STATES = (
    TURN_STATE_WORKING,
    TURN_STATE_WAITING_FOR_APPROVAL,
    TURN_STATE_YOUR_TURN,
    TURN_STATE_ENDED,
)

#: Activity row kind to the state it implies.
ACTIVITY_TURN_STATES = {
    "user_prompt": TURN_STATE_WORKING,
    "tool_end": TURN_STATE_WORKING,
    "turn_end": TURN_STATE_YOUR_TURN,
    "waiting_for_input": TURN_STATE_YOUR_TURN,
    "session_end": TURN_STATE_ENDED,
}

_TERMINAL_APPROVAL_STATUSES = frozenset(
    {"approved", "declined", "expired", "cancelled", "failed"}
)


def next_turn_state(current: Optional[str], activity_type: str) -> Optional[str]:
    """Return the state after one activity row, or ``current`` when unchanged.

    Args:
        current: The session's state before the row.
        activity_type: The new row's kind.

    Returns:
        The new state. Only a prompt reopens a finished turn; a pending
        approval survives tool ends and turn ends. ``ended`` is enforced by
        :func:`apply_activity` from ``ended_at``.
    """
    implied = ACTIVITY_TURN_STATES.get(activity_type)
    if implied is None:
        return current
    if activity_type == "tool_end":
        return TURN_STATE_WORKING if current in (None, TURN_STATE_WORKING) else current
    if implied == TURN_STATE_YOUR_TURN and current == TURN_STATE_WAITING_FOR_APPROVAL:
        return current
    return implied


def apply_activity(
    session: Optional[RuntimeSession],
    activity_type: str,
    timestamp: Optional[datetime] = None,
    *,
    interrupted: bool = False,
) -> Optional[str]:
    """Move ``session.turn_state`` and the turn bounds for one row (no flush).

    A prompt opens a turn (``turn_started_at``, clears the end); a turn end
    or a wait for input closes it once (``turn_ended_at``, and
    ``turn_interrupted`` for an interrupted Stop).
    """
    if session is None:
        return None
    if session.ended_at is not None and activity_type != "session_end":
        session.turn_state = TURN_STATE_ENDED
        return session.turn_state
    at = _naive_utc(timestamp)
    if activity_type == "user_prompt":
        session.turn_started_at = at
        session.turn_ended_at = None
        session.turn_interrupted = None
    elif activity_type in ("turn_end", "waiting_for_input"):
        if session.turn_ended_at is None:
            session.turn_ended_at = at
        if activity_type == "turn_end":
            session.turn_interrupted = bool(interrupted)
    session.turn_state = next_turn_state(session.turn_state, activity_type)
    return session.turn_state


def _naive_utc(value: Optional[datetime]) -> datetime:
    """The column is a naive UTC timestamp, like ``started_at``."""
    value = value or datetime.now(timezone.utc)
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def reset_turn(session: RuntimeSession) -> None:
    """Forget the turn of a session that is being reopened.

    Called wherever ``ended_at`` is cleared, so a resumed session does not
    read Ended or show the old turn's footer until its next prompt.
    """
    session.turn_state = None
    session.turn_started_at = None
    session.turn_ended_at = None
    session.turn_interrupted = None


def state_after_approvals(session: RuntimeSession) -> str:
    """Where a session goes once its last pending approval is resolved."""
    ended = session.turn_ended_at
    started = session.turn_started_at
    if ended is not None and (started is None or ended >= started):
        return TURN_STATE_YOUR_TURN
    return TURN_STATE_WORKING


def holds_agent_up() -> ColumnElement[bool]:
    """Match the requests that an agent is still waiting for.

    A call whose agent has gone cannot run any more, and a question whose
    wait ended stays open without anybody blocked on it. A human item always
    counts: the agent collects its answer later.
    """
    return and_(
        ApprovalRequest.status == "pending",
        or_(
            ApprovalRequest.item_kind.is_not(None),
            and_(
                ApprovalRequest.rule_context["caller_stopped_at"].astext.is_(None),
                ApprovalRequest.rule_context["wait_ended_at"].astext.is_(None),
                ApprovalRequest.rule_context["caller_left_at"].astext.is_(None),
            ),
        ),
    )


def _has_other_pending(db: Session, runtime_session_id: Any, exclude: Any) -> bool:
    query = db.query(func.count(ApprovalRequest.id)).filter(
        ApprovalRequest.runtime_session_id == runtime_session_id,
        holds_agent_up(),
    )
    if exclude is not None:
        query = query.filter(ApprovalRequest.id != exclude)
    return bool(query.scalar())


def release_approval_wait(
    db: Session, runtime_session_ids: Iterable[Any], *, exclude: Any = None
) -> None:
    """Release sessions once no approval is pending for them.

    Called for approvals resolved in bulk (expiry, cancellation), which the
    flush listener cannot see because they are ``UPDATE`` statements.
    """
    with db.no_autoflush:
        for session_id in {sid for sid in runtime_session_ids if sid is not None}:
            session = db.get(RuntimeSession, session_id)
            if session is None or session.turn_state != (
                TURN_STATE_WAITING_FOR_APPROVAL
            ):
                continue
            if not _has_other_pending(db, session_id, exclude):
                session.turn_state = state_after_approvals(session)


def _status_changed(obj: Any) -> bool:
    from sqlalchemy import inspect

    history = inspect(obj).attrs.status.history
    return bool(history.added)


@event.listens_for(Session, "before_flush")
def _approval_turn_state(session: Session, flush_context: Any, instances: Any) -> None:
    """Keep ``turn_state`` in step with approvals written through the ORM."""
    for obj in list(session.new) + list(session.dirty):
        if not isinstance(obj, ApprovalRequest) or obj.runtime_session_id is None:
            continue
        if obj not in session.new and not _status_changed(obj):
            continue
        with session.no_autoflush:
            runtime_session = session.get(RuntimeSession, obj.runtime_session_id)
            if runtime_session is None or runtime_session.ended_at is not None:
                continue
            if obj.status == "pending":
                runtime_session.turn_state = TURN_STATE_WAITING_FOR_APPROVAL
            elif obj.status in _TERMINAL_APPROVAL_STATUSES:
                if (
                    runtime_session.turn_state == TURN_STATE_WAITING_FOR_APPROVAL
                    and not _has_other_pending(session, obj.runtime_session_id, obj.id)
                ):
                    runtime_session.turn_state = state_after_approvals(runtime_session)
