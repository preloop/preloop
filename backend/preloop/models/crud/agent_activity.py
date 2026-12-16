"""Range facts and recent cases of one managed agent, for its console page.

The agent page shows six facts for a chosen range (sessions, tool calls,
held, denied, estimated cost and last seen) and the agent's recent cases.
Sessions and cost come from the agent's windowed usage aggregate; this module
answers the other four and pages the cases. Every read is scoped by account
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
    """The four range facts this module computes.

    Attributes:
        tool_calls: Distinct tool calls seen in the range, whatever their
            outcome; a call that was held and later ran counts once.
        held: Approval requests raised for this agent in the range.
        denied: Calls refused by a rule plus holds an approver declined.
        last_seen: Latest observation in the range, or None.
    """

    tool_calls: int
    held: int
    denied: int
    last_seen: Optional[datetime]


def range_facts(
    db: Session,
    *,
    account_id: Any,
    agent_id: Any,
    principal_type: str,
    principal_id: str,
    since: datetime,
    until: datetime,
) -> AgentRangeFacts:
    """Count one agent's tool calls, holds and denials in a range.

    Args:
        db: Database session.
        account_id: The caller's account; every row is filtered by it.
        agent_id: The managed agent id (``ApprovalRequest.managed_agent_id``).
        principal_type: The agent's session principal type.
        principal_id: The agent's session principal id.
        since: Range start (inclusive).
        until: Range end (inclusive).

    Returns:
        The range facts.
    """
    activity, session = models.RuntimeSessionActivity, models.RuntimeSession
    calls = db.execute(
        select(
            func.count(func.distinct(activity.id)).label("calls"),
            func.count(func.distinct(activity.id))
            .filter(activity.status.in_(DENIED_STATUSES))
            .label("refused"),
            func.max(activity.timestamp).label("latest"),
        )
        .select_from(activity)
        .join(
            session,
            and_(
                session.id == activity.runtime_session_id,
                session.account_id == account_id,
            ),
        )
        .where(
            activity.account_id == account_id,
            activity.activity_type == "tool_call",
            session.runtime_principal_type == principal_type,
            session.runtime_principal_id == str(principal_id),
            activity.timestamp.between(since, until),
        )
    ).one()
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
            request.requested_at.between(_naive(since), _naive(until)),
        )
    ).one()
    seen = db.execute(
        select(
            func.max(func.coalesce(session.last_activity_at, session.started_at))
        ).where(
            session.account_id == account_id,
            session.runtime_principal_type == principal_type,
            session.runtime_principal_id == str(principal_id),
            func.coalesce(session.last_activity_at, session.started_at).between(
                _naive(since), _naive(until)
            ),
        )
    ).scalar()
    observed = [
        value
        for value in (_aware(calls.latest), _aware(holds.latest), _aware(seen))
        if value is not None
    ]
    return AgentRangeFacts(
        tool_calls=int(calls.calls or 0),
        held=int(holds.held or 0),
        denied=int(calls.refused or 0) + int(holds.declined or 0),
        last_seen=max(observed) if observed else None,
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
            request.requested_at.between(_naive(since), _naive(until)),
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
