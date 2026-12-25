"""One authorized projection for Home and delivery definition previews."""

from collections import Counter, defaultdict
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Numeric,
    String,
    and_,
    case,
    cast,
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
from preloop.models.crud.briefing_traffic import model_scope, priced
from preloop.models.crud.console_briefing import Read, Result, StalePageError, digest
from preloop.models.crud.delivery_definition import Definition
from preloop.models.crud.issue import CLOSED_STATES, work_issues


ESTIMATED_CLOSE = "closed · estimated date"


def _session_agent(read: Read) -> Any:
    """Match managed_agent ownership before filtering by the visible selection.

    A binding wins over an explicit principal, then the longest matching
    source or principal wins. Do this in SQL to avoid loading all sessions.
    """
    s, agent = models.RuntimeSession, models.ManagedAgent
    base = agent.session_source_id

    def run_of(kind: Any, key: Any) -> Any:
        return and_(
            agent.session_source_type == kind,
            base != "",
            or_(
                key == base,
                func.starts_with(key, base + ":"),
                func.starts_with(key, base + "-"),
            ),
        )

    bound = agent.runtime_session_id == s.id
    principal = and_(
        s.runtime_principal_type == "managed_agent",
        agent.id.cast(String) == s.runtime_principal_id,
    )
    source = run_of(s.session_source_type, s.session_source_id)
    runtime = run_of(s.runtime_principal_type, s.runtime_principal_id)
    return (
        select(agent.id)
        .where(
            agent.account_id == read.account,
            or_(bound, principal, source, runtime),
        )
        .order_by(
            case((bound, 0), (principal, 1), (source, 2), else_=3),
            func.length(base).desc(),
            agent.id,
        )
        .limit(1)
        .correlate(s)
        .scalar_subquery()
    )


def _facts(read: Read, definition: Definition, w: pulse.Window) -> Any:
    """One branch per source, one row per object even for overlapping matches."""
    selectors: dict[str, list[Any]] = defaultdict(list)
    for rule in definition.rules:
        if rule["available"]:
            selectors[rule["kind"]].append(rule)
    queries = []

    def facts(
        model: Any,
        at: Any,
        kind: Any,
        subject: Any,
        action: Any,
        *conditions: Any,
        session: Any = None,
    ) -> None:
        queries.append(
            select(
                model.id.label("id"),
                at.label("at"),
                kind.label("kind"),
                subject.label("subject"),
                action.label("action"),
                (
                    session if session is not None else literal(None, model.id.type)
                ).label("session"),
            ).where(at >= w.since, at < w.until, *conditions)
        )

    if merges := selectors["merge"]:
        pr = models.IssueCostPullRequest
        kind = case(
            (pr.pr_key.contains("/merge_requests/"), "merge_request"),
            else_="pull_request",
        )
        keys = [r["target"] for r in merges]
        facts(
            pr,
            func.timezone("UTC", pr.merged_at),
            kind,
            case((kind == "merge_request", "Merge request"), else_="Pull request"),
            literal("merged"),
            pr.account_id == read.account,
            True if None in keys else kind.in_(keys),
            pr.merged_at >= w.since_utc,
            pr.merged_at < w.until_utc,
        )
    if projects := selectors["issue"]:
        issue = models.Issue
        project = models.Project
        ids = [r["target"] for r in projects]
        allowed = work_issues(read.db, read.account).with_entities(issue.id)
        if None not in ids:
            allowed = allowed.filter(project.id.in_([UUID(v) for v in ids]))
        facts(
            issue,
            func.coalesce(
                issue.closed_at,
                issue.closed_observed_at,
                issue.last_updated_external,
                issue.updated_at,
            ),
            literal("issue"),
            literal("Issue"),
            case((issue.closed_at.is_(None), ESTIMATED_CLOSE), else_="closed"),
            func.lower(issue.status).in_(CLOSED_STATES),
            issue.id.in_(allowed),
        )
    if tools := selectors["tool"]:
        log = models.AuditLog
        # A held call is not a success. Its execution has its own receipt,
        # possibly in a later period, keyed by approval rather than tool.
        name = case(
            (log.action == pulse.TOOL_CALL_ACTION, log.resource_id),
            else_=log.details["tool_name"].astext,
        )
        facts(
            log,
            log.timestamp,
            literal("tool"),
            name,
            literal("succeeded"),
            log.account_id == read.account,
            log.action.in_((pulse.TOOL_CALL_ACTION, "approval_tool_executed")),
            name.in_([r["label"] for r in tools]),
            log.status.in_(pulse.RAN_STATUSES),
        )
    s = models.RuntimeSession
    if agents := selectors["session"]:
        ids = [UUID(r["target"]) for r in agents]
        facts(
            s,
            s.ended_at,
            literal("session"),
            literal("Agent session"),
            literal("ended"),
            s.id.in_(
                read.sessions(
                    s.id,
                    s.account_id == read.account,
                    s.ended_at >= w.since,
                    s.ended_at < w.until,
                )
            ),
            _session_agent(read).in_(ids),
            session=s.id,
        )
    if artifacts := selectors["artifact"]:
        file = models.RuntimeSessionArtifact
        facts(
            file,
            func.timezone("UTC", file.created_at),
            literal("artifact"),
            func.replace(file.kind, "_", " "),
            literal("published"),
            file.account_id == read.account,
            file.runtime_session_id.in_(
                read.sessions(
                    file.runtime_session_id,
                    file.account_id == read.account,
                    file.created_at >= w.since_utc,
                    file.created_at < w.until_utc,
                    file.kind.in_([r["target"] for r in artifacts]),
                )
            ),
            file.kind.in_([r["target"] for r in artifacts]),
            file.created_at >= w.since_utc,
            file.created_at < w.until_utc,
            session=file.runtime_session_id,
        )
    if workflows := selectors["approval"]:
        request = models.ApprovalRequest
        visible, routed, requester = console_inbox._approval_access(
            read.db, read.user, read.inbox
        )
        if read.owner:
            visible = and_(
                visible, or_(routed, requester, console_inbox._voted(read.user))
            )
        facts(
            request,
            request.resolved_at,
            literal("approval"),
            literal("Request"),
            literal("approved"),
            request.account_id == read.account,
            visible,
            request.status == "approved",
            request.auto_approved_reason.is_(None),
            ~request.decided_by_ai,
            ~console_inbox._is_question(),
            request.approval_workflow_id.in_([UUID(r["target"]) for r in workflows]),
        )
    return union_all(*queries).cte("deliveries") if queries else None


