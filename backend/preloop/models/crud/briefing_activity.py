"""One newest-first activity stream with caller filtering before aggregation."""

from typing import Any
from uuid import UUID

from sqlalchemy import (
    String,
    and_,
    case,
    func,
    literal,
    null,
    or_,
    select,
    tuple_,
    union_all,
)

from preloop.models import models
from preloop.models.crud import console_inbox
from preloop.models.crud import overview_pulse as pulse
from preloop.models.crud.briefing_traffic import (
    ERRORS,
    model_scope,
    priced,
    tool_status,
)
from preloop.models.crud.console_briefing import Read, Result, StalePageError
from preloop.models.crud.session_supervision import _owned_sessions

MAX_EVENTS = 500
ERROR_STATES = (*ERRORS, "FAILED", "TIMEOUT", "TIMED_OUT", "denied", "refused")
AGENT = models.ManagedAgent


def _events(read: Read, agent_id: UUID | None) -> Any:
    log, approval = models.AuditLog, models.ApprovalRequest
    session, flow = models.RuntimeSession, models.Flow
    run: Any = models.FlowExecution
    w = read.window
    agent = func.coalesce(
        log.details["managed_agent_id"].astext,
        log.acting_agent_id,
        case(
            (
                log.details["runtime_principal_type"].astext == "managed_agent",
                log.details["runtime_principal_id"].astext,
            )
        ),
    )
    personal = "audit" not in read.rights or read.owner is not None
    own = select(AGENT.id.cast(String)).where(
        read.agents(), AGENT.owner_user_id == read.user.id
    )
    scope = [
        log.account_id == read.account,
        log.timestamp >= w.since,
        log.timestamp < w.until,
    ]
    if personal:
        scope.append(
            or_(
                log.user_id == read.user.id, and_(log.user_id.is_(None), agent.in_(own))
            )
        )
    if agent_id is not None:
        permitted = select(AGENT.id).where(read.agents(), AGENT.id == agent_id)
        if "agents" not in read.rights or not read.db.scalar(
            select(permitted.exists())
        ):
            raise PermissionError
        scope.append(agent == str(agent_id))
    kind = case((log.action == "tool_call", "tool"), else_="audit")
    tool = case(
        (log.action == "tool_call", log.resource_id),
        (
            log.action.in_(
                (
                    "approval_denied",
                    "approval_approved",
                    "approval_expired",
                    "policy_deny",
                    "redaction_applied",
                    "approval_tool_executed",
                    "budget_limit_reached",
                    "model_gateway_request",
                    "user.login",
                    "user.logout",
                )
            ),
            log.action,
        ),
        else_="audit",
    )
    status = case(
        (log.action.in_(("approval_denied", "policy_deny")), "denied"),
        else_=log.status if personal else tool_status(w),
    )
    event = select(
        log.id.cast(String).label("id"),
        kind.label("kind"),
        log.timestamp.label("at"),
        status.label("status"),
        tool.label("subject"),
        agent.label("actor"),
        log.user_id.cast(String).label("caller"),
        log.details["approval_id"].astext.label("approval"),
        log.details["flow_execution_id"].astext.label("execution"),
        log.details["correlation_id"].astext.label("correlation"),
        literal(None, String).label("flow_id"),
    ).where(*scope)
    sources = [event]
    if read.inbox.view_approvals or read.inbox.view_owner_consent:
        visible, routed, requester = console_inbox._approval_access(
            read.db, read.user, read.inbox
        )
        stamp = func.coalesce(approval.resolved_at, approval.requested_at)
        conditions = [
            approval.account_id == read.account,
            visible,
            stamp >= w.since,
            stamp < w.until,
        ]
        if personal:
            conditions.append(or_(routed, requester, console_inbox._voted(read.user)))
        if agent_id:
            conditions.append(approval.managed_agent_id == agent_id)
        sources.append(
            select(
                approval.id.cast(String),
                literal("approval"),
                stamp,
                approval.status.cast(String),
                approval.tool_name,
                approval.managed_agent_id.cast(String),
                null(),
                approval.id.cast(String),
                null(),
                approval.correlation_id,
                null(),
            ).where(*conditions)
        )
    if "flows" in read.rights and not agent_id:
        sources.append(
            select(
                run.id.cast(String),
                literal("run"),
                run.start_time,
                run.status,
                flow.name,
                null(),
                null(),
                null(),
                run.id.cast(String),
                null(),
                flow.id.cast(String),
            )
            .join(flow, flow.id == run.flow_id)
            .where(read.flows(), run.start_time >= w.since, run.start_time < w.until)
        )
    if "sessions" in read.rights:
        at = func.coalesce(session.last_activity_at, session.started_at)
        sessions = select(
            session.id.cast(String),
            literal("session"),
            at,
            case((session.ended_at.is_(None), "active"), else_="ended"),
            null(),
            null(),
            null(),
            null(),
            null(),
            null(),
            null(),
        ).where(session.account_id == read.account, at >= w.since, at < w.until)
        if read.owner:
            sessions = sessions.where(
                session.id.in_(_owned_sessions(str(read.account), read.owner))
            )
        if agent_id:
            sessions = sessions.where(
                or_(
                    and_(
                        session.runtime_principal_type == "managed_agent",
                        session.runtime_principal_id == str(agent_id),
                    ),
                    session.id.in_(
                        select(AGENT.runtime_session_id).where(
                            AGENT.id == agent_id, read.agents()
                        )
                    ),
                )
            )
        sources.append(sessions)
    return union_all(*sources).subquery()


