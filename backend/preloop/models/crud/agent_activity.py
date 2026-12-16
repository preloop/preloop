"""Range facts and recent cases of one managed agent, for its console page.

The agent page shows six facts for a chosen range (sessions, tool calls,
held, denied, estimated cost and last seen) and the agent's recent cases.
Session identity follows the scoped reader. Cost comes from the windowed
usage aggregate. Every read is scoped by account
and by the agent's own session principal or ``managed_agent_id``, and no
transcript, tool argument or credential is read.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, load_only

from preloop.models import models
from preloop.models.crud import session_collection

#: Tool-call statuses that mean the gateway refused the call.
DENIED_STATUSES = ("denied", "refused", "blocked")

#: Approval outcomes that refused the held call.
DECLINED_APPROVALS = ("declined",)

#: Most recent cases returned in one page.
MAX_CASE_PAGE = 50


def _naive(value: datetime) -> datetime:
    """UTC wall time for a ``timestamp without time zone`` column."""
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    """Treat a naive stored time as UTC."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class AgentRangeFacts:
    """Each unavailable source contributes no number, including to mixed totals."""

    sessions: int | None
    tool_calls: int | None
    held: int | None
    denied: int | None
    last_seen: datetime | None


def range_facts(
    db: Session,
    *,
    account_id: uuid.UUID,
    agent_id: uuid.UUID,
    scope: session_collection.ReaderScope | None,
    cases_visible: bool,
    since: datetime,
    until: datetime,
) -> AgentRangeFacts:
    """Count only rows visible to the caller in the half-open range.

    Args:
        db: Database session.
        account_id: Account of the current membership.
        agent_id: Visible agent identifier.
        scope: Live session reader scope, absent without session access.
        cases_visible: Whether the caller can read this agent's approvals.
        since: Inclusive start.
        until: Exclusive end.

    Returns:
        Counts and last visible event, without guessing hidden values.
    """
    observed: list[datetime | None] = []
    calls = holds = None
    if scope is not None and scope.account == account_id:
        visible = session_collection.agent_sessions(
            scope, agent_id, datetime.now(timezone.utc)
        )
        activity = models.RuntimeSessionActivity
        in_range = and_(visible.c.activity >= since, visible.c.activity < until)
        calls = db.execute(
            select(
                func.count(func.distinct(visible.c.id))
                .filter(in_range)
                .label("sessions"),
                func.max(visible.c.activity).filter(in_range).label("seen"),
                func.count(activity.id).label("calls"),
                func.count(activity.id)
                .filter(activity.status.in_(DENIED_STATUSES))
                .label("refused"),
                func.max(activity.timestamp).label("latest"),
            )
            .select_from(visible)
            .outerjoin(
                activity,
                and_(
                    activity.runtime_session_id == visible.c.runtime_id,
                    activity.account_id == account_id,
                    activity.activity_type == "tool_call",
                    activity.timestamp >= since,
                    activity.timestamp < until,
                ),
            )
        ).one()
        observed.extend((_aware(calls.latest), _aware(calls.seen)))
    if cases_visible:
        request = models.ApprovalRequest
        holds = db.execute(
            select(
                func.count().label("held"),
                func.count()
                .filter(request.status.in_(DECLINED_APPROVALS))
                .label("declined"),
                func.max(request.requested_at).label("latest"),
            ).where(
                request.account_id == account_id,
                request.managed_agent_id == agent_id,
                request.tool_name != "owner_consent",
                request.requested_at >= _naive(since),
                request.requested_at < _naive(until),
            )
        ).one()
        observed.append(_aware(holds.latest))
    return AgentRangeFacts(
        sessions=calls.sessions if calls is not None else None,
        tool_calls=calls.calls if calls is not None else None,
        held=holds.held if holds is not None else None,
        denied=calls.refused + holds.declined
        if calls is not None and holds is not None
        else None,
        last_seen=max((value for value in observed if value is not None), default=None),
    )


def recent_cases(
    db: Session,
    *,
    account_id: Any,
    agent_id: Any,
    since: datetime,
    until: datetime,
    limit: int,
    before: Optional[tuple[datetime, uuid.UUID]] = None,
    status: Optional[str] = None,
) -> list[Any]:
    """Page the agent's approval cases, newest first.

    Private owner-consent requests are left out: they belong to the person
    who was asked and open only from their own Inbox.

    Args:
        db: Database session.
        account_id: The caller's account.
        agent_id: The managed agent.
        since: Range start.
        until: Range end.
        limit: Rows to return (one more is read by the caller for paging).
        before: Keyset cursor ``(requested_at, id)`` of the last row seen.
        status: Optional approval status to keep.

    Returns:
        Approval request rows with only the columns the list needs.
    """
    request = models.ApprovalRequest
    query = (
        db.query(request)
        .options(
            load_only(
                request.id,
                request.tool_name,
                request.server_name,
                request.summary,
                request.status,
                request.requested_at,
                request.resolved_at,
                request.responses,
                request.managed_agent_name,
                request.decided_by_ai,
                request.auto_approved_reason,
            )
        )
        .filter(
            request.account_id == account_id,
            request.managed_agent_id == agent_id,
            request.tool_name != "owner_consent",
            request.requested_at >= _naive(since),
            request.requested_at < _naive(until),
        )
    )
    if status:
        query = query.filter(request.status == status)
    if before is not None:
        at, row_id = before
        at = _naive(at)
        query = query.filter(
            or_(
                request.requested_at < at,
                and_(request.requested_at == at, request.id < row_id),
            )
        )
    return (
        query.order_by(request.requested_at.desc(), request.id.desc())
        .limit(max(1, min(limit, MAX_CASE_PAGE)) + 1)
        .all()
    )
