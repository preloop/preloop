"""Recheck one authorized device and assign only an outstanding repair."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name, named_users
from preloop.models import models
from preloop.models.crud import (
    crud_claude_org_device,
    crud_discovery_device,
    discovery_progress,
    discovery_review,
    discovery_rule,
    extension_receipt,
)
from preloop.schemas.discovery_rule import Assignment


def _open(db: Session, account: UUID, device: str) -> list[models.DiscoveryReview]:
    """Look up unresolved assignments for the exact account fingerprint."""
    r = models.DiscoveryReview
    return list(
        db.scalars(
            select(r).where(
                r.account_id == account,
                r.kind == "device",
                r.subject == device,
                r.state == "waiting",
            )
        )
    )


def has_repair(db: Session, account: UUID, device: str) -> bool:
    """Only re-render settings when there is a pending delivery to verify."""
    return any(
        row.facts["reason"] in ("failed", "removed", "stale")
        for row in _open(db, account, device)
    )


def _recipients(
    db: Session, user: models.User, device: str, *, missing: bool
) -> list[dict[str, Any]]:
    """Use linked agent owners only. Reporters and seat names do not prove ownership."""
    a, c, u = models.ManagedAgent, models.DiscoveredAgentCandidate, models.User
    owners = set(
        db.scalars(
            select(a.owner_user_id)
            .join(c, a.id == c.managed_agent_id)
            .where(
                a.account_id == user.account_id,
                c.account_id == user.account_id,
                c.workstation_fingerprint == device,
                c.status != "ignored",
            )
        )
    )
    primary = db.scalar(
        select(models.Account.primary_user_id).where(
            models.Account.id == user.account_id
        )
    )
    visible = discovery_rule.eligible(db, user, "view_users")
    ids = owners | {primary, user.id} if visible else {user.id}
    result = []
    for person in db.scalars(
        named_users([user.account_id])
        .where(u.account_id == user.account_id, u.is_active, u.id.in_(ids))
        .order_by(u.id)
    ):
        if missing and not discovery_rule.eligible(db, person, "view_device_fleet"):
            continue
        owner = person.id in owners
        if not discovery_rule.eligible(db, person, "view_agents") or not (
            owner or discovery_rule.eligible(db, person, "manage_account")
        ):
            continue
        result.append(
            dict(
                id=str(person.id),
                name="You" if person.id == user.id else member_name(person),
                role="Owner" if owner else "Account admin",
            )
        )
    return result


def read(
    db: Session,
    user: models.User,
    device: str,
    *,
    hashes: dict[str, str],
    revision: int,
    manage: bool,
    roster: bool,
) -> dict[str, Any]:
    """Return settings, fresh inventory and unmatched runtime as separate facts."""
    account = user.account_id
    blocked = (
        crud_claude_org_device.verified_block_fingerprints(db, account_id=account)
        if hashes
        else set()
    )
    device_row = discovery_progress.device_facts(
        db, user, device, roster=roster, hashes=hashes, blocked=blocked
    )
    if not device_row and not crud_discovery_device.known(
        db, account_id=account, fingerprint=device
    ):
        raise LookupError("Device not found")
    missing = bool(
        device_row
        and device_row.expected
        and device_row.state not in discovery_progress.REPORTING
    )
    d = models.ExtensionPolicyDelivery
    receipt = db.scalar(
        select(d)
        .where(
            d.account_id == account,
            d.workstation_fingerprint == device,
            d.agent_kind == "claude_code",
        )
        .execution_options(populate_existing=True)
    )
    event = models.ExtensionReceipt
    receipts = list(
        db.scalars(
            select(event)
            .where(
                event.account_id == account,
                event.workstation_fingerprint == device,
                event.agent_kind == "claude_code",
            )
            .order_by(event.received_at.desc(), event.id)
            .limit(5)
        )
    )
    status = "unverified"
    wanted = None
    gaps = ["missing"] if missing else []
    if receipt:
        wanted = hashes.get(receipt.platform)
        if receipt.state == "not_delivered":
            status = "failed"
        elif receipt.state == "removed":
            status = "removed"
        elif device_row and device_row.settings in ("current", "stale"):
            status = device_row.settings
        if status == "failed" or (wanted and status in ("removed", "stale")):
            gaps.append(status)
    a, c = models.AgentApproval, models.DiscoveredAgentCandidate
    pins = {
        kind: dict(release=release, revision=rev)
        for kind, release, rev in db.execute(
            select(a.agent_kind, a.exact_version, a.revision)
            .join(c, (c.agent_kind == a.agent_kind) & (c.account_id == a.account_id))
            .where(
                a.account_id == account,
                c.workstation_fingerprint == device,
                c.status != "ignored",
                a.exact_version.is_not(None),
                a.exact_version.is_distinct_from(c.agent_version),
            )
            .distinct()
            .order_by(a.agent_kind)
        )
    }
    mismatches = list(pins)
    if mismatches:
        gaps.append("version")
    open_rows = _open(db, account, device)
    if (
        any(row.facts["reason"] == "missing" for row in open_rows)
        and roster
        and not missing
    ):
        gaps.append("missing")
    if not roster:
        open_rows = [row for row in open_rows if row.facts["reason"] != "missing"]
    people = (
        _recipients(db, user, device, missing="missing" in gaps)
        if manage and (gaps or open_rows)
        else []
    )
    history = [
        dict(
            platform=row.platform,
            state=row.result,
            received_at=row.received_at,
            observed_at=row.observed_at if row.observed_at != row.received_at else None,
            source="Runner" if row.source == "runner" else "Administrator",
            current_report=bool(receipt and receipt.receipt_id == row.id),
            matches=bool(
                row.result == "delivered"
                and row.policy_revision_hash
                and row.policy_revision_hash == hashes.get(row.platform)
            ),
        )
        for row in receipts
    ]
    facts = dict(
        history=history,
        pins=pins,
        label=device_row.label if device_row else None,
        verified=bool(device_row and device_row.settings == "current"),
        receipt_source=device_row.receipt_source if device_row else None,
        inventory_state=device_row.state if device_row else "unverified",
        fingerprint=device,
        revision=revision,
        status=status,
        platform=receipt.platform if receipt else None,
        expected=wanted,
        received=receipt.policy_revision_hash if receipt else None,
        reported_at=receipt.reported_at if receipt else None,
        observed_at=device_row.observed_at if device_row else None,
        received_at=device_row.received_at if device_row else None,
        completeness=device_row.completeness if device_row else None,
        complete_at=device_row.complete_at if device_row else None,
        runtime=None,
        gaps=gaps,
        mismatches=mismatches,
        recipients=people,
    )
    assignments = (
        [
            dict(
                id=str(row.id),
                reason=row.facts["reason"],
                recipient_id=str(row.recipient_id) if row.recipient_id else None,
            )
            for row in open_rows
        ]
        if manage
        else []
    )
    return dict(
        **facts,
        token=discovery_rule.digest(account, user.id, facts),
        assignments=assignments,
    )


def assign(
    db: Session, user: models.User, payload: Assignment, facts: dict[str, Any]
) -> models.DiscoveryReview:
    """Assign under the account lock after a fresh server-side preview."""
    device = facts["fingerprint"]
    reason = payload.reason
    if facts["token"] != payload.token or (
        not payload.withdraw
        and (
            reason not in facts["gaps"]
            or str(payload.recipient_id) not in {p["id"] for p in facts["recipients"]}
        )
    ):
        raise ValueError("This repair or recipient changed. Check evidence again.")
    for row in _open(db, user.account_id, device):
        if row.facts["reason"] != reason:
            continue
        if payload.withdraw:
            if (
                payload.assignment_id != row.id
                or payload.recipient_id != row.recipient_id
                or not any(a["id"] == str(row.id) for a in facts["assignments"])
            ):
                raise ValueError("Check the outstanding assignment")
            discovery_review.close(row, "withdrawn", user.id)
            return row
        if (
            row.recipient_id != payload.recipient_id
            or row.revision != facts["revision"]
            or row.facts["expected"] != facts["expected"]
            or row.facts["pins"] != facts["pins"]
        ):
            raise ValueError("Already assigned. Check the recipient.")
        return row
    if payload.withdraw:
        raise ValueError("This assignment changed.")
    ident = uuid4()
    row = models.DiscoveryReview(
        id=ident,
        account_id=user.account_id,
        revision=facts["revision"],
        event_key=discovery_rule.digest(user.account_id, device, ident),
        agent_kind="claude_code",
        kind="device",
        subject=device,
        state="waiting",
        opened_at=datetime.now(UTC),
        opened_by=user.id,
        recipient_id=payload.recipient_id,
        facts=dict(
            extension_kind="device",
            agent_kind="claude_code",
            fingerprint=device,
            reason=reason,
            expected=facts["expected"],
            platform=facts["platform"],
            devices=1,
            pins=facts["pins"],
        ),
    )
    db.add(row)
    discovery_review.publish(db, row)
    return row


def received(
    db: Session,
    account: UUID,
    device: str,
    *,
    receipt: models.ExtensionPolicyDelivery | None = None,
    revision: int | None = None,
    current: str | None = None,
    observation: models.DiscoveryObservation | None = None,
) -> None:
    """Keep assignment open on stale, unrelated, partial or failed responses."""
    applied_at = None
    if receipt and receipt.receipt_id:
        r, d = models.ExtensionReceipt, models.ExtensionPolicyDelivery
        applied_at = db.scalar(
            select(r.observed_at)
            .join(d, extension_receipt.snapshot_match())
            .where(
                r.id == receipt.receipt_id,
                r.account_id == account,
                r.workstation_fingerprint == device,
                r.result == "delivered",
                r.policy_revision_hash == current,
                extension_receipt.runner_match(),
            )
        )
    for row in _open(db, account, device):
        reason = row.facts["reason"]
        if (
            receipt
            and reason in ("failed", "removed", "stale")
            and receipt.account_id == account
            and receipt.workstation_fingerprint == device
            and receipt.agent_kind == row.agent_kind
            and receipt.platform == row.facts["platform"]
            and receipt.state == "delivered"
            and revision == row.revision
            and current
            and receipt.policy_revision_hash == row.facts["expected"] == current
            and applied_at is not None
            and applied_at > row.opened_at
        ):
            discovery_review.close(row, "decided")
        if (
            not observation
            or observation.account_id != account
            or observation.workstation_fingerprint != device
            or observation.evidence.get("completeness") != "complete"
            or min(observation.ended_at, observation.received_at) <= row.opened_at
        ):
            continue
        if reason == "missing":
            discovery_review.close(row, "decided")
        elif reason == "version":
            pins = row.facts["pins"]
            a = models.AgentApproval
            releases = {
                p.agent_kind: dict(release=p.exact_version, revision=p.revision)
                for p in db.scalars(
                    select(a).where(a.account_id == account, a.agent_kind.in_(pins))
                )
            }
            apps = observation.evidence.get("applications", [])
            if (
                pins
                and pins == releases
                and all(
                    {
                        app.get("app_version")
                        for app in apps
                        if app.get("agent_kind") == kind
                        and app.get("config_scope") != "managed_config"
                    }
                    == {pin["release"]}
                    for kind, pin in pins.items()
                )
            ):
                discovery_review.close(row, "decided")
