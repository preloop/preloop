"""Windowed extension summaries. File text never participates in these queries."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import String, and_, case, cast, func, literal, or_, select, tuple_
from sqlalchemy.dialects.postgresql import aggregate_order_by, array_agg
from sqlalchemy.orm import Session, aliased

from preloop.models.crud.member_display import member_label
from preloop.models import models
from preloop.models.crud import crud_extension_load_evidence
from preloop.schemas.discovered_extension import (
    ExtensionDirectoryQuery,
    ExtensionReportIdentity,
)
from preloop.schemas.extension_capabilities import extension_capabilities
from preloop.utils.permissions import user_holds_permission

from .agent_directory import _agent_scope, _page
from .discovered_extension import (
    EXTENSION_VERDICT_STATES,
    crud_discovered_extension,
    needs_decision_sql,
)
from .extension_approval import (
    approval_join,
    effective_state_sql,
    legacy_any_version_sql,
)
from .extension_receipt import runner_match, snapshot_match
from .extension_review import _digest, matches


WAITING_STATES = ("waiting", "waiting_on_devices", "waiting_reported")


def _key(m: Any) -> tuple[Any, ...]:
    """The account predicate is always applied before combining these keys."""
    return (m.agent_kind, m.extension_kind, m.extension_id)


def _identity(m: Any) -> Any:
    """Generate an opaque stable row id independent of the displayed name."""
    return func.concat(m.agent_kind, "/", m.extension_kind, "/", m.extension_id).label(
        "id"
    )


def _install_filters(q: ExtensionDirectoryQuery, account: UUID) -> list[Any]:
    """Keep the original inventory facets together on the same installation."""
    d, o, k = models.DiscoveredExtension, models.DiscoveryObservation, models.ApiKey
    filters = []
    for column, value in (
        (d.scope, q.scope),
        (d.source_kind, q.source_kind),
        (d.workstation_fingerprint, q.fingerprint),
        (d.content_hash, q.content_hash),
    ):
        if value:
            filters.append(column == value)
    if q.capability:
        filters.append(d.capabilities.contains([q.capability]))
    if q.person_id:
        keys = select(k.id).where(k.account_id == account, k.user_id == q.person_id)
        filters.append(
            d.last_observation_id.in_(
                select(o.id).where(
                    o.account_id == account,
                    or_(
                        o.owner_user_id == q.person_id,
                        o.source_ref == q.person_id,
                        o.source_ref.in_(keys),
                    ),
                )
            )
        )
    return filters


def _inventory(
    account: UUID, q: ExtensionDirectoryQuery, devices: Any, direct: Any
) -> Any:
    """Aggregate installations first, retaining the worst effective state."""
    d, a = models.DiscoveredExtension, models.ExtensionApproval
    state = effective_state_sql(require_evidence=True)
    name = func.coalesce(func.nullif(d.details["name"].as_string(), ""), d.extension_id)
    filters = _install_filters(q, account)
    rows = (
        select(
            *_key(d),
            func.count().label("installations"),
            func.count(func.distinct(d.workstation_fingerprint)).label("device_count"),
            func.min(d.first_seen_at).label("first_seen_at"),
            func.max(d.last_seen_at).label("last_seen_at"),
            func.bool_or(d.id_hashed).label("hidden"),
            (
                func.bool_or(needs_decision_sql(account, state))
                if q.state in WAITING_STATES
                else literal(False)
            ).label("waiting"),
            (array_agg(aggregate_order_by(name, d.last_seen_at.desc(), d.id.desc())))[
                1
            ].label("name"),
            func.array_remove(func.array_agg(func.distinct(d.version)), None).label(
                "versions"
            ),
            func.array_agg(func.distinct(d.source_kind)).label("sources"),
            func.array_agg(func.distinct(d.scope)).label("scopes"),
            func.bool_or(d.workstation_fingerprint.in_(devices)).label("on_device"),
            case(
                (func.bool_or(state == "content_changed"), "content_changed"),
                (func.bool_or(state == "content_unverified"), "content_unverified"),
                else_=func.max(state),
            ).label("effective_state"),
        )
        .outerjoin(a, approval_join())
        .where(d.account_id == account, d.present, *filters)
        .group_by(*_key(d))
        .cte()
    )
    l = models.ExtensionLoadEvidence
    loads = (
        select(
            *_key(l),
            func.count(func.distinct(func.coalesce(l.seat_email, ""))).label("seats"),
            func.sum(l.session_count).label("sessions"),
            func.max(l.last_loaded_at).label("last_load"),
            func.min(l.first_loaded_at).label("first_load"),
        )
        .where(
            l.account_id == account,
            l.last_loaded_at >= datetime.now(UTC) - timedelta(days=90),
        )
        .group_by(*_key(l))
        .cte()
    )
    keys: Any
    if q.view == "decisions":
        keys = select(*_key(a)).where(a.account_id == account)
        if filters:
            keys = keys.where(tuple_(*_key(a)).in_(select(*_key(rows.c))))
    else:
        keys = select(*_key(rows.c))
        if not filters:
            keys = keys.union(select(*_key(loads.c)), select(*_key(direct.c)))
    k = keys.subquery()
    joined = tuple_(*_key(k.c))
    reported = and_(
        rows.c.device_count.is_(None),
        or_(loads.c.seats.is_not(None), direct.c.observed.is_not(None)),
    )
    return (
        select(
            _identity(k.c),
            *_key(k.c),
            func.coalesce(rows.c.name, k.c.extension_id).label("name"),
            func.coalesce(rows.c.installations, 0).label("installations"),
            func.coalesce(rows.c.device_count, 0).label("device_count"),
            rows.c.versions,
            rows.c.sources,
            rows.c.scopes,
            rows.c.first_seen_at,
            func.coalesce(
                rows.c.last_seen_at, loads.c.last_load, direct.c.observed, a.decided_at
            ).label("last_seen_at"),
            func.coalesce(a.approval_state, "unknown").label("approval_state"),
            func.coalesce(rows.c.effective_state, a.approval_state, "unknown").label(
                "effective_state"
            ),
            func.coalesce(a.revision, 0).label("revision"),
            a.content_scope,
            a.version_constraint,
            a.decided_at,
            legacy_any_version_sql().label("legacy"),
            and_(
                func.lower(func.trim(k.c.extension_id)).not_in(
                    ["redacted", "unknown", "[redacted]", ""]
                ),
                ~func.coalesce(rows.c.hidden, False),
                ~k.c.extension_id.contains("/"),
            ).label("decidable"),
            loads.c.seats,
            loads.c.last_load,
            loads.c.first_load,
            loads.c.sessions,
            reported.label("evidence_only"),
            rows.c.waiting,
            direct.c.observed.label("direct"),
            case(
                (direct.c.observed.is_not(None), "direct"),
                (rows.c.on_device, "device"),
                else_="type",
            ).label("attribution"),
        )
        .select_from(k)
        .outerjoin(rows, joined == tuple_(*_key(rows.c)))
        .outerjoin(loads, joined == tuple_(*_key(loads.c)))
        .outerjoin(direct, joined == tuple_(*_key(direct.c)))
        .outerjoin(a, and_(a.account_id == account, joined == tuple_(*_key(a))))
        .subquery()
    )


def _definitions(
    db: Session, account: UUID, q: ExtensionDirectoryQuery
) -> dict[str, Any]:
    """Count and page the same filtered definitions, including report-only rows."""
    candidate, link, d = (
        models.DiscoveredAgentCandidate,
        models.ExtensionLoadLink,
        models.DiscoveredExtension,
    )
    devices = select(candidate.workstation_fingerprint).where(
        candidate.account_id == account,
        candidate.managed_agent_id == q.agent_id,
        literal(q.agent_id is not None),
    )
    direct = (
        select(*_key(link), func.max(link.observed_at).label("observed"))
        .where(
            link.account_id == account,
            link.agent_id == q.agent_id,
            link.observed_at >= datetime.now(UTC) - timedelta(days=90),
        )
        .group_by(*_key(link))
        .cte()
    )
    source = _inventory(account, q, devices, direct)
    # Bind continuations to this account and facet set, including agent scope.
    scope = _digest(
        [account, q.model_dump(exclude={"cursor", "limit", "count", "freeze"})]
    )
    c = source.c
    filters = []
    for column, value in (
        (c.extension_kind, q.extension_kind),
        (c.agent_kind, q.agent_kind),
        (c.extension_id, q.extension_id),
        (c.attribution, q.attribution),
    ):
        if value:
            filters.append(column == value)
    if q.query.strip():
        term = q.query.strip()
        filters.append(
            or_(
                c.extension_id.icontains(term, autoescape=True),
                tuple_(*_key(c)).in_(
                    select(*_key(d)).where(
                        d.account_id == account,
                        d.present,
                        or_(
                            d.details["name"]
                            .as_string()
                            .icontains(term, autoescape=True),
                            d.details["description"]
                            .as_string()
                            .icontains(term, autoescape=True),
                        ),
                    )
                ),
            )
        )
    if q.state in WAITING_STATES:
        if q.state != "waiting":
            only_reported = q.state == "waiting_reported"
            filters.append(c.evidence_only.is_(only_reported))
        filters.extend(
            [
                # Report-only definitions have no installation or first scan.
                or_(
                    c.waiting,
                    and_(
                        c.evidence_only,
                        c.effective_state.in_(
                            EXTENSION_VERDICT_STATES["needs_decision"]
                        ),
                    ),
                ),
                c.decidable,
            ]
        )
    elif q.state == "legacy":
        filters.append(c.legacy)
    elif q.state == "reported":
        filters.append(c.evidence_only)
    elif q.state:
        filters.append(c.effective_state == q.state)
    # A window over the same predicate as the count detects reordered pages
    # without keeping a transaction or an account-wide list in memory.
    stamp = func.hashtextextended(
        func.concat_ws(
            "|",
            c.id,
            c.name,
            c.decidable,
            c.revision,
            c.effective_state,
            c.installations,
            c.device_count,
            c.seats,
            c.last_seen_at,
        ),
        0,
    )
    if q.freeze:
        # One statement fixes membership. Never chase a moving result across pages.
        items = [
            dict(row)
            for row in db.execute(
                select(
                    c.id,
                    *_key(c),
                    c.decidable,
                    c.revision,
                    func.sum(stamp).over().label("stamp"),
                )
                .where(*filters)
                .order_by(c.id)
                .limit(501)
            ).mappings()
        ]
        if len(items) > 500:
            raise ValueError("Narrow the selection to 500 definitions")
        snapshot = _digest([scope, int(items[0]["stamp"]) if items else 0])
        for item in items:
            del item["stamp"]
        return {"items": items, "snapshot": snapshot}
    if q.count:
        groups = db.execute(
            select(
                c.extension_kind,
                func.count(),
                func.count().filter(*filters),
                func.sum(c.installations).filter(*filters),
                func.count().filter(c.evidence_only, *filters),
                func.sum(stamp).filter(*filters),
            ).group_by(c.extension_kind)
        ).all()
        return dict(
            snapshot=_digest([scope, sum(int(r[5] or 0) for r in groups)]),
            total=sum(r[1] for r in groups),
            matched=sum(r[2] for r in groups),
            installations=sum(int(r[3] or 0) for r in groups),
            reported_only=sum(r[4] for r in groups),
            groups={r[0]: r[2] for r in groups if r[2]},
        )
    cursor, _, expected = (q.cursor or "").partition(".")
    if q.cursor and not expected:
        raise ValueError("Invalid snapshot cursor")
    if q.group:
        grouped = (
            select(
                c.extension_kind.label("id"),
                func.count().label("size"),
                func.sum(func.sum(stamp)).over().label("stamp"),
            )
            .where(*filters)
            .group_by(c.extension_kind)
            .subquery()
        )
        page = _page(
            db,
            grouped,
            [],
            grouped.c.id,
            "kind" + scope,
            False,
            cursor or None,
            q.limit,
        )
    else:
        snapshot_rows = (
            select(source, func.sum(stamp).over().label("stamp"))
            .where(*filters)
            .subquery()
        )
        c = snapshot_rows.c
        order = {
            "name": c.name,
            "kind": c.extension_kind,
            "decision": c.effective_state,
            "seen": c.last_seen_at,
            "devices": func.lpad(cast(c.device_count, String), 20, "0"),
            "loaded": func.lpad(cast(c.seats, String), 20, "0"),
        }[q.sort.lstrip("-")]
        page = _page(
            db, snapshot_rows, [], order, q.sort + scope, False, cursor or None, q.limit
        )
    rows = page["items"]
    snapshot = _digest([scope, int(rows[0]["stamp"]) if rows else 0])
    if expected and expected != snapshot:
        raise ValueError("Inventory changed during paging")
    if page["nextCursor"]:
        page["nextCursor"] += "." + snapshot
    for row in rows:
        del row["stamp"]
        row["snapshot"] = snapshot
    page["snapshot"] = snapshot
    if q.group:
        return page
    telemetry = crud_extension_load_evidence.has_any(db, account_id=account)
    for row in page["items"]:
        del row["waiting"]
        row["verification_reason"] = (
            "Missing content hash"
            if row["effective_state"] == "content_unverified"
            else None
        )
        row["loaded"] = (
            {"seats": row["seats"] or 0, "last_loaded_at": row["last_load"]}
            if telemetry
            else None
        )
    return page


def _installations(
    db: Session, actor: models.User, q: ExtensionDirectoryQuery, current: set[str]
) -> dict[str, Any]:
    """Resolve the exact observation and distinguish a credential from a claim."""
    account = actor.account_id
    d, a, o, k = (
        models.DiscoveredExtension,
        models.ExtensionApproval,
        models.DiscoveryObservation,
        models.ApiKey,
    )
    delivery, link = models.ExtensionPolicyDelivery, models.ExtensionLoadLink
    reporter, owner = aliased(models.User), aliased(models.User)
    labels = user_holds_permission(db, actor, "view_users")
    visible = select(func.max(link.observed_at)).where(
        link.account_id == account,
        link.fingerprint == d.workstation_fingerprint,
        tuple_(*_key(link)) == tuple_(*_key(d)),
        link.observed_at >= datetime.now(UTC) - timedelta(days=90),
    )
    receipt = models.ExtensionReceipt
    if q.agent_id:
        visible = visible.where(link.agent_id == q.agent_id)
    else:
        visible = visible.where(
            link.agent_id.in_(
                select(models.ManagedAgent.id).where(_agent_scope(db, actor))
            )
        )
    source = (
        select(
            cast(d.id, String).label("id"),
            *_key(d),
            d.workstation_fingerprint.label("fingerprint"),
            d.version,
            d.source_kind,
            d.scope,
            d.enabled,
            d.load_state,
            d.profile_ref,
            d.project_ref_hash,
            d.source_ref_hash,
            d.first_seen_at,
            d.last_seen_at,
            d.content_hash,
            d.content_hash_status,
            d.details,
            d.event,
            d.hook_count,
            d.id_hashed,
            effective_state_sql(require_evidence=True).label("effective_state"),
            a.revision,
            a.decided_at,
            visible.scalar_subquery().label("direct"),
            o.ended_at,
            o.received_at,
            case(
                (k.id.is_not(None), "API key"),
                (reporter.id.is_not(None), "Signed-in member"),
                (o.id.is_not(None), "Discovery report"),
                else_="Unknown",
            ).label("source"),
            (member_label(reporter) if labels else literal(None)).label("reporter"),
            (member_label(owner) if labels else literal(None)).label("owner"),
            delivery.state.label("delivery"),
            func.coalesce(receipt.observed_at, delivery.reported_at).label(
                "delivery_at"
            ),
            delivery.policy_revision_hash,
            case(
                (runner_match(), "runner"), (receipt.source == "manual", "manual")
            ).label("receipt_source"),
        )
        .select_from(d)
        .outerjoin(a, approval_join())
        .outerjoin(
            o,
            and_(
                o.id == d.last_observation_id,
                o.account_id == account,
                o.workstation_fingerprint == d.workstation_fingerprint,
            ),
        )
        .outerjoin(k, and_(k.account_id == account, k.id == o.source_ref))
        .outerjoin(
            reporter,
            and_(
                reporter.account_id == account,
                reporter.id == func.coalesce(k.user_id, o.source_ref),
            ),
        )
        .outerjoin(
            owner, and_(owner.account_id == account, owner.id == o.owner_user_id)
        )
        .outerjoin(
            delivery,
            and_(
                delivery.account_id == account,
                delivery.agent_kind == d.agent_kind,
                delivery.workstation_fingerprint == d.workstation_fingerprint,
            ),
        )
        # Only the receipt that advanced the snapshot can identify its source.
        # An older writer's snapshot has no authenticated source.
        .outerjoin(receipt, snapshot_match())
        .where(d.account_id == account, d.present, *_install_filters(q, account))
    )
    for column, value in zip(
        _key(d), (q.agent_kind, q.extension_kind, q.extension_id), strict=True
    ):
        if value:
            source = source.where(column == value)
    sub = source.subquery()
    page = _page(db, sub, [], sub.c.last_seen_at, "-seen", q.count, q.cursor, q.limit)
    if not page.get("items"):
        return page
    # A hidden agent's activity must not change the evidence a reader sees.
    producer = db.scalar(
        select(link.id)
        .where(
            link.account_id == account,
            link.agent_id == q.agent_id
            if q.agent_id
            else link.agent_id.in_(
                select(models.ManagedAgent.id).where(_agent_scope(db, actor))
            ),
        )
        .limit(1)
    )
    for row in page.get("items", []):
        row["load_evidence"] = (
            "linked"
            if row.get("direct")
            else "none"
            if producer is not None
            else "unavailable"
        )
        row["current"] = (
            row["agent_kind"] == "claude_code" and row["fingerprint"] in current
        )
        row["capabilities"] = extension_capabilities(
            row["extension_kind"], row["details"]
        )
    return page


def directory(
    db: Session, actor: models.User, q: ExtensionDirectoryQuery, current: set[str]
) -> dict[str, Any]:
    """Read a single bounded page. No content or seat addresses leave storage."""
    account = actor.account_id
    if q.person_id and not user_holds_permission(db, actor, "view_users"):
        raise PermissionError("Person is unavailable")
    if q.agent_id:
        agent = models.ManagedAgent
        kind = db.scalar(
            select(agent.agent_kind).where(
                agent.id == q.agent_id,
                agent.account_id == account,
                _agent_scope(db, actor),
            )
        )
        if not kind:
            raise PermissionError("Agent is unavailable")
        q = q.model_copy(update={"agent_kind": kind})
    if q.view in ("definitions", "decisions"):
        return _definitions(db, account, q)
    if q.view == "installations":
        return _installations(db, actor, q, current)
    if q.view == "coverage":
        o = models.DiscoveryObservation
        devices = (
            select(o.workstation_fingerprint.label("id"))
            .where(o.account_id == account)
            .distinct()
            .subquery()
        )
        page = _page(db, devices, [], devices.c.id, "name", q.count, q.cursor, q.limit)
        if page.get("items"):
            rows = crud_discovered_extension.coverage(
                db, account_id=account, fingerprints=[r["id"] for r in page["items"]]
            )
            page["items"] = sorted(
                [dict(id=r["fingerprint"], **r) for r in rows], key=lambda r: r["id"]
            )
        return page
    identity = None
    if q.agent_kind or q.extension_id or q.extension_kind:
        if not q.extension_kind:
            raise ValueError("Incomplete identity")
        identity = ExtensionReportIdentity(
            agent_kind=q.agent_kind or "",
            extension_kind=q.extension_kind or "plugin",
            extension_id=q.extension_id or "",
        )
    if q.view == "history":
        event, user = models.ExtensionDecisionEvent, models.User
        source = (
            select(
                cast(event.id, String).label("id"),
                *_key(event),
                event.created_at,
                event.action,
                event.content_scope,
                event.previous_state,
                event.new_state,
                event.note,
                event.content_hash,
                event.revision,
                event.receipt["devices"].label("devices"),
                member_label(user).label("actor"),
            )
            .outerjoin(
                user,
                and_(user.id == event.decided_by_user_id, user.account_id == account),
            )
            .where(event.account_id == account)
        )
        if identity:
            source = source.where(matches(event, account, identity))
        sub = source.subquery()
        return _page(db, sub, [], sub.c.created_at, "-seen", q.count, q.cursor, q.limit)
    if not identity:
        raise ValueError("Choose one identity")
    load = models.ExtensionLoadEvidence
    seats = (
        select(
            cast(load.id, String).label("id"),
            load.seat_email.is_not(None).label("named_seat"),
            load.first_loaded_at,
            load.last_loaded_at,
            load.session_count,
            load.scope,
            load.version,
        )
        .where(
            matches(load, account, identity),
            load.last_loaded_at >= datetime.now(UTC) - timedelta(days=90),
        )
        .subquery()
    )
    return _page(
        db, seats, [], seats.c.last_loaded_at, "-seen", q.count, q.cursor, q.limit
    )
