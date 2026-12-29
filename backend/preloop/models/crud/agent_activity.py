"""Range facts and recent cases of one managed agent, for its console page.

The agent page shows six facts for a chosen range (sessions, tool calls,
held, denied, estimated cost and last seen) and the agent's recent cases.
Session identity follows the scoped reader. Cost comes from the scoped
session reader. Every read is scoped by account
and by the agent's own session principal or ``managed_agent_id``, and no
transcript, tool argument or credential is read.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import String, and_, cast, func, literal_column, or_, select, true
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


def _call_identity(model: Any, metadata: Any) -> Any:
    """A pending call and its final outcome share one gateway correlation."""
    return func.coalesce(
        func.nullif(metadata["correlation_id"].as_string(), ""), cast(model.id, String)
    )


def _call_count(model: Any, metadata: Any) -> Any:
    """Count each call once, however many events it left."""
    return func.count(func.distinct(_call_identity(model, metadata)))


def range_facts(
    db: Session,
    *,
    account_id: uuid.UUID,
    agent_id: uuid.UUID,
    scope: session_collection.ReaderScope | None,
    cases_visible: bool,
    since: datetime,
    until: datetime,
    include_key_calls: bool = False,
) -> AgentRangeFacts:
    """Count only rows visible to the caller in the half-open range.

    Args:
        db: Database session.
        account_id: Account of the current membership.
        agent_id: Visible agent identifier.
        scope: Live session reader scope, absent without session access.
        include_key_calls: Count standalone gateway events in the new console.
        cases_visible: Whether the caller can read this agent's approvals.
        since: Inclusive start.
        until: Exclusive end.

    Returns:
        Counts and last visible event, without guessing hidden values.
    """
    observed: list[datetime | None] = []
    calls = holds = None
    standalone = refusals = 0
    if scope is not None and scope.account == account_id:
        owned = select(
            session_collection.agent_sessions(
                db, scope, agent_id, datetime.now(timezone.utc)
            )
        ).cte("visible_sessions")
        visible = owned.c
        activity = models.RuntimeSessionActivity
        in_range = and_(visible.activity >= since, visible.activity < until)
        sessions = select(
            func.count(func.distinct(visible.id)).filter(in_range).label("sessions"),
            func.max(visible.activity).filter(in_range).label("seen"),
        ).subquery()
        # Only three narrow columns of an event go on. Counting distinct calls
        # over whole events sorted every stored argument and result.
        events = (
            select(
                _call_identity(activity, activity.metadata_).label("call")
                if include_key_calls
                # Classic reports individual activity rows, including pending calls.
                else activity.id.label("call"),
                func.coalesce(activity.status.in_(DENIED_STATUSES), False).label(
                    "refused"
                ),
                activity.timestamp,
            )
            .join(owned, visible.runtime_id == activity.runtime_session_id)
            .where(
                activity.account_id == account_id,
                activity.activity_type == "tool_call",
                activity.timestamp >= since,
                activity.timestamp < until,
            )
            .subquery()
            .c
        )
        if include_key_calls:
            events = (
                select(
                    events.call,
                    func.bool_or(events.refused).label("refused"),
                    func.max(events.timestamp).label("timestamp"),
                )
                .group_by(events.call)
                .subquery()
                .c
            )
        counted = select(
            func.count(events.call).label("calls"),
            func.count(events.call).filter(events.refused).label("refused"),
            func.max(events.timestamp).label("latest"),
        ).subquery()
        calls = db.execute(select(sessions, counted).join(counted, true())).one()
        observed.extend((_aware(calls.latest), _aware(calls.seen)))
    if include_key_calls and scope is not None and scope.account == account_id:
        # Tools-only agents do not have a session. Only count real gateway
        # records carrying the exact principal and a credential of this agent.
        audit, credential = models.AuditLog, models.ManagedAgentCredential

        request = models.ApprovalRequest
        declined = (
            select(request.id)
            .where(
                request.account_id == account_id,
                request.managed_agent_id == agent_id,
                request.status.in_(DECLINED_APPROVALS),
                request.requested_at >= _naive(since),
                request.requested_at < _naive(until),
                request.tool_name != "owner_consent",
                request.correlation_id == audit.details["correlation_id"].as_string(),
            )
            .exists()
        )
        # The gateway writes a tool-set refusal before it knows the principal,
        # with the agent it authenticated.
        outside_set = and_(
            audit.details["reason_code"].as_string() == "tool_set_denied",
            audit.details["managed_agent_id"].as_string() == str(agent_id),
        )
        standalone, refusals, latest = db.execute(
            select(
                _call_count(audit, audit.details),
                _call_count(audit, audit.details).filter(
                    audit.status.in_((*DENIED_STATUSES, "declined")), ~declined
                ),
                func.max(audit.timestamp),
            ).where(
                audit.account_id == account_id,
                audit.action == "tool_call",
                audit.resource_type == "tool",
                audit.timestamp >= _naive(since),
                audit.timestamp < _naive(until),
                audit.details["runtime_session_id"].as_string().is_(None),
                audit.details["preview"].as_string().is_(None),
                or_(
                    outside_set,
                    and_(
                        audit.details["runtime_principal_type"].as_string()
                        == "managed_agent",
                        audit.details.op("->>")(
                            literal_column("'runtime_principal_id'")
                        )
                        == str(agent_id),
                        audit.details["api_key_id"]
                        .as_string()
                        .in_(
                            select(cast(credential.api_key_id, String)).where(
                                credential.account_id == account_id,
                                credential.managed_agent_id == agent_id,
                            )
                        ),
                    ),
                ),
            )
        ).one()
        observed.append(_aware(latest))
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
        tool_calls=calls.calls + standalone if calls is not None else None,
        held=holds.held if holds is not None else None,
        denied=calls.refused + holds.declined + refusals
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
    credential_id: uuid.UUID | None = None,
    count_only: bool = False,
) -> list[Any] | int:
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
        credential_id: Restrict the page to this agent credential.
        count_only: Return the total without loading a page.

    Returns:
        Approval request rows with only the columns the list needs.
    """
    request = models.ApprovalRequest
    query = (
        db.query(request)
        .options(
            load_only(
                request.id,
                request.api_key_id,
                request.tool_name,
                request.server_name,
                request.summary,
                request.status,
                request.rule_context,
                request.requested_at,
                request.resolved_at,
                request.responses,
                request.managed_agent_name,
                request.decided_by_ai,
                request.auto_approved_reason,
                request.approver_comment,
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
    if credential_id is not None:
        credential = models.ManagedAgentCredential
        query = query.filter(
            request.api_key_id.in_(
                select(credential.api_key_id).where(
                    credential.id == credential_id,
                    credential.managed_agent_id == agent_id,
                    credential.account_id == account_id,
                )
            )
        )
    if status:
        query = query.filter(request.status == status)
    if count_only:
        return int(query.with_entities(func.count(request.id)).scalar())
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


def session_tools(
    db: Session, account_id: uuid.UUID, session_ids: list[uuid.UUID]
) -> dict[uuid.UUID, dict[str, Any]]:
    """Aggregate only the visible page, without reading arguments or transcripts."""
    if not session_ids:
        return {}
    event = models.RuntimeSessionActivity
    rows = db.execute(
        select(
            event.runtime_session_id,
            _call_count(event, event.metadata_),
            func.array_agg(func.distinct(event.tool_name)).filter(
                event.tool_name.is_not(None)
            ),
        )
        .where(
            event.account_id == account_id,
            event.runtime_session_id.in_(session_ids),
            event.activity_type == "tool_call",
        )
        .group_by(event.runtime_session_id)
    )
    return {
        sid: dict(
            tool_calls=count,
            tool_names=sorted(names or [])[:20],
            distinct_tools=len(names or []),
        )
        for sid, count, names in rows
    }


def newest_target(
    db: Session, scope: session_collection.ReaderScope, agent_id: uuid.UUID
) -> str | None:
    """Check admission on the newest visible session, independently of filters."""
    if not scope.control:
        return None
    visible = session_collection.agent_sessions(
        db, scope, agent_id, datetime.now(timezone.utc)
    )
    item = visible.c
    latest = db.execute(
        select(item.id, item.admitted)
        .order_by(item.activity.desc(), item.id.desc())
        .limit(1)
    ).first()
    return latest.id if latest and latest.admitted else None