def _costs(read: Read, source: Any) -> Any:
    """Split fully priced session usage once across its qualifying outputs."""
    usage = models.ApiUsage
    shares = (
        select(source.c.session, func.count().label("n"))
        .where(source.c.session.is_not(None))
        .group_by(source.c.session)
        .subquery()
    )
    return (
        select(
            shares.c.session,
            (func.sum(usage.estimated_cost) / shares.c.n).label("cost"),
        )
        .join(usage, usage.runtime_session_id == shares.c.session)
        .where(model_scope(read, read.window), usage.flow_execution_id.is_(None))
        .group_by(shares.c.session, shares.c.n)
        .having(func.bool_and(priced()))
        .cte("prices")
    )


def _references(read: Read, rows: Sequence[Any]) -> dict[UUID, dict[str, Any]]:
    """What this reader may already see of one page of outputs elsewhere.

    A merged request is named to people who may read projects, and carries the
    key of its Spend page only when they may read costs too. An issue rule
    needs view_issues, so its key is known to everyone who gets the row. No
    title and no other source payload is returned.
    """
    found: dict[UUID, dict[str, Any]] = {}
    ids: dict[str, list[UUID]] = defaultdict(list)
    for row in rows:
        ids["merge" if row.action == "merged" else row.kind].append(row.source)
        if row.kind == "approval":
            found[row.source] = {"approval_id": str(row.source)}
    if ids["merge"] and "projects" in read.rights:
        pr = models.IssueCostPullRequest
        for uid, url in read.db.execute(
            select(pr.id, pr.pr_key).where(
                pr.account_id == read.account, pr.id.in_(ids["merge"])
            )
        ):
            if reference := pulse._url_key(url):
                found[uid] = {"subject": reference}
                if "cost" in read.rights:
                    found[uid]["pull_request"] = url
    if ids["issue"] and "issues" in read.rights:
        issue = models.Issue
        allowed = work_issues(read.db, read.account).with_entities(issue.id)
        for uid, key in read.db.execute(
            select(issue.id, issue.key).where(
                issue.id.in_(ids["issue"]), issue.id.in_(allowed)
            )
        ):
            if key:
                found[uid] = {"subject": key}
    return found


