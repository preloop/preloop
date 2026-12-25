"""Tenant-scoped inventory windows, independent of delivery and runtime use."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    Integer,
    String,
    and_,
    case,
    cast,
    false,
    func,
    literal,
    null,
    or_,
    select,
    true,
    union,
)
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import agent_directory, discovery_rule
from preloop.models.crud.discovered_agent_candidate import CANDIDATE_RETENTION_DAYS
from preloop.models.crud.extension_receipt import LOCKED, snapshot_match, runner_match
from preloop.schemas.discovery_progress import ProgressQuery

WINDOW_DAYS = 7
REPORTING = ("current", "partial", "failed", "unsupported")
CHANNELS = ("organization", "mdm", "managed_settings", "cli", "unknown")


def fleet_projection(db: Session, user: models.User, service: Any) -> dict[str, Any]:
    """Isolate a failed optional fleet read from the inventory transaction."""
    projection = getattr(service, "discovery_coverage", None)
    with db.begin_nested():
        result = (
            projection(db, user=user)
            if projection
            else service.read(db, account_id=user.account_id)
        )
    return dict(result)


def observations(account: UUID) -> Any:
    """Resolve each immutable observation against its own reporting principal.

    A user or CLI key authenticates a report, never machine ownership.
    A runner or organization token additionally has to match its device.
    """
    o, u, k = models.DiscoveryObservation, models.User, models.ApiKey
    r, org = models.FlowRunner, models.ClaudeOrgDevice
    fp = o.workstation_fingerprint
    organization = or_(org.id.is_not(None), r.claude_org_device_id.is_not(None))
    source = case(
        (organization, "organization"),
        (r.id.is_not(None), "runner"),
        (k.id.is_not(None), "key"),
        (u.id.is_not(None), "member"),
    )
    return (
        select(
            fp.label("fp"),
            o.id,
            o.ended_at,
            o.received_at,
            source.label("reporter"),
            o.evidence["completeness"].as_string().label("completeness"),
            o.evidence["os_family"].as_string().label("platform"),
            o.evidence["errors"].contains(["unsupported"]).label("unsupported"),
            o.evidence["scan_scope"].contains(["installed_apps"]).label("installed"),
        )
        .select_from(o)
        .outerjoin(u, and_(u.account_id == account, u.id == o.source_ref))
        .outerjoin(k, and_(k.account_id == account, k.id == o.source_ref))
        .outerjoin(
            r,
            and_(
                r.account_id == account,
                r.id == o.source_ref,
                r.workstation_fingerprint == fp,
            ),
        )
        .outerjoin(
            org,
            and_(
                org.account_id == account,
                org.id == o.source_ref,
                func.coalesce(org.workstation_fingerprint, org.plugin_device_ref) == fp,
                org.identity_state != "rejected",
            ),
        )
        .where(
            o.account_id == account,
            o.received_at
            >= datetime.now(UTC) - timedelta(days=CANDIDATE_RETENTION_DAYS),
        )
        .cte()
    )


def _reports(account: UUID, since: datetime) -> Any:
    """Reduce duplicate sources to one row ordered by collection, then receipt."""
    o = observations(account).c
    valid = o.reporter.is_not(None)
    complete = and_(valid, o.completeness == "complete")
    fresh = and_(valid, o.received_at >= since, o.ended_at >= since)
    return (
        select(
            o.fp,
            o.reporter,
            o.ended_at.label("observed_at"),
            o.received_at,
            o.completeness,
            o.platform,
            o.unsupported,
            func.min(o.received_at)
            .filter(fresh)
            .over(partition_by=o.fp)
            .label("first_report_at"),
            case(
                (
                    func.bool_or(fresh).over(partition_by=o.fp),
                    func.first_value(o.reporter).over(
                        partition_by=o.fp,
                        order_by=[fresh.desc().nulls_last(), o.received_at, o.id],
                    ),
                )
            ).label("first_reporter"),
            func.max(o.ended_at)
            .filter(complete)
            .over(partition_by=o.fp)
            .label("complete_at"),
        )
        .distinct(o.fp)
        .order_by(o.fp, o.ended_at.desc(), o.received_at.desc(), o.id.desc())
        .cte()
    )


FINGERPRINT = "^[a-f0-9]{64}$"


def _visible_candidates(db: Session, user: models.User) -> Any:
    """Join the governed agent, and keep what this person may see of it."""
    c, a = models.DiscoveredAgentCandidate, models.ManagedAgent
    account = user.account_id
    return (
        select()
        .select_from(c)
        .outerjoin(
            a,
            and_(
                a.id == c.managed_agent_id,
                a.account_id == account,
                agent_directory._agent_scope(db, user),
            ),
        )
        .where(
            c.account_id == account,
            c.status != "ignored",
            or_(c.managed_agent_id.is_(None), a.id.is_not(None)),
        )
    )


def known_machines(
    db: Session,
    user: models.User,
    *,
    roster: bool,
    observed: Any = None,
    candidates: Any = None,
) -> Any:
    """List every machine any source knows, whether or not it ever reported.

    Devices and Home both count this set, so their totals agree. A caller that
    already reduced its reports or candidates passes them instead of a second
    read.

    Args:
        db: Database session.
        user: The person whose visibility applies.
        roster: Whether machines only expected by the roster may be named.
        observed: Fingerprints of the retained reports, if already read.
        candidates: Fingerprints of the visible candidates, if already read.

    Returns:
        A CTE with one ``fp`` column.
    """
    account = user.account_id
    o, runner, org = (
        models.DiscoveryObservation,
        models.FlowRunner,
        models.ClaudeOrgDevice,
    )
    if observed is None:
        observed = select(o.workstation_fingerprint).where(
            o.account_id == account,
            o.received_at
            >= datetime.now(UTC) - timedelta(days=CANDIDATE_RETENTION_DAYS),
        )
    if candidates is None:
        candidates = _visible_candidates(db, user).add_columns(
            models.DiscoveredAgentCandidate.workstation_fingerprint
        )
    sources = [
        select(runner.workstation_fingerprint.label("fp")).where(
            runner.account_id == account, runner.workstation_fingerprint.is_not(None)
        ),
        observed,
        candidates,
        select(func.coalesce(org.workstation_fingerprint, org.plugin_device_ref)).where(
            org.account_id == account, org.identity_state != "rejected"
        ),
    ]
    for model in (models.DiscoveryDevice, models.ExtensionPolicyDelivery):
        sources.append(
            select(model.workstation_fingerprint).where(model.account_id == account)
        )
    installed = models.DiscoveredExtension
    sources.append(
        select(installed.workstation_fingerprint).where(
            installed.account_id == account, installed.present
        )
    )
    if roster:
        expected = models.ExpectedDevice
        sources.append(
            select(expected.device_ref_hash).where(expected.account_id == account)
        )
    found = union(*sources).subquery()
    return select(found.c.fp).where(found.c.fp.op("~")(FINGERPRINT)).cte()


def reporting_machines(db: Session, account: UUID) -> int:
    """Count machines that reported in the window the Devices page names."""
    since = datetime.now(UTC) - timedelta(days=WINDOW_DAYS)
    o = _reports(account, since).c
    return int(
        db.scalar(
            select(func.count()).where(
                o.reporter.is_not(None),
                o.observed_at >= since,
                o.received_at >= since,
                o.fp.op("~")(FINGERPRINT),
            )
        )
        or 0
    )


def _devices(
    db: Session,
    user: models.User,
    *,
    roster: bool,
    since: datetime,
    channels: dict[str, str],
) -> Any:
    """Compare explicit expectations with inventory. Never infer a roster from seats."""
    account = user.account_id
    e, d = models.ExpectedDevice, models.DiscoveryDevice
    o = _reports(account, since).c
    c = models.DiscoveredAgentCandidate
    org = models.ClaudeOrgDevice
    org_fp = func.coalesce(org.workstation_fingerprint, org.plugin_device_ref)
    bootstrap = (
        select(
            org_fp.label("fp"),
            org.bootstrap_state,
            org.identity_state,
            org.stateless,
            org.bootstrap_changed_at,
            org.first_seen_at.label("claimed_at"),
            org.last_report_at.label("plugin_report_at"),
        )
        .where(org.account_id == account, org.identity_state != "rejected")
        .distinct(org_fp)
        .order_by(org_fp, org.updated_at.desc(), org.id)
        .cte()
        .c
    )
    a = models.ManagedAgent
    owners_visible = discovery_rule.eligible(db, user, "view_users")
    candidates = (
        _visible_candidates(db, user)
        .add_columns(
            c.workstation_fingerprint.label("fp"),
            func.count()
            .filter(c.managed_agent_id.is_(None), c.status == "new")
            .label("discovered"),
            (
                func.count(a.id.distinct())
                + func.count().filter(
                    c.managed_agent_id.is_(None), c.status == "onboarded"
                )
            ).label("governed"),
            func.count(a.owner_user_id.distinct())
            .filter(true() if owners_visible else a.owner_user_id == user.id)
            .label("owners"),
        )
        .group_by(c.workstation_fingerprint)
        .cte()
        .c
    )
    runner = models.FlowRunner
    runners = (
        select(
            runner.workstation_fingerprint.label("fp"), func.count().label("runners")
        )
        .where(
            runner.account_id == account, runner.workstation_fingerprint.is_not(None)
        )
        .group_by(runner.workstation_fingerprint)
        .cte()
        .c
    )
    fp = known_machines(
        db,
        user,
        roster=roster,
        observed=select(o.fp),
        candidates=select(candidates.fp),
    ).c.fp
    known = select(e.id).where(e.account_id == account).correlate(None).exists()
    expected = case((known, e.id.is_not(None))) if roster else false()
    reporting = and_(
        o.reporter.is_not(None), o.observed_at >= since, o.received_at >= since
    )
    state = case(
        (bootstrap.bootstrap_state == "opted_out", "opted_out"),
        (
            and_(o.fp.is_(None), d.reported_at.is_(None), candidates.fp.is_(None)),
            "missing",
        ),
        (o.reporter.is_(None), "unverified"),
        (~reporting, "stale"),
        (o.unsupported, "unsupported"),
        (o.completeness == "complete", "current"),
        (o.completeness == "failed", "failed"),
        else_="partial",
    )
    channel = case(
        (or_(bootstrap.fp.is_not(None), o.reporter == "organization"), "organization"),
        (o.reporter.is_not(None), "cli"),
        else_="unknown",
    )
    if channels:
        channel = case(
            *[
                (fp.in_([key for key, v in channels.items() if v == name]), name)
                for name in set(channels.values())
            ],
            else_=channel,
        )
    name = func.coalesce(d.label, d.hostname)
    query = (
        select(
            fp.label("id"),
            expected.label("expected"),
            state.label("state"),
            channel.label("channel"),
            case((name.op("!~")(r"[@/\\[:cntrl:]]"), name)).label("label"),
            func.coalesce(candidates.owners, 0).label("owners"),
            func.coalesce(runners.runners, 0).label("runners"),
            func.coalesce(o.platform, e.platform if roster else null()).label(
                "platform"
            ),
            o.reporter,
            o.observed_at,
            o.received_at,
            o.completeness,
            o.complete_at,
            o.first_report_at,
            o.first_reporter,
            bootstrap.bootstrap_state,
            bootstrap.identity_state,
            bootstrap.stateless,
            bootstrap.bootstrap_changed_at,
            bootstrap.claimed_at,
            bootstrap.plugin_report_at,
            func.coalesce(candidates.discovered, 0).label("discovered"),
            func.coalesce(candidates.governed, 0).label("governed"),
        )
        .select_from(fp.table)
        .outerjoin(o.fp.table, o.fp == fp)
        .outerjoin(runners.fp.table, runners.fp == fp)
        .outerjoin(candidates.fp.table, candidates.fp == fp)
        .outerjoin(bootstrap.fp.table, bootstrap.fp == fp)
        .outerjoin(d, and_(d.account_id == account, d.workstation_fingerprint == fp))
    )
    if roster:
        query = query.outerjoin(
            e, and_(e.account_id == account, e.device_ref_hash == fp)
        )
    return query.cte()


def _with_settings(
    account: UUID, devices: Any, hashes: dict[str, str], blocked: set[str]
) -> Any:
    """Match the exact snapshot and immutable reporter before counting a write."""
    d, r = models.ExtensionPolicyDelivery, models.ExtensionReceipt
    fp = devices.c.id
    wanted = case(hashes, value=d.platform) if hashes else null()
    bound = runner_match()
    locked = d.reason.op("~*")(LOCKED)
    settings = case(
        (d.state.is_(None), "missing"),
        (and_(d.state == "not_delivered", locked), "locked"),
        (d.state == "not_delivered", "failed"),
        (d.state == "removed", "removed"),
        (r.source == "manual", "manual"),
        (or_(~bound, r.id.is_(None), wanted.is_(None), fp.in_(blocked)), "unverified"),
        (
            and_(devices.c.platform.is_not(None), devices.c.platform != d.platform),
            "stale",
        ),
        (d.policy_revision_hash == wanted, "current"),
        else_="stale",
    )
    return (
        select(
            devices,
            settings.label("settings"),
            d.platform.label("delivery_platform"),
            d.reported_at.label("delivery_at"),
            case((bound, "runner"), (r.source == "manual", "manual")).label(
                "receipt_source"
            ),
            r.id.label("receipt_id"),
            r.observed_at.label("delivery_observed_at"),
            d.policy_revision_hash.label("received_hash"),
            wanted.label("expected_hash"),
        )
        .select_from(devices)
        .outerjoin(
            d,
            and_(
                d.account_id == account,
                d.workstation_fingerprint == fp,
                d.agent_kind == "claude_code",
            ),
        )
        .outerjoin(r, snapshot_match())
        .cte()
    )


RUNNER_STATES = ("online", "busy", "idle", "asleep", "offline", "never")


def _with_fleet(
    account: UUID,
    devices: Any,
    runner_state: dict[str, str] | None,
    runner_offline: set[str] | None,
    findings: bool,
) -> Any:
    """Add runner presence and open findings only where the caller may see them.

    Unauthorized columns stay null so a filter or count never reads as zero.
    """
    fp = devices.c.id
    if runner_state is None:
        state: Any = cast(null(), String)
        offline: Any = cast(null(), Boolean)
    else:
        by_state: dict[str, list[str]] = {}
        for key, value in runner_state.items():
            by_state.setdefault(value, []).append(key)
        state = (
            case(
                *[(fp.in_(keys), name) for name, keys in sorted(by_state.items())],
                else_="never",
            )
            if by_state
            else literal("never")
        )
        offline = fp.in_(sorted(runner_offline or ())) if runner_offline else false()
    f = models.FleetFinding
    open_findings: Any = (
        select(func.count(f.id))
        .where(
            f.account_id == account,
            f.state == "open",
            f.device_key == func.concat("fp:", fp),
        )
        .correlate(devices)
        .scalar_subquery()
        if findings
        else cast(null(), Integer)
    )
    return select(
        devices,
        state.label("runner_state"),
        offline.label("runner_offline"),
        open_findings.label("open_findings"),
    ).cte()


INVENTORY_FILTERS = ("needs_decision", "not_allowed", "content_changed", "none")


def _inventory(account: UUID, fingerprint: Any, verdict: str) -> Any:
    """Match machines by the decision on their present extensions, in SQL.

    The same verdicts as each row's ``extensions`` counts, so a filtered
    machine always shows a matching count.
    """
    from preloop.models.crud import crud_discovered_extension

    if verdict == "none":
        return ~fingerprint.in_(
            crud_discovered_extension.device_fingerprints(
                account_id=account, verdict="present"
            )
        )
    return fingerprint.in_(
        crud_discovered_extension.device_fingerprints(
            account_id=account, verdict=verdict, require_evidence=True
        )
    )


def _inventory_totals(db: Session, account: UUID, source: Any) -> dict[str, int]:
    """Count machines per inventory filter in the filtered scope."""
    s = source.c
    row = db.execute(
        select(
            *(
                func.count().filter(_inventory(account, s.id, name))
                for name in INVENTORY_FILTERS
            )
        ).select_from(source)
    ).one()
    return dict(zip(INVENTORY_FILTERS, (int(n) for n in row), strict=True))


def device_facts(
    db: Session,
    user: models.User,
    fingerprint: str,
    *,
    roster: bool,
    hashes: dict[str, str],
    blocked: set[str],
) -> Any:
    """Use the same identity, freshness and receipt checks for repair previews."""
    devices = _devices(
        db,
        user,
        roster=roster,
        since=datetime.now(UTC) - timedelta(days=WINDOW_DAYS),
        channels={},
    )
    source = _with_settings(user.account_id, devices, hashes, blocked)
    return db.execute(select(source).where(source.c.id == fingerprint)).first()


def _governed(db: Session, user: models.User, source: Any) -> Any:
    """Count a linked agent once even when several machines report it."""
    c, a = models.DiscoveredAgentCandidate, models.ManagedAgent
    return (
        select(func.count(func.coalesce(a.id, c.id).distinct()))
        .select_from(c)
        .outerjoin(
            a,
            and_(
                a.id == c.managed_agent_id,
                a.account_id == user.account_id,
                agent_directory._agent_scope(db, user),
            ),
        )
        .where(
            c.account_id == user.account_id,
            c.status != "ignored",
            or_(
                a.id.is_not(None),
                and_(c.managed_agent_id.is_(None), c.status == "onboarded"),
            ),
            c.workstation_fingerprint.in_(select(source.c.id)),
        )
        .scalar_subquery()
    )


def _totals(
    db: Session, source: Any, *, user: models.User, roster: bool
) -> dict[str, Any]:
    """Count in SQL before paging, with unknown denominators distinct from zero."""
    s = source.c
    fresh = s.state.in_(REPORTING)
    (
        total,
        reporting,
        expected,
        matched,
        missing_device,
        current,
        locked,
        failed,
        discovered,
        governed,
        *channel_counts,
    ) = db.execute(
        select(
            func.count(),
            func.count().filter(fresh),
            func.count().filter(s.expected),
            func.count().filter(fresh, s.expected),
            func.min(s.id).filter(s.expected, ~fresh),
            func.count().filter(s.settings == "current"),
            func.count().filter(s.settings == "locked"),
            func.count().filter(s.settings.in_(("failed", "locked"))),
            func.sum(s.discovered),
            _governed(db, user, source),
            *(func.count().filter(s.channel == name) for name in CHANNELS),
        ).select_from(source)
    ).one()
    discovered, governed = int(discovered or 0), int(governed or 0)
    known = roster and (
        bool(expected)
        or bool(
            db.scalar(
                select(models.ExpectedDevice.id)
                .where(models.ExpectedDevice.account_id == user.account_id)
                .limit(1)
            )
        )
    )
    missing = expected - matched if known else None
    return dict(
        total=total,
        channels={
            name: n for name, n in zip(CHANNELS, channel_counts, strict=True) if n
        },
        reporting=reporting,
        expected=expected if known else None,
        matched=matched if known else None,
        missing=missing,
        missing_device=missing_device,
        unmatched=reporting - matched if known else None,
        current=current,
        locked=locked,
        failed=failed,
        discovered=discovered,
        governed=governed,
        agents=governed + discovered,
        not_governed=discovered + (missing or 0),
    )


def _fleet_totals(
    db: Session, source: Any, *, runners: bool, findings: bool
) -> dict[str, Any]:
    """Count runner presence and open findings in the filtered scope.

    Null, not zero, when the caller may not see the underlying records.
    """
    s = source.c
    row = db.execute(
        select(
            *(func.count().filter(s.runner_state == name) for name in RUNNER_STATES),
            func.count().filter(s.runner_offline),
            func.count().filter(s.open_findings > 0),
            func.coalesce(func.sum(s.open_findings), 0),
        ).select_from(source)
    ).one()
    states = dict(zip(RUNNER_STATES, row[: len(RUNNER_STATES)], strict=True))
    if runners:
        states["with_offline"] = row[len(RUNNER_STATES)]
    return dict(
        runner_states=states if runners else None,
        open_findings=row[-2] if findings else None,
        open_finding_total=int(row[-1]) if findings else None,
    )


def progress(
    db: Session,
    user: models.User,
    *,
    roster: bool,
    hashes: dict[str, str],
    blocked: set[str],
    channels: dict[str, str],
    since: datetime,
    q: ProgressQuery,
    runner_state: dict[str, str] | None = None,
    runner_offline: set[str] | None = None,
    findings: bool = False,
) -> dict[str, Any]:
    """Return one bounded page or independent totals in the same scope.

    ``runner_state`` is None when the caller may not see runners, and
    ``findings`` is False when fleet findings are not visible; their filters
    are then refused rather than read as empty.
    """
    account = user.account_id
    if (q.runner and runner_state is None) or (q.findings and not findings):
        raise PermissionError("Filter unavailable.")
    source = _with_fleet(
        account,
        _with_settings(
            account,
            _devices(db, user, roster=roster, since=since, channels=channels),
            hashes,
            blocked,
        ),
        runner_state,
        runner_offline,
        findings,
    )
    s = source.c
    filters = []
    if q.fingerprint:
        filters.append(s.id.in_(q.fingerprint))
    if q.scope == "expected":
        filters.append(s.expected)
    elif q.scope == "unmatched":
        filters.extend([~s.expected, s.state.in_(REPORTING)])
    for field in ("channel", "state", "settings"):
        if value := getattr(q, field):
            filters.append(s[field] == value)
    if q.governance == "unassigned":
        filters.append(s.owners == 0)
    elif q.governance:
        filters.append(s[q.governance] > 0)
    if q.runner == "with_offline":
        filters.append(s.runner_offline)
    elif q.runner:
        filters.append(s.runner_state == q.runner)
    if q.findings:
        filters.append(s.open_findings > 0)
    if q.inventory:
        filters.append(_inventory(account, s.id, q.inventory))
    if q.query:
        criteria = [
            s.label.icontains(q.query, autoescape=True),
            s.id.icontains(q.query, autoescape=True),
        ]
        if discovery_rule.eligible(db, user, "view_users"):
            c, a, u = models.DiscoveredAgentCandidate, models.ManagedAgent, models.User
            owners = (
                select(c.workstation_fingerprint)
                .join(a, c.managed_agent_id == a.id)
                .join(u, a.owner_user_id == u.id)
                .where(
                    c.account_id == account,
                    c.status != "ignored",
                    a.account_id == account,
                    agent_directory._agent_scope(db, user),
                    u.account_id == account,
                    u.is_active,
                    or_(
                        u.full_name.icontains(q.query, autoescape=True),
                        u.username.icontains(q.query, autoescape=True),
                    ),
                )
            )
            criteria.append(s.id.in_(owners))
        filters.append(or_(*criteria))
    if q.count:
        scoped = select(source).where(*filters).cte()
        result = _totals(db, scoped, user=user, roster=roster)
        result.update(
            _fleet_totals(
                db, scoped, runners=runner_state is not None, findings=findings
            )
        )
        result["inventory"] = _inventory_totals(db, account, scoped)
        if q.installation_id:
            result["decision_receipt"] = decision_for_installation(
                db,
                user,
                q.installation_id,
                scoped,
                decision_key=q.decision_key,
                since=q.since,
            )
        return result
    key = discovery_rule.digest(
        account,
        user.id,
        roster,
        q.model_dump(exclude={"limit", "cursor", "fingerprint"}),
        sorted(q.fingerprint),
    )
    order = {
        "device": s.id,
        "label": s.label,
        "report": s.observed_at,
        "state": s.state,
        "channel": s.channel,
    }
    page = agent_directory._page(
        db,
        source,
        filters,
        order[q.sort.lstrip("-")],
        ("-" if q.sort.startswith("-") else "") + key,
        False,
        q.cursor,
        q.limit,
    )
    from preloop.models.crud import crud_discovered_extension

    extensions = {
        item.pop("fingerprint"): item
        for item in crud_discovered_extension.device_counts(
            db,
            account_id=account,
            fingerprints=[row["id"] for row in page["items"]],
            require_evidence=True,
        )
    }
    for row in page["items"]:
        row["fingerprint"] = row.pop("id")
        row["extensions"] = extensions.get(
            row["fingerprint"],
            dict(total=0, needs_decision=0, not_allowed=0, changed=0),
        )
        row["runtime"] = None
        row["load_evidence"] = "unavailable"
        row["next_action"] = "managed_settings" if row["settings"] == "locked" else None
        if not roster:
            row["expected"] = None
    return dict(items=page["items"], next_cursor=page["nextCursor"])


def version_reports(
    db: Session,
    user: models.User,
    rows: list[models.DiscoveredAgentCandidate],
    decisions: dict[str, models.AgentApproval],
) -> dict[UUID, dict[str, Any]]:
    """Read the latest complete scan for this page, matching exact app contexts."""
    from preloop.services.agent_policy import _policy_of, evaluate

    account = user.account_id
    a = models.ManagedAgent
    show_owners = discovery_rule.eligible(db, user, "view_users")
    lifecycle = {
        agent_id: (state, owner if show_owners or owner == user.id else None)
        for agent_id, state, owner in db.execute(
            select(a.id, a.lifecycle_state, a.owner_user_id).where(
                models.ManagedAgent.account_id == account,
                models.ManagedAgent.id.in_(
                    [r.managed_agent_id for r in rows if r.managed_agent_id]
                ),
                agent_directory._agent_scope(db, user),
            )
        )
    }
    o = observations(account).c
    evidence = models.DiscoveryObservation
    latest = (
        select(o.fp, o.id, o.ended_at, o.received_at, o.reporter, o.installed)
        .where(
            o.fp.in_([r.workstation_fingerprint for r in rows]),
            o.reporter.is_not(None),
            o.completeness == "complete",
        )
        .distinct(o.fp)
        .order_by(o.fp, o.ended_at.desc(), o.received_at.desc(), o.id.desc())
        .cte()
    )
    scans = {
        r.fp: r
        for r in db.execute(
            select(latest, evidence.evidence["applications"].label("apps")).join(
                evidence,
                and_(latest.c.id == evidence.id, evidence.account_id == account),
            )
        )
    }
    result = {}
    for candidate in rows:
        decision = decisions.get(candidate.agent_kind)
        scan = scans.get(candidate.workstation_fingerprint)
        version = None
        verification = "waiting"
        if scan:
            apps = [
                app
                for app in scan.apps or []
                if app.get("agent_kind") == candidate.agent_kind
                and app.get("config_scope") != "managed_config"
            ]
            app = next(
                (
                    a
                    for a in apps
                    if a.get("config_path_hash") == candidate.config_path_hash
                ),
                None,
            )
            version = app.get("app_version") if app else None
            if (
                decision
                and decision.decided_at
                and min(scan.ended_at, scan.received_at) > decision.decided_at
            ):
                if scan.installed and (
                    not apps or (app and app.get("installed") == "false")
                ):
                    verification = "absent"
                elif version:
                    verification = evaluate(_policy_of(decision), version)[0]
                else:
                    verification = "unknown"
        agent_id = candidate.managed_agent_id
        link = lifecycle.get(agent_id) if agent_id else None
        result[candidate.id] = dict(
            agent_id=agent_id if link else None,
            owner_id=link[1] if link else None,
            lifecycle_state=link[0] if link else None,
            follow_up=(
                f"/console/devices/{candidate.workstation_fingerprint}?tab=evidence"
            ),
            complete_at=scan.ended_at if scan else None,
            complete_version=version,
            reporter=scan.reporter if scan else None,
            verification=verification,
        )
    return result


def governance_counts(
    db: Session, user: models.User, *, roster: bool
) -> dict[str, Any]:
    """Count candidates separately from expected machines with no fresh report."""
    since = datetime.now(UTC) - timedelta(days=WINDOW_DAYS)
    source = _devices(db, user, roster=roster, since=since, channels={})
    s = source.c
    absent = and_(s.expected, ~s.state.in_(REPORTING))
    discovered, governed, expected, missing, first = db.execute(
        select(
            func.sum(s.discovered),
            _governed(db, user, source),
            func.count().filter(s.expected),
            func.count().filter(absent),
            func.min(s.id).filter(absent),
        )
    ).one()
    result: dict[str, Any] = dict(
        discovered=int(discovered or 0),
        governed=int(governed or 0),
        agents=int(governed or 0) + int(discovered or 0),
        not_governed=int(discovered or 0) + missing,
    )
    if roster:
        delivery = models.ExtensionPolicyDelivery
        failed, failed_device = db.execute(
            select(func.count(), func.min(delivery.workstation_fingerprint)).where(
                delivery.account_id == user.account_id,
                delivery.agent_kind == "claude_code",
                delivery.state == "not_delivered",
                delivery.workstation_fingerprint.op("~")("^[a-f0-9]{64}$"),
            )
        ).one()
        result.update(failed=failed, failed_device=failed_device)
    if expected:
        result.update(machines=expected, missing=missing, missing_device=first)
    return result


def organization_setup(
    db: Session, account: UUID, connection_id: UUID
) -> dict[str, Any] | None:
    """Select safe enrollment controls only. Never fetch the signed block or keys."""
    org = models.ClaudeOrgConnection
    row = (
        db.execute(
            select(
                org.id,
                org.enabled,
                org.discovery_enabled,
                org.max_devices,
                org.bootstrap_mode,
                org.allow_device_opt_out,
                org.decision_max_age_seconds,
                org.hook_fail_mode,
                org.block_sections,
                org.telemetry_tool_details,
            ).where(org.account_id == account, org.id == connection_id)
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def decision_for_installation(
    db: Session,
    user: models.User,
    installation: UUID,
    scope: Any,
    *,
    decision_key: UUID | None,
    since: datetime | None,
) -> dict[str, Any] | None:
    """Return a receipt only for reviewed bytes on a machine in the selected scope."""
    from urllib.parse import quote

    from preloop.models.crud import crud_extension_approval, extension_review
    from preloop.schemas.discovered_extension import ExtensionApprovalSummary

    account = user.account_id
    i, a, e = (
        models.DiscoveredExtension,
        models.ExtensionApproval,
        models.ExtensionDecisionEvent,
    )
    row = db.scalar(
        select(i).where(
            i.account_id == account,
            i.id == installation,
            i.present,
            i.workstation_fingerprint.in_(select(scope.c.id)),
        )
    )
    if row is None:
        raise LookupError
    identity = dict(
        agent_kind=row.agent_kind,
        extension_kind=row.extension_kind,
        extension_id=row.extension_id,
    )
    pair = db.execute(
        select(a, e)
        .join(
            e,
            and_(
                e.account_id == a.account_id,
                e.agent_kind == a.agent_kind,
                e.extension_kind == a.extension_kind,
                e.extension_id == a.extension_id,
                e.revision == a.revision,
                e.action == "state_changed",
                e.request_key.is_not(None),
                e.new_state == a.approval_state,
                e.decided_by_user_id.is_not_distinct_from(a.decided_by_user_id),
            ),
        )
        .where(
            a.account_id == account,
            a.agent_kind == row.agent_kind,
            a.extension_kind == row.extension_kind,
            a.extension_id == row.extension_id,
            a.approval_state != "unknown",
        )
    ).one_or_none()
    if not pair:
        return None
    approval, event = pair
    receipt = event.receipt or {}
    if (
        row.workstation_fingerprint not in receipt.get("devices", [])
        or receipt.get("installations", {}).get(str(row.id))
        != extension_review.installation_digest(row)
        or event.note != approval.note
        or event.content_scope != approval.content_scope
        or (
            decision_key
            and (
                event.request_key != decision_key or event.decided_by_user_id != user.id
            )
        )
        or (since and event.created_at < since)
    ):
        return None
    snapshot = ExtensionApprovalSummary.model_validate(
        crud_extension_approval.summary(db, [approval])[0]
    )
    try:
        saved = ExtensionApprovalSummary.model_validate(receipt.get("result"))
    except ValueError:
        return None
    # Display names may change. The immutable pin identities and actors must match.
    for pin in snapshot.pins:
        pin.pinned_by = None
    if saved.model_copy(update={"previous_hashes": None}) != snapshot:
        return None
    pins = {pin.content_hash for pin in snapshot.pins}
    if (
        approval.approval_state == "approved"
        and approval.content_scope != "any"
        and row.content_hash not in pins
    ):
        return None
    return dict(
        **identity,
        id=event.id,
        revision=event.revision,
        decision=event.new_state,
        at=event.created_at,
        version=row.version,
        content_scope=snapshot.content_scope,
        content_hash=row.content_hash,
        href="/console/agents/extensions/"
        + "/".join(quote(part, safe="") for part in identity.values())
        + "?tab=history",
    )


def inventory_impact(
    db: Session,
    user: models.User,
    items: list[dict[str, Any]],
    approvals: list[models.AgentApproval],
) -> None:
    """Enrich only the inline inventory rows. Runner-only findings stay separate."""
    c = models.DiscoveredAgentCandidate
    inline = {
        device["candidate_id"]: device
        for item in items
        for device in item["devices"]
        if device["candidate_id"]
    }
    if not inline:
        return
    candidates = list(
        db.scalars(
            select(c).where(
                c.account_id == user.account_id, c.id.in_(inline), c.status != "ignored"
            )
        )
    )
    reports = version_reports(
        db, user, candidates, {row.agent_kind: row for row in approvals}
    )
    for ident, facts in reports.items():
        inline[ident].update(facts)
