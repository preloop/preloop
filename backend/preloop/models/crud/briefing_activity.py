"""One newest-first activity stream with caller filtering before aggregation."""

from collections import Counter
from collections.abc import Callable
from typing import Any
from uuid import UUID

from sqlalchemy import (
    String,
    and_,
    case,
    func,
    literal,
    not_,
    null,
    or_,
    select,
    tuple_,
    union_all,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from preloop.models import models
from preloop.models.crud import console_inbox
from preloop.models.crud import overview_pulse as pulse
from preloop.models.crud.api_usage import internal_purpose_condition
from preloop.models.crud.briefing_traffic import (
    ERRORS,
    model_scope,
    priced,
    UNDECIDED_CALL,
    decided_status,
    tool_buckets,
    tool_status,
)
from preloop.models.crud.console_briefing import Read, Result, StalePageError
from preloop.models.crud.spend_visibility import ordinary_usage

MAX_EVENTS = 500
ERROR_STATES = (*ERRORS, "FAILED", "TIMEOUT", "TIMED_OUT", "budget_denied", "refused")
DENIED_ACTIONS = ("approval_denied", "policy_deny")
NOT_PERMITTED = "not_permitted"
AGENT = models.ManagedAgent
#: A stored id that can be cast. An event can hold anything in its details.
_UUID = "^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"


# Only known action codes cross the boundary. An arbitrary action or
# resource identifier can contain a path, query, credential or private label.
POLICY_ACTIONS = ("policy_deny", "policy_allow", "policy_require_approval")
CONFIG_TYPES = (
    "mcp_server",
    "tool_configuration",
    "tool_rule",
    "approval_workflow",
    "tracker",
    "flow",
    "policy",
    "fleet_finding",
)
AUDIT_ACTIONS = (
    *POLICY_ACTIONS,
    "approval_created",
    "approval_approved",
    "approval_denied",
    "approval_expired",
    "approval_escalated",
    "approval_notification_sent",
    "approval_tool_executed",
    "ai_approval",
    "ai_approval_evaluated",
    "redaction_applied",
    "budget_limit_reached",
    "model_gateway_request",
    "configuration_change",
    "permission_check",
    "runtime_session_created",
    "runtime_session_updated",
    "runtime_session_ended",
    "session_content_search",
    "audit_chain_verified",
    "artifact_download",
    "optimization_result_viewed",
    "session_optimization_applied",
    "agent_session_start",
    "agent.note_sent",
    "agent.note_delivered",
    "agent.note_undeliverable",
    "agent.note_scope_denied",
    "flow_execution_stop_requested",
    "auth.sessions.revoked",
    "authentication",
    "user.login",
    "user.logout",
    "auth.login.succeeded",
    "auth.login.failed",
    "sso.login.succeeded",
    "sso.login.failed",
    "role_assigned",
    "role_removed",
    "api_key_issued",
    "access.revoked",
    "access.restored",
    "managed_agent_updated",
    "managed_agent_removed",
    "management_change",
    "management_undo",
    "runner_session_start",
)


def _refusing_sets(read: Read, rows: list[Any]) -> dict[str, str]:
    """Name the tool set behind each refused call the reader made or may audit.

    Args:
        read: The scoped reader.
        rows: Rows already selected for this reader.

    Returns:
        Set names by event id, only for calls outside a tool set.
    """
    log = models.AuditLog
    audits = "audit" in read.rights and not read.owner
    ids = [
        UUID(row.id)
        for row in rows
        if row.kind == "tool"
        and row.status not in ("ran", "succeeded", "success")
        and (audits or row.caller == str(read.user.id))
    ]
    if not ids:
        return {}
    name = log.details["tool_set"].astext
    return {
        str(uid): label
        for uid, label in read.db.execute(
            select(log.id, name).where(
                log.account_id == read.account,
                log.id.in_(ids),
                log.details["reason_code"].astext == "tool_set_denied",
                name.is_not(None),
            )
        )
    }


def _denials(read: Read, rows: list[Any]) -> dict[str, str]:
    """Say why each refused model request was refused.

    Args:
        read: The scoped reader.
        rows: Rows already selected for this reader.

    Returns:
        ``model_not_allowed`` or a limit key, by event id.
    """
    from preloop.services.run_limits import denied_by

    log = models.AuditLog
    ids = [
        UUID(row.id)
        for row in rows
        if row.kind == "audit"
        and row.subject == "model_gateway_request"
        and row.status == "budget_denied"
    ]
    if not ids:
        return {}
    return {
        str(row.id): denied_by(
            {"error_type": row.error_type, "error_detail": row.error_detail}
        )
        for row in read.db.execute(
            select(
                log.id,
                log.details["error_type"].astext.label("error_type"),
                log.details["error_detail"].astext.label("error_detail"),
            ).where(log.account_id == read.account, log.id.in_(ids))
        )
    }


def _unreachable_servers(read: Read, rows: list[Any]) -> dict[str, str]:
    """Name the server behind each call that failed because it did not answer.

    Only the server name crosses the boundary: the caller got it in the answer.
    The recorded reason may hold an address and stays in the audit event. The
    name is empty when the call used a personal sign-in or the server is gone.
    """
    log = models.AuditLog
    audits = "audit" in read.rights and not read.owner
    ids = [
        UUID(row.id)
        for row in rows
        if row.kind == "tool"
        and row.status in ERROR_STATES
        and (audits or row.caller == str(read.user.id))
    ]
    if not ids:
        return {}
    server = models.MCPServer
    return {
        str(uid): label or ""
        for uid, label in read.db.execute(
            select(log.id, server.name)
            .outerjoin(
                server,
                and_(
                    server.account_id == log.account_id,
                    server.id.cast(String)
                    == log.details["upstream_identity"]["owner_id"].astext,
                ),
            )
            .where(
                log.account_id == read.account,
                log.id.in_(ids),
                log.details["error_code"].astext == "unavailable",
            )
        )
    }


def _audit_object(read: Read) -> Any:
    """Select only resource fields whose stored meaning is known."""
    log = models.AuditLog
    if "audit" not in read.rights or read.owner:
        return literal(None, String)
    return case(
        (
            and_(
                log.action.in_(POLICY_ACTIONS),
                log.resource_type.in_(("tool", "policy")),
            ),
            log.resource_id,
        ),
        (
            and_(
                log.action == "configuration_change",
                log.resource_id.in_(CONFIG_TYPES),
            ),
            log.resource_id,
        ),
        (
            and_(
                literal("models" in read.rights),
                log.action == "model_gateway_request",
                log.resource_type == "model_gateway",
            ),
            log.resource_id,
        ),
    )


def _callers(read: Read, rows: list[Any]) -> dict[str, str]:
    """Resolve people as in Inventory, in one query bounded by the preview."""
    names = {str(read.user.id): "You"}
    ids = {
        UUID(r.caller)
        for r in rows
        if not r.actor and r.caller and r.caller not in names
    }
    if ids and not read.owner and {"audit", "people"} <= read.rights:
        user = models.User
        names.update(
            (str(uid), name)
            for uid, name in read.db.execute(
                select(
                    user.id,
                    func.coalesce(func.nullif(user.full_name, ""), user.username),
                ).where(
                    user.account_id == read.account,
                    user.is_active.is_(True),
                    user.membership_kind == "direct",
                    user.id.in_(ids),
                )
            )
        )
    return names


def _events(
    read: Read,
    agent_id: UUID | None,
    *,
    preview: bool = False,
    count_audit: bool = False,
    errors_only: bool = False,
) -> Any:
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
    since: Any = w.since
    if preview and not personal and agent_id is None:
        # Every in-scope audit row appears in the unfiltered feed. Once we
        # have a full page plus its sentinel, no source can contribute older
        # rows. Keep timestamp ties for the final kind/id sort. The bound
        # and page share one database snapshot, including concurrent deletes.
        boundary = (
            select(log.timestamp)
            .where(
                log.account_id == read.account,
                log.timestamp >= w.since,
                log.timestamp < w.until,
            )
            .order_by(log.timestamp.desc())
            .offset(MAX_EVENTS)
            .limit(1)
            .correlate(None)
            .cte()
        )
        since = func.coalesce(select(boundary.c.timestamp).scalar_subquery(), w.since)
    own = select(AGENT.id.cast(String)).where(
        read.agents(), AGENT.owner_user_id == read.user.id
    )
    scope = [
        log.account_id == read.account,
        log.timestamp >= since,
        log.timestamp < w.until,
    ]
    if errors_only:
        # Keep the action/status indexes available before resolving outcomes.
        # The final filter still checks effective status: a held call can be
        # declined later, and a denial can itself be logged as successful.
        scope.append(
            or_(
                log.status.in_(ERROR_STATES),
                log.action.in_(DENIED_ACTIONS),
                and_(log.action == "tool_call", log.status == pulse.HELD_STATUS),
            )
        )
        # A failed call of Preloop itself, such as a session summary, is not
        # something an agent did wrong. Only its usage row says whose it was.
        usage = models.ApiUsage
        usage_id = log.details["api_usage_id"].astext
        scope.append(
            not_(
                select(usage.id)
                .where(
                    usage.id
                    == case(
                        (
                            and_(
                                log.action == "model_gateway_request",
                                usage_id.regexp_match(_UUID),
                            ),
                            usage_id.cast(PG_UUID),
                        )
                    ),
                    usage.account_id == log.account_id,
                    internal_purpose_condition(),
                )
                .exists()
            )
        )
    if personal:
        scope.append(
            or_(
                log.user_id == read.user.id, and_(log.user_id.is_(None), agent.in_(own))
            )
        )
    # Search writers keep agent identity in a different field. Resolve that
    # hint only after scoping, never as evidence of ownership.
    display_agent = agent
    if not personal:
        display_agent = func.coalesce(
            agent,
            case(
                (
                    log.action.in_(("query", "read")),
                    log.details["actor_managed_agent_id"].astext,
                )
            ),
        )
    if agent_id is not None:
        permitted = select(AGENT.id).where(read.agents(), AGENT.id == agent_id)
        if "agents" not in read.rights or not read.db.scalar(
            select(permitted.exists())
        ):
            raise PermissionError
        scope.append(display_agent == str(agent_id))
    artifact = log.resource_type == "runtime_session_artifact"
    subject = case(
        (log.action == "tool_call", log.resource_id),
        (
            and_(log.action == "query", log.resource_type == "session_search"),
            "session_content_search",
        ),
        (and_(log.action == "query", artifact), "artifact_search"),
        (and_(log.action == "read", artifact), "artifact_read"),
        (log.action.in_(AUDIT_ACTIONS), log.action),
        else_="audit",
    )
    # For the unfiltered histogram, every audit row counts once. Tool
    # outcomes are grouped separately using the partial covering index.
    kind = (
        literal("audit")
        if count_audit
        else case((log.action == "tool_call", "tool"), else_="audit")
    )
    status = (
        literal(None, String)
        if count_audit
        else case(
            (log.action.in_(DENIED_ACTIONS), "denied"),
            # A page the person may not open is not a call that failed. The
            # record stays in the list and in the audit log.
            (
                and_(log.action == "permission_check", log.status == "denied"),
                NOT_PERMITTED,
            ),
            else_=decided_status(
                read, w, log.status if personal else tool_status(read, w)
            ),
        )
    )
    event = select(
        log.id.cast(String).label("id"),
        kind.label("kind"),
        log.timestamp.label("at"),
        status.label("status"),
        subject.label("subject"),
        display_agent.label("actor"),
        log.user_id.cast(String).label("caller"),
        log.details["approval_id"].astext.label("approval"),
        log.details["flow_execution_id"].astext.label("execution"),
        log.details["correlation_id"].astext.label("correlation"),
        literal(None, String).label("flow_id"),
        _audit_object(read).label("object_name"),
    ).where(*scope)
    if count_audit:
        # PostgreSQL may keep otherwise unused preview expressions when
        # UNION ALL coerces types. Only the timestamp needs an audit column.
        event = event.with_only_columns(
            *(
                col if col.key in {"at", "kind", "status"} else null().label(col.key)
                for col in event.selected_columns
            )
        )
    sources = [event]
    if read.inbox.view_approvals or read.inbox.view_owner_consent:
        visible, routed, requester = console_inbox._approval_access(
            read.db, read.user, read.inbox
        )
        stamp = func.coalesce(approval.resolved_at, approval.requested_at)
        conditions = [
            approval.account_id == read.account,
            visible,
            # Keep each time range indexable. A decision replaces the
            # request time even when it falls outside the chosen window.
            or_(
                and_(approval.resolved_at >= since, approval.resolved_at < w.until),
                and_(
                    approval.resolved_at.is_(None),
                    approval.requested_at >= since,
                    approval.requested_at < w.until,
                ),
            ),
        ]
        if errors_only:
            # Compare the native enum before the UNION casts it to text.
            conditions.append(approval.status.in_(("declined", "expired")))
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
                null(),
            )
            .join(flow, flow.id == run.flow_id)
            .where(read.flows(), run.start_time >= since, run.start_time < w.until)
        )
    # Session events are always active or ended.
    if "sessions" in read.rights and not errors_only:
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
            null(),
        ).where(
            session.id.in_(
                read.sessions(
                    session.id,
                    session.account_id == read.account,
                    at >= since,
                    at < w.until,
                    # Check all-age vetoes once per distinct ancestor, even
                    # when many sessions share the same parent or root.
                    report=True,
                )
            )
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


#: Request id, tool and state now, by explicit id or by correlation.
ApprovalLinks = dict[tuple[str, str], tuple[str, str, str]]


def _links(read: Read, rows: list[Any]) -> tuple[ApprovalLinks, set[str]]:
    """Resolve untrusted audit references to visible, account-local case ids."""
    approval, flow = models.ApprovalRequest, models.Flow
    run: Any = models.FlowExecution
    approvals: ApprovalLinks = {}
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
        cids = {r.correlation for r in rows if r.correlation and not r.approval}
        allowed = (
            approval.account_id == read.account,
            visible,
            approval.requested_at < read.window.until,
        )
        if keys:
            for uid, name, state in read.db.execute(
                select(
                    approval.id, approval.tool_name, approval.status.cast(String)
                ).where(*allowed, approval.id.cast(String).in_(keys))
            ):
                approvals["id", str(uid)] = str(uid), name, state
        if cids:
            # One correlation may span several requests. A match is useful
            # only if unambiguous. Return at most one row per preview key.
            for cid, uid, name, state in read.db.execute(
                select(
                    approval.correlation_id,
                    func.min(approval.id.cast(String)),
                    func.min(approval.tool_name),
                    func.min(approval.status.cast(String)),
                )
                .where(*allowed, approval.correlation_id.in_(cids))
                .group_by(approval.correlation_id)
                .having(func.count() == 1)
            ):
                if cid:
                    approvals["call", cid] = uid, name, state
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


def _histogram(
    read: Read, kind: str | None, agent_id: UUID | None, mode: str, account_feed: bool
) -> tuple[Result, Any]:
    """Return full counts and the matching evidence query."""
    events = _events(
        read, agent_id, count_audit=account_feed, errors_only=mode == "errors"
    )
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
    base = query.with_only_columns(
        bucket.label("at"),
        func.count().label("total"),
        func.count().filter(c.kind == "session").label("sessions"),
        func.count()
        .filter((c.kind == "approval") & c.status.in_(console_inbox.DECIDED_STATES))
        .label("decided"),
        func.count().filter(c.kind.in_(("audit", "tool"))).label("audit"),
        # A failed run is a failure even when none of its calls failed.
        func.count().filter((c.kind == "run") & failed).label("failed_runs"),
    ).group_by(bucket)
    if account_feed:
        # Every tool is already an audit event. Join after grouping to preserve
        # empty buckets, non-tool-only buckets and a single statement snapshot.
        totals = base.subquery()
        tools = tool_buckets(
            read, read.window, ERROR_STATES, include_work=True
        ).subquery()
        histogram = select(
            totals,
            func.coalesce(tools.c.calls, 0).label("calls"),
            func.coalesce(tools.c.errors, 0).label("errors"),
            func.coalesce(tools.c.work, 0).label("work"),
        ).outerjoin(tools, totals.c.at == tools.c.at)
    else:
        histogram = base.add_columns(
            func.count().filter(tool).label("calls"),
            func.count().filter(tool & failed).label("errors"),
            func.count().filter(work).label("work"),
        )
    hist = read.db.execute(histogram).mappings().all()
    counts = {
        key: sum(row[key] for row in hist)
        for key in (
            "total",
            "calls",
            "errors",
            "work",
            "sessions",
            "decided",
            "audit",
            "failed_runs",
        )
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
            for key in ("calls", "errors", "work", "total", "failed_runs")
        },
    }
    result.series = result.details["histogram"][metric]
    return result, query