def results(read: Read, definition: Definition, kind: str | None = None) -> Result:
    """Count in SQL before paging. Bind continuations to this definition."""
    read.key = digest(read.key, definition.revision, definition.rules)
    source = _facts(read, definition, read.window)
    missing = any(not rule["available"] for rule in definition.rules)
    result = Result("outputs")
    result.details = {
        "counts": {},
        "can_view_report": "flows" in read.rights,
        "can_manage": definition.can_manage,
        "can_view_definition": "flows" in read.rights
        or "manage_delivery" in read.rights,
        "revision": definition.revision,
    }
    result.coverage = {"unavailable": missing}
    if source is None:
        if read.anchor:
            raise StalePageError
        return result

    prices = None
    if "cost" in read.rights and any(
        r.get("kind") in ("artifact", "session") for r in definition.rules
    ):
        prices = _costs(read, source)
    # A typed NULL: PostgreSQL cannot infer count($n) for an untyped one.
    cost = prices.c.cost if prices is not None else cast(null(), Numeric())
    table = (
        source.outerjoin(prices, prices.c.session == source.c.session)
        if prices is not None
        else source
    )
    bucket = func.date_trunc(read.window.granularity, source.c.at)
    counts: Counter[str] = Counter()
    buckets: Counter[int | None] = Counter()
    total = known = spend = 0
    for name, at, n, attributed, amount, estimated in read.db.execute(
        select(
            source.c.kind,
            bucket,
            func.count(),
            func.count(cost),
            func.sum(cost) if prices is not None else cast(null(), Numeric()),
            func.bool_or(source.c.action == ESTIMATED_CLOSE),
        )
        .select_from(table)
        .group_by(source.c.kind, bucket)
    ):
        counts[name] += n
        if not kind or kind == name:
            if estimated:
                result.coverage["estimated_dates"] = True
            total += n
            buckets[read.window.index(max(at, read.window.since))] += n
            known += attributed
            spend += amount or 0
    result.headline = total
    result.visible = bool(counts or kind)
    result.series = [buckets.get(i) for i in range(len(read.window.starts))]
    result.details["counts"] = dict(counts)
    if "cost" in read.rights:
        result.details.update(
            total=total,
            attributed=known,
            per_output_usd=spend / total if known and known == total else None,
        )
    if read.filters["section"] == "delivery" and not missing:
        prior = _facts(read, definition, read.previous)
        previous = {
            label: n
            for label, n in read.db.execute(
                select(prior.c.kind, func.count()).group_by(prior.c.kind)
            )
        }
        if previous:
            result.prior = previous.get(kind, 0) if kind else sum(previous.values())
            result.details["prior_counts"] = previous

    if not total and not read.anchor:
        return result

    # The opaque key pages. `_references` adds what the reader may see by name.
    key = func.encode(
        func.sha256(func.convert_to(source.c.kind + source.c.id.cast(String), "UTF8")),
        "hex",
    )
    query = select(
        key.label("key"),
        source.c.id.label("source"),
        source.c.session,
        source.c.kind,
        source.c.at,
        source.c.subject,
        source.c.action,
        cost.label("cost"),
    ).select_from(table)
    if kind:
        query = query.where(source.c.kind == kind)
    if read.anchor:
        stamp = read.db.scalar(
            query.with_only_columns(source.c.at).where(key == read.anchor)
        )
        if stamp is None:
            raise StalePageError
        read.check(read.anchor, stamp)
        query = query.where(tuple_(source.c.at, key) < (stamp, read.anchor))
    rows = read.db.execute(
        query.order_by(source.c.at.desc(), key.desc()).limit(read.limit + 1)
    ).all()
    references = _references(read, rows[: read.limit])
    for row in rows[: read.limit]:
        item = {
            "id": row.key,
            "at": pulse.aware(row.at),
            "kind": row.kind,
            "subject": row.subject,
            "action": row.action,
        }
        if row.session is not None:
            item["session_id"] = str(row.session)
        item.update(references.get(row.source, {}))
        if row.cost is not None:
            item["estimated_cost"] = row.cost
        result.items.append(item)
    if len(rows) > read.limit:
        last = rows[read.limit - 1]
        result.next_cursor = read.after(last.key, last.at)
    return result
