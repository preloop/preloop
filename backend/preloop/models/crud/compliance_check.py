"""Account-scoped evidence reads, historical checks and revisioned finding decisions."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Query, Session

from preloop.models import models
from preloop.models.crud import crud_expected_device, extension_policy_delivery

Check = models.ComplianceCheck
Finding = models.GovernanceFinding


def rules(db: Session, account_id: UUID) -> dict[str, int]:
    """Always offer reporting freshness, plus each assigned enforcement policy."""
    model = models.ExtensionEnforcementPolicy
    return {
        "Device reporting": 1,
        **{
            row.agent_kind: row.revision
            for row in db.scalars(select(model).where(model.account_id == account_id))
        },
    }


def take_snapshot(
    db: Session,
    user: models.User,
    selected: dict[str, int],
    enabled: bool,
    now: datetime,
    current: set[str] | None = None,
) -> Check:
    """Freeze the roster and observations. Silent devices remain eligible."""
    account = user.account_id
    crud_expected_device.lock_account(db, account_id=account)
    assigned = rules(db, account)
    if any(assigned.get(key) != value for key, value in selected.items()):
        raise ValueError("Review the change again.")
    expected = {
        d.device_ref_hash: d.last_reported_at
        for d in crud_expected_device.list_for_account(db, account_id=account)
    }
    device = models.DiscoveryDevice
    seen = {
        d.workstation_fingerprint: d.reported_at
        for d in db.scalars(select(device).where(device.account_id == account))
    }
    population = expected or seen
    cutoff = now - timedelta(days=7)

    def recent(stamp: datetime | None) -> bool:
        """Future, absent or stale observations cannot pass."""
        return bool(enabled and stamp and cutoff <= stamp <= now)

    stamps = {
        key: max((s for s in (stamp, seen.get(key)) if s), default=None)
        for key, stamp in population.items()
    }
    controls = []
    for key, revision in selected.items():
        gaps = []
        last = None
        policy = key != "Device reporting"
        if policy:
            config = db.scalar(
                select(models.ExtensionEnforcementPolicy).filter_by(
                    account_id=account, agent_kind=key
                )
            )
            deliveries = {
                r.workstation_fingerprint: r
                for r in extension_policy_delivery.list_for_account(
                    db, account_id=account, agent_kind=key
                )
            }
        for fingerprint, stamp in stamps.items():
            reason = None
            if not recent(stamp):
                reason = "No recent report" if enabled else "Collection off"
            elif policy:
                receipt = deliveries.get(fingerprint)
                if (
                    not receipt
                    or not recent(receipt.reported_at)
                    or not config
                    or receipt.reported_at < config.updated_at
                ):
                    reason = "No current policy receipt"
                elif (
                    receipt.state != "delivered"
                    or not current
                    or fingerprint not in current
                ):
                    reason = "Policy delivery unconfirmed"
                else:
                    stamp = receipt.reported_at
            if stamp and (not last or stamp > last):
                last = stamp
            if reason:
                gaps.append(
                    {
                        "id": fingerprint,
                        "reason": reason,
                        "observed": stamp.isoformat() if stamp else None,
                    }
                )
        controls.append(
            {
                "id": key,
                "revision": revision,
                "eligible": len(stamps),
                "reporting": len(stamps) - len(gaps),
                "gaps": gaps,
                "result": "Unknown"
                if not enabled or not stamps
                else "Needs review"
                if gaps
                else "Passed",
                "observed": last.isoformat() if last else None,
            }
        )
    row = Check(
        account_id=account,
        owner_id=user.id,
        snapshot={
            "checked_at": now.isoformat(),
            "collection": enabled,
            "eligible": len(stamps),
            "reporting": sum(map(recent, stamps.values())),
            "population": "Expected devices" if expected else "Observed devices",
            "excluded": len(seen.keys() - population.keys()),
            "controls": controls,
        },
    )
    db.add(row)
    db.commit()
    return row


def checks(
    db: Session,
    account_id: UUID,
    check_id: UUID | None = None,
    offset: int = 0,
    limit: int = 1,
) -> list[Check]:
    """Read an immutable check or a page of history in this account."""
    query = select(Check).where(Check.account_id == account_id)
    if check_id:
        query = query.where(Check.id == check_id)
    return list(
        db.scalars(
            query.order_by(Check.created_at.desc(), Check.id.desc())
            .offset(offset)
            .limit(limit)
        )
    )


def revision(row: Finding) -> str:
    """Include decisions by earlier plugin clients in the concurrency check."""
    return sha256(
        str(
            (
                row.id,
                row.updated_at,
                row.dismissed_at,
                row.run_id,
                len(row.decision_history or []),
            )
        ).encode()
    ).hexdigest()


def finding_weeks(
    db: Session, account_id: UUID, ids: list[UUID]
) -> dict[UUID, datetime]:
    """Resolve the actual review window even for an older finding deep link."""
    run = models.GovernanceReviewRun
    return dict(
        db.execute(
            select(run.id, run.window_start).where(
                run.account_id == account_id, run.id.in_(ids)
            )
        ).all()
    )


def finding_query(
    db: Session,
    account_id: UUID,
    kinds: list[str],
    own: UUID | None,
    filters: dict[str, Any],
) -> Query[Finding]:
    """Apply the visibility predicate before all counts, searches and details."""
    # Spend exceptions are also recorded as anomalies. Filter before search
    # so their titles cannot be inferred through the matched count.
    financial = or_(
        Finding.kind == "inefficiency",
        and_(
            Finding.kind == "anomaly",
            Finding.category.in_(
                ("spend_outlier", "missing_price", "price_gap", "unpriced_requests")
            ),
        ),
    )
    query = db.query(Finding).filter(Finding.account_id == account_id)
    if "violation" not in kinds:
        query = query.filter(financial)
    elif "inefficiency" not in kinds:
        query = query.filter(~financial)
    if own:
        query = query.filter(Finding.user_id == own)
    for key in ("run_id", "kind", "severity", "user_id", "category"):
        if filters.get(key):
            query = query.filter(getattr(Finding, key) == filters[key])
    if filters.get("q"):
        query = query.filter(
            or_(
                Finding.title.icontains(filters["q"], autoescape=True),
                Finding.category.icontains(filters["q"], autoescape=True),
            )
        )
    if state := filters.get("state"):
        reviewed = (
            func.coalesce(Finding.decision_history[-1]["decision"].astext, "")
            == "acknowledge"
        )
        if state == "dismissed":
            query = query.filter(Finding.dismissed_at.isnot(None))
        else:
            query = query.filter(
                Finding.dismissed_at.is_(None),
                reviewed if state == "reviewed" else ~reviewed,
            )
    return query


def finding_owners(
    db: Session,
    account_id: UUID,
    kinds: list[str],
    own: UUID | None,
    after: UUID | None,
    limit: int,
) -> list[UUID]:
    """Page distinct owners across all findings visible to this reader."""
    query = finding_query(db, account_id, kinds, own, {}).filter(
        Finding.user_id.isnot(None)
    )
    if after:
        query = query.filter(Finding.user_id > after)
    return [
        row[0]
        for row in query.with_entities(Finding.user_id)
        .distinct()
        .order_by(Finding.user_id)
        .limit(limit)
    ]


def price_targets(
    db: Session, account_id: UUID, evidence: list[dict[str, Any]], own: UUID | None
) -> dict[str, UUID]:
    """Resolve visible usage and explicit price targets only to account models."""
    candidates: dict[str, UUID] = {}
    usage_ids: list[UUID] = []
    for item in evidence:
        try:
            if item.get("ai_model_id"):
                key = str(item["ai_model_id"])
                candidates[key] = UUID(key)
            elif item.get("api_usage_id"):
                usage_ids.append(UUID(str(item["api_usage_id"])))
        except ValueError:
            continue
    if usage_ids:
        usage = models.ApiUsage
        query = select(usage.id, usage.ai_model_id).where(
            usage.id.in_(usage_ids), usage.account_id == account_id
        )
        if own is not None:
            query = query.where(usage.user_id == own)
        for usage_id, model_id in db.execute(query):
            if model_id:
                candidates[str(usage_id)] = model_id
    if not candidates:
        return {}
    model = models.AIModel
    visible = set(
        db.scalars(
            select(model.id).where(
                model.account_id == account_id, model.id.in_(candidates.values())
            )
        )
    )
    return {key: value for key, value in candidates.items() if value in visible}


def finding_page(
    db: Session,
    account_id: UUID,
    kinds: list[str],
    own: UUID | None,
    filters: dict[str, Any],
    offset: int,
    limit: int,
) -> list[Finding]:
    """Page findings with a deterministic id tie-breaker."""
    query = finding_query(db, account_id, kinds, own, filters)
    order = {
        "title": Finding.title,
        "severity": Finding.severity,
        "oldest": Finding.created_at,
    }.get(filters.get("sort", ""), Finding.created_at.desc())
    return query.order_by(order, Finding.id).offset(offset).limit(limit).all()


def finding_counts(
    db: Session,
    account_id: UUID,
    kinds: list[str],
    own: UUID | None,
    filters: dict[str, Any],
) -> dict[str, int]:
    """Count only rows visible to this reader."""
    return {
        "total": finding_query(db, account_id, kinds, own, {}).count(),
        "matched": finding_query(db, account_id, kinds, own, filters).count(),
    }


def finding(
    db: Session,
    account_id: UUID,
    kinds: list[str],
    own: UUID | None,
    finding_id: UUID,
    lock: bool = False,
) -> Finding | None:
    """Serialize a decision against the latest committed plugin row."""
    query = finding_query(db, account_id, kinds, own, {}).filter(
        Finding.id == finding_id
    )
    if lock:
        query = query.with_for_update().populate_existing()
    return query.first()


def decide(
    db: Session,
    row: Finding,
    user: models.User,
    expected: str,
    decision: str,
    reason: str,
) -> None:
    """Append a receipt and update the dismissal fields read by the plugin."""
    dismissed = row.dismissed_at is not None
    reviewed = bool(
        row.decision_history and row.decision_history[-1]["decision"] == "acknowledge"
    )
    if (
        revision(row) != expected
        or dismissed != (decision == "restore")
        or (decision == "reopen" and not reviewed)
        or (decision == "acknowledge" and reviewed)
    ):
        raise ValueError("Review the change again.")
    now = datetime.now(UTC)
    row.decision_history = [
        *(row.decision_history or []),
        {
            "at": now.isoformat(),
            "reviewer": str(user.id),
            "decision": decision,
            "reason": reason,
        },
    ]
    row.dismissed_at = now if decision == "dismiss" else None
    row.dismissed_by_id = user.id if decision == "dismiss" else None
    row.dismissed_reason = reason if decision == "dismiss" else None
    db.commit()
