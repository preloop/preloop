"""Transactional discovery reconciliation and personal, cursor-paged Inbox reads."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    DateTime,
    Text,
    case,
    cast,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy import tuple_
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import discovery_facts, discovery_rule
from preloop.models.crud import extension_risk_check as checks
from preloop.models.crud.discovered_extension import after_inventory, needs_decision_sql
from preloop.models.crud.expected_device import crud_expected_device
from preloop.models.crud.extension_approval import (
    approval_join,
    effective_state,
    effective_state_sql,
)
from preloop.schemas.discovery_rule import DiscoveryRuleDraft

Subject = tuple[str, str, str]
Review = models.DiscoveryReview


def inventory(
    db: Session,
    account: UUID,
    draft: DiscoveryRuleDraft,
    subjects: set[Subject] | None = None,
) -> dict[str, dict[str, Any]]:
    """Fold only identical evidence. Missing bytes stay scoped to an installation."""
    d, a, p = (
        models.DiscoveredExtension,
        models.ExtensionApproval,
        models.ExtensionApprovalPin,
    )
    found: dict[str, dict[str, Any]] = {}
    first: dict[tuple[str, str], list[dict[str, Any]]] = {}
    query = (
        select(d, a, after_inventory())
        .outerjoin(
            a,
            (a.account_id == d.account_id)
            & (a.agent_kind == d.agent_kind)
            & (a.extension_kind == d.extension_kind)
            & (a.extension_id == d.extension_id),
        )
        .where(
            d.account_id == account,
            d.present,
            d.agent_kind.in_(draft.agent_kinds),
            d.extension_kind.in_(draft.extension_kinds),
        )
    )
    if subjects is not None:
        query = query.where(
            tuple_(d.agent_kind, d.extension_kind, d.extension_id).in_(subjects)
        )
    query = query.execution_options(populate_existing=True)
    pins: dict[UUID, set[str]] = {}
    baseline: dict[UUID, str] = {}
    pin_query = (
        select(p.approval_id, p.content_hash)
        .join(a, p.approval_id == a.id)
        .where(a.account_id == account)
        .order_by(p.pinned_at, p.id)
    )
    if subjects is not None:
        pin_query = pin_query.where(
            tuple_(a.agent_kind, a.extension_kind, a.extension_id).in_(subjects)
        )
    for ident, content in db.execute(pin_query):
        pins.setdefault(ident, set()).add(content)
        baseline[ident] = content
    # A name denial still applies, but newly observed bytes need their own review.
    previous = select(Review).where(
        Review.account_id == account,
        Review.state == "decided",
        Review.facts["declined_revision"].as_integer().is_not(None),
    )
    if subjects is not None:
        previous = previous.where(
            tuple_(Review.agent_kind, Review.kind, Review.subject).in_(subjects)
        )
    declined: dict[tuple[str, str, str, int], set[str]] = {}
    for prior in db.scalars(previous):
        declined.setdefault(
            (
                prior.agent_kind,
                prior.kind,
                prior.subject,
                prior.facts["declined_revision"],
            ),
            set(),
        ).add(prior.facts["identity"])
    for row, decision, later in db.execute(query):
        state = effective_state(
            row,
            decision,
            pins.get(decision.id) if decision else None,
            require_evidence=True,
        )
        if state == "approved" or (
            row.extension_kind == "mcp_server" and row.extension_id == "preloop"
        ):
            continue
        redacted = row.id_hashed or row.extension_id.strip().casefold() in (
            "",
            "unknown",
            "[redacted]",
            "redacted",
        )
        incomplete = redacted or (
            not row.content_hash and row.extension_kind != "mcp_server"
        )
        key = discovery_rule.digest(
            row.agent_kind,
            row.extension_kind,
            row.extension_id,
            row.content_hash or row.version,
            row.id if incomplete else None,
        )
        if state == "unapproved":
            reviewed = declined.get(
                (
                    row.agent_kind,
                    row.extension_kind,
                    row.extension_id,
                    decision.revision,
                )
            )
            if not reviewed or key in reviewed:
                continue
            state = "content_changed"
        item = found.setdefault(
            key,
            dict(
                agent_kind=row.agent_kind,
                extension_kind=row.extension_kind,
                extension_id=row.extension_id,
                approval_state=decision.approval_state if decision else "unknown",
                decision_revision=decision.revision if decision else 0,
                effective_state=state,
                content_hash=row.content_hash,
                pin_count=len(pins.get(decision.id, ())) if decision else 0,
                evidence_only=redacted,
                missing_hash=incomplete,
                versions=set(),
                sources=set(),
                machines=set(),
                first_seen_at=row.first_seen_at,
                last_seen_at=row.last_seen_at,
                change=discovery_facts.change_of(state),
                changed_at=row.content_changed_at,
                decided_at=decision.decided_at if decision else None,
                baseline_hash=baseline.get(decision.id)
                if decision and decision.approval_state == "approved"
                else None,
                name=row.extension_id,
                description=None,
                named_at=None,
            ),
        )
        if not later and not item["machines"] and not decision:
            first.setdefault((row.workstation_fingerprint, row.agent_kind), []).append(
                item
            )
        # The newest report names it, as in the inventory.
        if item["named_at"] is None or row.last_seen_at > item["named_at"]:
            details = row.details or {}
            item.update(
                named_at=row.last_seen_at,
                name=(not redacted and details.get("name")) or row.extension_id,
                description=details.get("description") or None,
                group=discovery_facts.group_of(
                    row.extension_kind,
                    row.extension_id,
                    details,
                    row.content_hash,
                    key,
                ),
            )
        # One undated device had it first, so a later report is not the date.
        if item["changed_at"]:
            item["changed_at"] = row.content_changed_at and min(
                item["changed_at"], row.content_changed_at
            )
        if row.version:
            item["versions"].add(row.version)
        item["sources"].add(row.source_kind)
        item["machines"].add(row.workstation_fingerprint)
        item["first_seen_at"] = min(item["first_seen_at"], row.first_seen_at)
        item["last_seen_at"] = max(item["last_seen_at"], row.last_seen_at)
    if "agent" in draft.extension_kinds:
        c, b = models.DiscoveredAgentCandidate, models.AgentApproval
        agents = (
            select(c, b)
            .outerjoin(
                b, (b.account_id == c.account_id) & (b.agent_kind == c.agent_kind)
            )
            .where(
                c.account_id == account,
                c.status != "ignored",
                c.agent_kind.in_(draft.agent_kinds),
            )
        )
        if subjects is not None:
            agents = agents.where(
                c.agent_kind.in_([k for k, t, _ in subjects if t == "agent"])
            )
        for candidate, policy in db.execute(agents):
            if (
                policy
                and policy.approval_state != "unknown"
                and not (
                    policy.approval_state == "approved"
                    and policy.exact_version
                    and policy.exact_version != candidate.agent_version
                )
            ):
                continue
            version = candidate.agent_version
            key = discovery_rule.digest(
                candidate.agent_kind,
                "agent",
                version,
                candidate.id if not version else None,
            )
            item = found.setdefault(
                key,
                dict(
                    agent_kind=candidate.agent_kind,
                    extension_kind="agent",
                    extension_id="",
                    decision_revision=policy.revision if policy else 0,
                    versions={version} if version else set(),
                    sources={"discovery"},
                    machines=set(),
                    first_seen_at=candidate.first_seen_at,
                    last_seen_at=candidate.last_seen_at,
                    change="new",
                ),
            )
            machine = (candidate.workstation_fingerprint, candidate.agent_kind)
            if machine in first and not item["machines"] and not policy:
                first[machine].append(item)
            item["machines"].add(candidate.workstation_fingerprint)
            item["first_seen_at"] = min(item["first_seen_at"], candidate.first_seen_at)
            item["last_seen_at"] = max(item["last_seen_at"], candidate.last_seen_at)
    for (device, agent), items in first.items():
        if len(items) > 1:
            for item in items:
                item["inventory_device"] = device
                item["inventory_key"] = discovery_rule.digest(device, agent)
    for key, item in found.items():
        item["identity"] = key
        item.pop("named_at", None)
        item["since"] = discovery_facts.since_of(
            item["change"],
            item["first_seen_at"],
            item.get("changed_at"),
            item.get("decided_at"),
        )
        for field in ("versions", "sources", "machines"):
            item[field] = sorted(item[field])
        for field in ("first_seen_at", "last_seen_at", "since"):
            item[field] = item[field].replace(tzinfo=UTC).isoformat()
        for field in ("changed_at", "decided_at"):
            if item.get(field):
                item[field] = item[field].replace(tzinfo=UTC).isoformat()
        item["devices"] = len(item["machines"])
    return found


def reported(db: Session, account: UUID, device: str, *, folded: bool = False) -> None:
    """Reconcile the reporting machine, including definitions just removed.

    A profile fold may retire another fingerprint, so use the full scope for it.
    """
    if folded:
        refresh(db, account)
        return
    rule = discovery_rule.get(db, account)
    if not rule or not rule.enabled:
        return
    d, c = models.DiscoveredExtension, models.DiscoveredAgentCandidate
    subjects = {
        (kind, ext, ident)
        for kind, ext, ident in db.execute(
            select(d.agent_kind, d.extension_kind, d.extension_id)
            .where(d.account_id == account, d.workstation_fingerprint == device)
            .distinct()
        )
    }
    subjects.update(
        (kind, "agent", "")
        for kind in db.scalars(
            select(c.agent_kind)
            .where(c.account_id == account, c.workstation_fingerprint == device)
            .distinct()
        )
    )
    if subjects:
        refresh(db, account, subjects=subjects)


def active_keys(db: Session, account: UUID) -> set[str]:
    """Pending identities survive a workflow edit without including the backlog."""
    return set(
        db.scalars(
            select(Review.facts["identity"].as_string()).where(
                Review.account_id == account,
                Review.rule_id.is_not(None),
                Review.state == "waiting",
            )
        )
    )


def publish(db: Session, row: models.DiscoveryReview) -> None:
    """Store the event in the same transaction. No file text or external send."""
    db.flush()
    from .notification_delivery import publish as send_review

    db.add(models.DiscoveryNotice(review_id=row.id))
    send_review(
        db, row.account_id, f"review:{row.id}", "review", recipient=row.recipient_id
    )


def close(row: models.DiscoveryReview, state: str, actor: UUID | None = None) -> None:
    """Retain the original evidence and terminal reason."""
    row.state = state
    row.closed_at = datetime.now(UTC)
    row.closed_by = actor


def refresh(
    db: Session,
    account: UUID,
    *,
    configure: bool = False,
    actor: UUID | None = None,
    subjects: set[Subject] | None = None,
) -> None:
    """Reconcile the affected identities under the same lock as decision writes."""
    crud_expected_device.lock_account(db, account_id=account)
    db.flush()
    rule = discovery_rule.get(db, account)
    if not rule or (not rule.enabled and not configure):
        return
    draft = DiscoveryRuleDraft.model_validate(rule, from_attributes=True)
    current = inventory(db, account, draft, subjects) if rule.enabled else {}
    query = select(Review).where(
        Review.account_id == account,
        Review.rule_id == rule.id,
        Review.state.in_(("waiting", "excluded")),
    )
    if subjects is not None:
        query = query.where(
            tuple_(Review.agent_kind, Review.kind, Review.subject).in_(subjects)
        )
    pending = set()
    for row in db.scalars(query):
        identity = row.facts["identity"]
        if configure:
            if row.state == "waiting":
                pending.add(identity)
            close(row, "superseded" if rule.enabled else "withdrawn", actor)
        elif identity in current:
            updated = current.pop(identity)
            # Later heartbeats and a second machine must not move pending
            # decisions between the groups a reviewer was shown.
            for field in ("inventory_device", "inventory_key"):
                updated.pop(field, None)
                if field in row.facts:
                    updated[field] = row.facts[field]
            row.facts = updated
        elif row.state == "waiting":
            if actor and row.kind != "agent":
                a = models.ExtensionApproval
                denied = db.scalar(
                    select(a.revision).where(
                        a.account_id == account,
                        a.agent_kind == row.agent_kind,
                        a.extension_kind == row.kind,
                        a.extension_id == row.subject,
                        a.approval_state == "unapproved",
                    )
                )
                if denied:
                    row.facts = {**row.facts, "declined_revision": denied}
            close(row, "decided" if actor else "superseded", actor)
    now = datetime.now(UTC)
    prior = select(Review).where(
        Review.account_id == account,
        Review.rule_id == rule.id,
        Review.revision == rule.revision,
        Review.state == "superseded",
    )
    if subjects is not None:
        prior = prior.where(
            tuple_(Review.agent_kind, Review.kind, Review.subject).in_(subjects)
        )
    existing = (
        {item.event_key: item for item in db.scalars(prior)}
        if current and not configure
        else {}
    )
    new_notices = []
    for key, facts in current.items():
        excluded = configure and not rule.include_backlog and key not in pending
        event_key = discovery_rule.digest(
            rule.id, rule.revision, key, facts["decision_revision"]
        )
        # A complete scan can remove a definition and a later one restore it.
        old = existing.get(event_key)
        if old is not None:
            if old.state == "superseded":
                old.state = "waiting"
                old.closed_at = None
                old.facts = facts
            continue
        row = Review(
            id=uuid4(),
            account_id=account,
            rule_id=rule.id,
            revision=rule.revision,
            event_key=event_key,
            agent_kind=facts["agent_kind"],
            kind=facts["extension_kind"],
            subject=facts["extension_id"],
            facts=facts,
            state="excluded" if excluded else "waiting",
            opened_at=now,
            opened_by=actor,
        )
        db.add(row)
        if not excluded:
            new_notices.append(models.DiscoveryNotice(review_id=row.id))
    db.flush()
    from .notification_delivery import publish as send_review

    for notice in new_notices:
        send_review(db, account, f"review:{notice.review_id}", "review")
    db.add_all(new_notices)
    db.flush()


def require_waiting(
    db: Session, account: UUID, actor: UUID, review_id: UUID, subject: Subject
) -> models.DiscoveryReview:
    """Reject stale, rerouted and cross-subject Inbox submissions."""
    from .extension_approval import PinConflictError

    row = db.scalar(
        select(Review).where(
            Review.account_id == account,
            Review.id == review_id,
            Review.state == "waiting",
        )
    )
    user = db.scalar(
        select(models.User).where(
            models.User.account_id == account, models.User.id == actor
        )
    )
    rule = discovery_rule.get(db, account)
    if (
        not row
        or not user
        or not rule
        or not rule.enabled
        or row.rule_id != rule.id
        or row.revision != rule.revision
        or (row.agent_kind, row.kind, row.subject) != subject
        or row.facts.get("evidence_only")
        or not discovery_rule.eligible(db, user)
        or not discovery_rule.eligible(db, user, "view_agents")
        or not discovery_rule.routed(db, user, rule)
    ):
        raise PinConflictError("This review changed. Refresh Inbox.")
    return row


def computer_name(db: Session, account: UUID, device: str) -> str:
    """Use a reported name, with a short local reference for unnamed computers."""
    c = models.DiscoveredAgentCandidate
    hostname = db.scalar(
        select(c.hostname)
        .where(
            c.account_id == account,
            c.workstation_fingerprint == device,
            c.hostname.is_not(None),
            c.hostname != "",
        )
        .order_by(c.last_seen_at.desc())
        .limit(1)
    )
    return hostname or f"computer {device[:8]}"


def inbox(
    db: Session,
    user: models.User,
    access: Any,
    *,
    state: str,
    search: str | None,
    since: datetime | None,
    after: tuple[Any, ...] | None = None,
    limit: int = 50,
    count: bool = False,
    clear: bool = False,
    review_id: UUID | None = None,
) -> Any:
    """Use one authorized predicate for counts, Home and stable queue cursors."""
    from .console_inbox import (
        FAR_FUTURE,
        PRIORITY,
        InboxEntry,
        _agent_label as agent_label,
        _epoch,
        _from_epoch,
    )

    r, n = Review, models.DiscoveryNotice
    rule = discovery_rule.get(db, user.account_id)
    waiting = state == "waiting"
    filters: list[Any] = []
    if access.view_agents:
        device = (r.kind == "device") & (r.recipient_id == user.id)
        if not discovery_rule.can_view_roster(db, user):
            device = device & (r.facts["reason"].as_string() != "missing")
        filters.append(device)
    if (
        rule
        and access.manage_agents
        and access.view_agents
        and discovery_rule.routed(db, user, rule)
    ):
        filters.append(r.rule_id == rule.id)
    if not filters or not user.is_active:
        return 0 if count else []
    q = (
        select(r)
        .join(n, n.review_id == r.id)
        .where(r.account_id == user.account_id, or_(*filters), r.state == state)
    )
    if review_id is not None:
        q = q.where(r.id == review_id)
    if search:
        q = q.where(
            or_(
                *(
                    column.icontains(search, autoescape=True)
                    for column in (
                        r.kind,
                        r.agent_kind,
                        r.subject,
                        r.facts["reason"].as_string(),
                    )
                )
            )
        )
    if not waiting and since:
        q = q.where(r.closed_at >= since)
    # One check at most: the join is on its unique key.
    q = q.outerjoin(checks.Row, checks.on_facts(r.account_id, r.kind, r.facts))
    if clear:
        q = q.where(checks.clear_sql())
    # Collapse before both counting and cursor pagination. A filtered search
    # or risk check still shows the individual matching versions.
    grouped = waiting and not (clear or search or review_id)
    batch = func.coalesce(r.facts["inventory_key"].as_string(), cast(r.id, Text))
    if count:
        counted = func.distinct(batch) if grouped else r.id
        return db.scalar(q.with_only_columns(func.count(counted))) or 0
    sizes: dict[UUID, int] = {}
    if grouped:
        heads = q.with_only_columns(
            r.id.label("id"),
            func.count().over(partition_by=batch).label("size"),
            func.row_number()
            .over(partition_by=batch, order_by=(checks.rank_sql(), r.id))
            .label("pos"),
        ).subquery()
        q = q.join(heads, heads.c.id == r.id).where(heads.c.pos == 1)
    prefix = "review:"
    priority = PRIORITY["discoveries"]
    ident = func.concat(prefix, cast(r.id, Text))
    placed: dict[UUID, tuple[str, datetime, datetime, int, int]] = {}
    if waiting:
        # Reviews from before these facts were stored keep their own place.
        since = func.coalesce(
            cast(r.facts["since"].as_string(), DateTime(timezone=True)), r.opened_at
        )
        rank = checks.rank_sql()
        # The same text as ``discovery_facts.ranked_group``.
        group = func.concat(
            func.coalesce(
                r.facts["group"]["key"].as_string(),
                func.substr(func.md5(cast(r.id, Text)), 1, 16),
            ),
            case((rank < 0, "n"), (rank > 0, "p"), else_=""),
            case((rank != 0, cast(func.abs(rank), Text)), else_=""),
        )
        open_rows = q.with_only_columns(
            r.id.label("id"),
            (heads.c.size if grouped else literal(1)).label("size"),
            ident.label("ident"),
            group.label("grouped"),
            since.label("since"),
            rank.label("rank"),
            func.max(since).over(partition_by=group).label("newest"),
            func.count().over(partition_by=group).label("members"),
        ).subquery()
        c = open_rows.c
        # The same text as ``discovery_facts.order_id``.
        place = func.concat(
            c.grouped,
            ":",
            func.lpad(
                cast(
                    literal(10**17, BigInteger)
                    - cast(func.extract("epoch", c.since) * 1_000_000, BigInteger),
                    Text,
                ),
                18,
                "0",
            ),
            ":",
            c.ident,
        )
        page = select(c.id, c.size, c.grouped, c.newest, c.since, c.members, c.rank)
        if after:
            # The rank is added to the deadline slot of the key.
            passed = int(after[1]) - _epoch(FAR_FUTURE)
            if after[0] > priority or (after[0] == priority and passed > 1):
                return []
            if after[0] == priority and passed >= -2:
                boundary = literal(_from_epoch(-int(after[2])))
                page = page.where(
                    or_(
                        c.rank > passed,
                        (c.rank == passed)
                        & or_(
                            c.newest < boundary,
                            (c.newest == boundary)
                            & (
                                place.collate("C") > literal(str(after[3])).collate("C")
                            ),
                        ),
                    )
                )
        page = page.order_by(c.rank, c.newest.desc(), place.collate("C")).limit(limit)
        page_rows = db.execute(page).all()
        sizes = {row.id: row.size for row in page_rows}
        placed = {
            row.id: (row.grouped, row.newest, row.since, row.members, row.rank)
            for row in page_rows
        }
        found = (
            {row.id: row for row in db.scalars(select(r).where(r.id.in_(list(placed))))}
            if placed
            else {}
        )
        listed = [found[ident_] for ident_ in placed if ident_ in found]
    else:
        if after:
            stamp = _from_epoch(-after[0])
            q = q.where(
                (r.closed_at < stamp) | ((r.closed_at == stamp) & (ident > after[1]))
            )
        listed = list(db.scalars(q.order_by(r.closed_at.desc(), r.id).limit(limit)))
    entries = []
    for row in listed:
        facts = {
            k: v
            for k, v in row.facts.items()
            if k
            not in (
                "identity",
                "inventory_key",
                "inventory_device",
                "machines",
                "declined_revision",
                "pins",
                "expected",
                "since",
            )
        }
        facts.setdefault(
            "change", discovery_facts.change_of(facts.get("effective_state"))
        )
        facts.setdefault(
            "open_versions", int(bool(facts.get("content_hash") and waiting))
        )
        title = discovery_facts.title_of(
            facts["change"],
            row.kind,
            facts.get("name") or row.subject or agent_label(row.agent_kind),
        )
        devices = int(facts.get("devices") or 0)
        detail = f"{agent_label(row.agent_kind)} · {devices} device" + (
            "" if devices == 1 else "s"
        )
        if row.kind == "device":
            title = (
                "Check device settings"
                if facts["reason"] != "missing"
                else "Check missing report"
            )
            detail = {
                "failed": "Write failed",
                "version": "Outside the release pin",
                "missing": "No complete report",
                "removed": "Settings removed",
                "stale": "Older settings",
            }[facts["reason"]]
        elif facts.get("evidence_only"):
            title = "Unidentified extension"
            detail = "Request better evidence"
        key, newest, since_at, members, place_rank = placed.get(
            row.id, (None, None, row.opened_at, 1, 0)
        )
        if key and "group" in facts:
            facts["group"] = {**facts["group"], "key": key, "count": members}
        if sizes.get(row.id, 0) > 1:
            name = computer_name(db, user.account_id, row.facts["inventory_device"])
            title = f"{agent_label(row.agent_kind)} on {name}"
            detail = f"Review {sizes[row.id]} items found on the first scan"
            facts = dict(
                agent_kind=row.agent_kind,
                extension_kind="inventory",
                inventory_count=sizes[row.id],
                computer=name,
            )
        entries.append(
            InboxEntry(
                id=prefix + str(row.id),
                kind="discoveries",
                priority=priority,
                deadline=None,
                requested=since_at,
                group=key,
                group_since=newest,
                rank=place_rank,
                decided_at=row.closed_at,
                state=state,
                revision=discovery_rule.digest(row.event_key, facts),
                eligible=waiting,
                title=title,
                detail=detail,
                evidence=dict(
                    **facts, review_id=str(row.id), rule_revision=row.revision
                ),
            )
        )
    extensions = [
        entry.evidence
        for entry in entries
        if entry.evidence.get("extension_kind")
        not in (None, "agent", "device", "inventory")
    ]
    discovery_facts.add_text(db, user.account_id, extensions)
    checks.crud_extension_risk_check.add_checks(db, user.account_id, extensions)
    return entries


def notice_facts(
    db: Session, account: UUID, items: set[str]
) -> tuple[list[str], list[str], int]:
    """Describe only the live subjects covered by this delivery."""
    kinds: list[str] = []
    devices: set[str] = set()
    routed = {UUID(item[7:]) for item in items if item.startswith("review:")}
    held = 0
    if routed:
        blocked = {row.id for row in discovery_rule.refusals(db, account)}
        for row in db.scalars(
            select(Review).where(
                Review.account_id == account,
                Review.state == "waiting",
                Review.id.in_(routed),
            )
        ):
            kinds.append(row.kind)
            held += int(row.id in blocked)
            if device := row.facts.get("inventory_device"):
                devices.add(device)
            else:
                devices.update(row.facts.get("machines", []))
    keys = [
        tuple(item.split(":", 3)[1:]) for item in items if item.startswith("discovery:")
    ]
    if keys:
        d = models.DiscoveredExtension
        live = set()
        for device, agent, kind, name in db.execute(
            select(
                d.workstation_fingerprint,
                d.agent_kind,
                d.extension_kind,
                d.extension_id,
            )
            .outerjoin(models.ExtensionApproval, approval_join())
            .where(
                d.account_id == account,
                d.present,
                tuple_(d.agent_kind, d.extension_kind, d.extension_id).in_(keys),
                needs_decision_sql(account, effective_state_sql(), inbox_only=True),
            )
            .distinct()
        ):
            devices.add(device)
            live.add((agent, kind, name))
        kinds.extend(key[1] for key in live)
    names = [computer_name(db, account, device) for device in sorted(devices)[:3]]
    if len(devices) > 3:
        names.append(f"{len(devices) - 3} other computers")
    return kinds, names, held