def _failed_runs(read: Read) -> dict[Any, int]:
    """Count the failed runs of the caller's flows per bucket."""
    if "flows" not in read.rights:
        return {}
    run: Any = models.FlowExecution
    bucket = func.date_trunc(read.window.granularity, run.start_time)
    return {
        at: count
        for at, count in read.db.execute(
            select(bucket, func.count())
            .join(models.Flow, models.Flow.id == run.flow_id)
            .where(
                read.flows(),
                run.start_time >= read.window.since,
                run.start_time < read.window.until,
                run.status.in_(ERROR_STATES),
            )
            .group_by(bucket)
        )
    }


def _call_chart(read: Read) -> Result | None:
    """Defer secondary totals only when the chart represents tool calls."""
    rows = (
        read.db.execute(
            tool_buckets(read, read.window, ERROR_STATES, include_work=True)
        )
        .mappings()
        .all()
    )
    if not rows:
        return None
    keys = ("calls", "errors", "work")
    counts = {key: sum(row[key] for row in rows) for key in keys}
    by_time = {row["at"]: row for row in rows}
    histogram = {
        key: [by_time[t][key] if t in by_time else None for t in read.window.starts]
        for key in keys
    }
    # The first paint must not say "0 errors" while runs are failing.
    failed = _failed_runs(read)
    counts["failed_runs"] = sum(failed.values())
    histogram["failed_runs"] = [failed.get(t) for t in read.window.starts]
    return Result(
        "calls",
        counts["calls"],
        visible=True,
        series=histogram["calls"],
        details={
            "counts": counts,
            "histogram": histogram,
            "personal": False,
            "totals_deferred": True,
        },
    )