def _links(read: Read, rows: list[Any]) -> tuple[dict[str, str], set[str]]:
    """Resolve untrusted audit references to visible, account-local case ids."""
    approval, flow = models.ApprovalRequest, models.Flow
    run: Any = models.FlowExecution
    approvals: dict[str, str] = {}
    executions: set[str] = set()
    if read.inbox.view_approvals or read.inbox.view_owner_consent:
        visible, routed, requester = console_inbox._approval_access(
            read.db, read.user, read.inbox
        )
        if "audit" not in read.rights or read.owner:
            visible = and_(
                visible, or_(routed, requester, console_inbox._voted(read.user))
            )
        keys = {r.approval for r in rows if r.approval}
        cids = {r.correlation for r in rows if r.correlation}
        if keys or cids:
            for uid, cid in read.db.execute(
                select(approval.id, approval.correlation_id).where(
                    approval.account_id == read.account,
                    visible,
                    approval.requested_at < read.window.until,
                    or_(
                        approval.id.cast(String).in_(keys),
                        approval.correlation_id.in_(cids),
                    ),
                )
            ):
                approvals[str(uid)] = str(uid)
                if cid:
                    approvals["call:" + cid] = str(uid)
    runs = {r.execution for r in rows if r.execution}
    if "flows" in read.rights and runs:
        executions = {
            str(uid)
            for uid in read.db.scalars(
                select(run.id)
                .join(flow, flow.id == run.flow_id)
                .where(read.flows(), run.id.cast(String).in_(runs))
            )
        }
    return approvals, executions


