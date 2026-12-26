"""Pending approvals that the end of a session left without a caller."""

from collections.abc import Callable, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, aliased

from preloop.utils.approval_origin import EXTERNAL_GRANT_MARKER, TOOL_ORIGIN_MARKER

from .. import models

#: Set on a call of a flow run. The run parks, and a decision resumes it.
NATIVE_PARK_MARKER = "_preloop_native_park"

#: Says whether a decision on a call can still continue the work of its
#: ended session (it can be resumed, or a new one can start in its place).
UsableAfterEnd = Callable[
    [Session, models.ApprovalRequest, models.RuntimeSession], bool
]

#: Rows read at a time, and at most, while looking for calls nobody can use.
_PAGE = 200
_MOST_READ = 5000


def _over(session: Any) -> Any:
    """Whether the process of a session is known to be gone.

    ``ended_at`` alone also says that a session was quiet for long, which is
    what a hook that waits for a decision looks like.
    """
    runner = models.RunnerRemoteSession
    return and_(
        session.ended_at.is_not(None),
        or_(
            session.turn_state == "ended",
            select(runner.id)
            .where(
                runner.runtime_session_id == session.id,
                runner.ended_at.is_not(None),
            )
            .exists(),
        ),
    )


def left_by_ended_session(
    db: Session,
    *,
    account_id: Any = None,
    runtime_session_id: Any = None,
    limit: int = 500,
    usable_after_end: UsableAfterEnd | None = None,
) -> Sequence[UUID]:
    """Find pending calls whose permission hook ended with its session.

    Only the waiting hook can use a decision on such a call. Runs of a flow,
    filed items, calls that an agent asks for again and grants of an outside
    system can use one later, so they stay open. So does a call whose session
    a decision can resume or replace: ``usable_after_end`` says which.

    Args:
        db: Database session.
        account_id: Only this account.
        runtime_session_id: Only this session and the subagents that ran
            inside its process.
        limit: The most requests to return, oldest first.
        usable_after_end: Keeps a call open while a decision on it can still
            continue the work. Asked once per request, in Python, because it
            follows the rules of Agent Control.

    Returns:
        The ids of the requests.
    """
    request = models.ApprovalRequest
    session = models.RuntimeSession
    host = aliased(models.RuntimeSession)
    query = (
        select(request, session)
        .join(
            session,
            and_(
                session.id == request.runtime_session_id,
                session.account_id == request.account_id,
            ),
        )
        # A subagent inside the process of its parent has the id
        # "<parent>:<agent>". A worker with a process of its own does not.
        .outerjoin(
            host,
            and_(
                host.id == session.parent_session_id,
                host.account_id == session.account_id,
                host.session_source_type == session.session_source_type,
                func.starts_with(
                    session.session_source_id, host.session_source_id + ":"
                ),
            ),
        )
        .where(
            request.status == "pending",
            request.execution_id.is_(None),
            request.item_kind.is_(None),
            request.tool_args.has_key(TOOL_ORIGIN_MARKER),
            ~request.tool_args.has_key(NATIVE_PARK_MARKER),
            ~request.tool_args.has_key(EXTERNAL_GRANT_MARKER),
            or_(_over(session), _over(host)),
        )
        .order_by(request.requested_at, request.id)
    )
    if account_id is not None:
        query = query.where(request.account_id == account_id)
    if runtime_session_id is not None:
        query = query.where(
            or_(session.id == runtime_session_id, host.id == runtime_session_id)
        )
    if usable_after_end is None:
        return db.scalars(query.with_only_columns(request.id).limit(limit)).all()
    # The calls that stay open must not hide the ones behind them: read on,
    # within a bound, until enough are found that nobody can use.
    left: list[UUID] = []
    for offset in range(0, _MOST_READ, _PAGE):
        rows = db.execute(query.limit(_PAGE).offset(offset)).all()
        for row, asked_in in rows:
            if not usable_after_end(db, row, asked_in):
                left.append(row.id)
                if len(left) >= limit:
                    return left
        if len(rows) < _PAGE:
            break
    return left