#: Refusals and failures shown before the routine work, folded.
MAX_EXCEPTIONS = 4
MAX_ROUTINE = 5
WAITING_STATES = (pulse.HELD_STATUS, "pending", "held")


def _state(row: Any, approval: tuple[str, str, str] | None) -> str | None:
    """Return the state of an event now: a request that waits is not denied."""
    if (
        approval
        and row.kind == "tool"
        and row.status in (*UNDECIDED_CALL, pulse.HELD_STATUS)
    ):
        return approval[2]
    return row.status


def _digest(
    rows: list[Any],
    item: Callable[[Any], dict[str, Any]],
    request: Callable[[Any], tuple[str, str, str] | None],
    denials: dict[str, str],
) -> dict[str, Any]:
    """Put what failed, was refused or waits first, and fold the rest by caller.

    One refused call can leave a tool record, a rule record and a request.
    They are the same event here, so a group counts the largest of them.

    Args:
        rows: The newest events already read for the list, newest first.
        item: Builds the list entry of one row.
        request: The approval request a row belongs to, if any. Several
            records of one request count once.
        denials: Why each refused model request was refused, by event id.

    Returns:
        ``exceptions`` as list entries with their number, how many ``more``
        kinds exist, the ``events`` read, and one ``routine`` line per caller.
    """
    unusual: dict[Any, tuple[Any, Counter[str], list[str]]] = {}
    requests: dict[Any, set[str]] = {}
    routine: dict[Any, tuple[Any, Counter[str]]] = {}
    for row in rows:
        who = row.actor or row.caller
        asked = request(row)
        status = _state(row, asked)
        bad = status in ERROR_STATES or row.subject == "policy_deny"
        # A message that could not be sent says nothing about the call itself.
        unsent = row.kind == "audit" and row.subject == "approval_notification_sent"
        if (bad and not unsent) or status in WAITING_STATES:
            rule = row.kind == "audit" and row.subject in POLICY_ACTIONS
            key = (
                ("request", asked[1], bad)
                if asked
                else (
                    who,
                    row.object_name if rule else row.subject,
                    bad,
                    denials.get(row.id),
                )
            )
            first, counts, ids = unusual.setdefault(key, (row, Counter(), []))
            counts[row.subject if row.kind == "audit" else row.kind] += 1
            if asked:
                requests.setdefault(key, set()).add(asked[0])
            if len(ids) < 50 and row.kind == first.kind:
                ids.append(row.id)
        else:
            _, counts = routine.setdefault(who, (row, Counter()))
            counts[
                "calls"
                if row.kind == "tool"
                else "allowed"
                if row.subject == "policy_allow"
                else "other"
            ] += 1
    shown = list(unusual.items())[:MAX_EXCEPTIONS]
    lines = sorted(
        routine.values(),
        key=lambda line: -max(line[1]["calls"], line[1]["allowed"], line[1]["other"]),
    )
    return {
        "exceptions": [
            {
                **item(row),
                "count": len(requests[key])
                if key in requests
                else max(counts.values()),
                "ids": ids,
            }
            for key, (row, counts, ids) in shown
        ],
        "more": len(unusual) - len(shown),
        "events": len(rows),
        "routine": [
            {
                key: value
                for key, value in item(row).items()
                if key in ("agent_id", "agent_name", "actor_name", "at")
            }
            | {key: counts[key] for key in ("calls", "allowed", "other")}
            for row, counts in lines[:MAX_ROUTINE]
        ],
    }