def activity(read: Read, kind: str | None, agent_id: UUID | None, mode: str) -> Result:
    """Count raw events, then fold adjacent matching tools for the preview."""
    events = _events(read, agent_id)
    c = events.c
    failed = c.status.in_(ERROR_STATES)
    tool = c.kind == "tool"
    work = and_(
        tool,
        c.status.in_(("executed", "success", "succeeded")),
        c.subject.in_(pulse.WORK_TOOLS),
    )
    query = select(events)
    if kind:
        query = query.where(c.kind == kind)
    if mode != "all":
        query = query.where(failed if mode == "errors" else work)
    bucket = func.date_trunc(read.window.granularity, c.at)
    hist = (
        read.db.execute(
            query.with_only_columns(
                bucket.label("at"),
                func.count().label("total"),
                func.count().filter(tool).label("calls"),
                func.count().filter(tool & failed).label("errors"),
                func.count().filter(work).label("work"),
                func.count().filter(c.kind == "session").label("sessions"),
                func.count()
                .filter(
                    (c.kind == "approval") & c.status.in_(console_inbox.DECIDED_STATES)
                )
                .label("decided"),
                func.count().filter(c.kind.in_(("audit", "tool"))).label("audit"),
            ).group_by(bucket)
        )
        .mappings()
        .all()
    )
    counts = {
        key: sum(row[key] for row in hist)
        for key in ("total", "calls", "errors", "work", "sessions", "decided", "audit")
    }
    by_time = {row["at"]: row for row in hist}
    metric = "calls" if counts["calls"] else "total"
    result = Result(
        "calls" if counts["calls"] else "cases",
        counts[metric],
        visible=bool(counts["total"] or kind or agent_id or mode != "all"),
    )
    result.details = {
        "counts": counts,
        "personal": "audit" not in read.rights or read.owner is not None,
        "histogram": {
            key: [by_time[t][key] if t in by_time else None for t in read.window.starts]
            for key in ("calls", "errors", "work", "total")
        },
    }
    result.series = result.details["histogram"][metric]
    if read.anchor is not None:
        source, _, identifier = read.anchor.partition(":")
        found = read.db.execute(
            query.where(c.id == identifier, c.kind == source)
        ).first()
        if found is None:
            raise StalePageError
        read.check(read.anchor, (found.at, found.status))
        query = query.where(tuple_(c.at, c.kind, c.id) < (found.at, source, identifier))
    rows = list(
        read.db.execute(
            query.order_by(c.at.desc(), c.kind.desc(), c.id.desc()).limit(
                MAX_EVENTS + 1
            )
        )
    )
    approvals, runs = _links(read, rows)
    agents = {}
    actors = {row.actor for row in rows if row.actor}
    if actors and "agents" in read.rights:
        agents = {
            str(uid): name
            for uid, name in read.db.execute(
                select(AGENT.id, AGENT.display_name).where(
                    read.agents(), AGENT.id.cast(String).in_(actors)
                )
            )
        }
    costs = {}
    if runs and "cost" in read.rights:
        usage = models.ApiUsage
        costs = {
            str(uid): total
            for uid, total in read.db.execute(
                select(usage.flow_execution_id, func.sum(usage.estimated_cost))
                .where(
                    model_scope(read, read.window),
                    usage.flow_execution_id.in_([UUID(uid) for uid in runs]),
                )
                .group_by(usage.flow_execution_id)
                .having(func.bool_and(priced()))
            )
        }
    previous = None
    last = None
    for row in rows[:MAX_EVENTS]:
        aid = approvals.get(row.approval) or approvals.get(
            "call:" + (row.correlation or "")
        )
        run = row.execution if row.execution in runs else None
        fold = (row.subject, row.actor, row.caller, row.status, aid, run)
        if row.kind == "tool" and previous == fold:
            item = result.items[-1]
            item["count"] += 1
            if len(item["ids"]) < 50:
                item["ids"].append(row.id)
        else:
            if len(result.items) == read.limit:
                break
            result.items.append(
                {
                    "id": row.id,
                    "kind": row.kind,
                    "at": pulse.aware(row.at),
                    "status": row.status,
                    "subject": row.subject,
                    "count": 1,
                    "ids": [row.id],
                    "case_id": aid
                    or run
                    or (row.id if row.kind == "session" else None),
                    "approval_id": aid,
                    "execution_id": run,
                    "flow_id": row.flow_id,
                    "agent_id": row.actor if row.actor in agents else None,
                    "agent_name": agents.get(row.actor),
                    **(
                        {"estimated_cost": costs.get(row.id)}
                        if row.kind == "run" and "cost" in read.rights
                        else {}
                    ),
                    "audit_id": row.id
                    if row.kind in ("tool", "audit") and "audit" in read.rights
                    else None,
                }
            )
        previous = fold if row.kind == "tool" else None
        last = row
    result.coverage = {
        "floor": False,
        "fold_capped": len(rows) > MAX_EVENTS and last is rows[MAX_EVENTS - 1],
    }
    if last is not None and last is not rows[-1]:
        result.next_cursor = read.after(
            last.kind + ":" + last.id, (last.at, last.status)
        )
    return result