def activity(
    read: Read,
    kind: str | None,
    agent_id: UUID | None,
    mode: str,
    *,
    lean: bool = False,
    checkpoint: Callable[[], None] | None = None,
) -> Result:
    """Count raw events, then fold adjacent matching tools for the preview."""
    if checkpoint is not None:
        checkpoint()
    account_feed = (
        kind is None
        and agent_id is None
        and mode == "all"
        and "audit" in read.rights
        and read.owner is None
    )
    result = _call_chart(read) if lean and account_feed else None
    if result is None:
        if lean and account_feed and checkpoint is not None:
            checkpoint()
        result, query = _histogram(read, kind, agent_id, mode, account_feed)
    if checkpoint is not None:
        checkpoint()
    if account_feed:
        query = select(_events(read, agent_id, preview=read.anchor is None))
    c = query.selected_columns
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
    if checkpoint is not None:
        checkpoint()
    approvals, runs = _links(read, rows)
    callers = _callers(read, rows)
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
        selection = and_(
            model_scope(read, read.window),
            usage.flow_execution_id.in_([UUID(uid) for uid in runs]),
        )
        costs = {
            str(uid): total
            for uid, total in read.db.execute(
                select(usage.flow_execution_id, func.sum(usage.estimated_cost))
                .where(selection, ordinary_usage(read.account, selection))
                .group_by(usage.flow_execution_id)
                .having(func.bool_and(priced()))
            )
        }
    refused_by = _refusing_sets(read, rows[:MAX_EVENTS])
    denials = _denials(read, rows[:MAX_EVENTS])
    away = _unreachable_servers(read, rows[:MAX_EVENTS])

    def context(row: Any) -> tuple[Any, str | None, str | None]:
        approval = approvals.get(
            ("id", row.approval) if row.approval else ("call", row.correlation)
        )
        run = row.execution if row.execution in runs else None
        return approval, run, refused_by.get(row.id)

    def item(row: Any) -> dict[str, Any]:
        approval, run, refused = context(row)
        aid = approval[0] if approval else None
        target = row.object_name
        if approval and row.kind == "audit" and row.subject.startswith("approval_"):
            target = approval[1]
        return {
            "id": row.id,
            "kind": row.kind,
            "at": pulse.aware(row.at),
            "status": _state(row, approval),
            "subject": row.subject,
            "count": 1,
            "ids": [row.id],
            "case_id": aid or run or (row.id if row.kind == "session" else None),
            "approval_id": aid,
            "execution_id": run,
            "flow_id": row.flow_id,
            "agent_id": row.actor if row.actor in agents else None,
            "agent_name": agents.get(row.actor),
            "actor_name": callers.get(row.caller) if not row.actor else None,
            "object_name": target,
            **({"tool_set": refused} if refused else {}),
            **({"denied_by": denials[row.id]} if row.id in denials else {}),
            **({"unreachable": away[row.id]} if row.id in away else {}),
            **(
                {"estimated_cost": costs.get(row.id)}
                if row.kind == "run" and "cost" in read.rights
                else {}
            ),
            "audit_id": row.id
            if row.kind in ("tool", "audit") and "audit" in read.rights
            else None,
        }

    if read.anchor is None and kind is None and mode == "all":
        result.details["digest"] = _digest(
            rows[:MAX_EVENTS],
            item,
            lambda row: context(row)[0],
            denials,
        )
    previous = None
    last = None
    for row in rows[:MAX_EVENTS]:
        approval, run, refused = context(row)
        aid = approval[0] if approval else None
        state = _state(row, approval)
        fold = (
            row.subject,
            row.actor,
            row.caller,
            state,
            aid,
            run,
            refused,
            away.get(row.id),
        )
        if row.kind == "tool" and previous == fold:
            entry = result.items[-1]
            entry["count"] += 1
            if len(entry["ids"]) < 50:
                entry["ids"].append(row.id)
        else:
            if len(result.items) == read.limit:
                break
            result.items.append(item(row))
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
