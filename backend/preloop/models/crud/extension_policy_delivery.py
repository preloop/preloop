"""Tenant-scoped per-device overlay delivery reports; callers own transactions."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models


def record(
    db: Session,
    *,
    account_id: UUID,
    agent_kind: str,
    workstation_fingerprint: str,
    platform: str,
    state: str,
    policy_revision_hash: str | None,
    reason: str | None,
    target_path: str | None,
    reported_at: datetime | None = None,
    receipt_id: UUID | None = None,
) -> models.ExtensionPolicyDelivery:
    """Replace the device's latest delivery report.

    Args:
        db: Session.
        account_id: Reporting account.
        agent_kind: Agent whose overlay was written.
        workstation_fingerprint: Device identity used by discovery.
        platform: Operating system of the device.
        state: ``delivered``, ``not_delivered`` or ``removed``.
        policy_revision_hash: Hash of the bytes written, when any.
        reason: Why delivery failed, when it did.
        target_path: Where the device wrote or tried to write.
        reported_at: Server time shared with the receipt for this snapshot.
        receipt_id: Exact report that advanced the snapshot, when recorded.

    Returns:
        The stored row.
    """
    model = models.ExtensionPolicyDelivery
    row = db.scalar(
        select(model).where(
            model.account_id == account_id,
            model.agent_kind == agent_kind,
            model.workstation_fingerprint == workstation_fingerprint,
        )
    )
    if row is None:
        row = model(
            account_id=account_id,
            agent_kind=agent_kind,
            workstation_fingerprint=workstation_fingerprint,
        )
        db.add(row)
    row.platform = platform
    row.state = state
    row.policy_revision_hash = policy_revision_hash
    row.reason = reason
    row.target_path = target_path
    row.reported_at = reported_at or datetime.now(UTC)
    row.receipt_id = receipt_id
    db.flush()
    return row


def latest(
    db: Session, *, account_id: UUID, agent_kind: str, workstation_fingerprint: str
) -> models.ExtensionPolicyDelivery | None:
    """Return one device's latest delivery snapshot, when it has one."""
    model = models.ExtensionPolicyDelivery
    return db.scalar(
        select(model).where(
            model.account_id == account_id,
            model.agent_kind == agent_kind,
            model.workstation_fingerprint == workstation_fingerprint,
        )
    )


def list_for_account(
    db: Session, *, account_id: UUID, agent_kind: str
) -> list[models.ExtensionPolicyDelivery]:
    """Return every device's latest report for one agent kind."""
    model = models.ExtensionPolicyDelivery
    return list(
        db.scalars(
            select(model)
            .where(model.account_id == account_id, model.agent_kind == agent_kind)
            .order_by(model.reported_at.desc())
        )
    )


def devices_with_extension(
    db: Session,
    *,
    account_id: UUID,
    agent_kind: str,
    extension_kind: str,
    extension_id: str,
) -> set[str]:
    """Return fingerprints of devices where the extension is currently present."""
    model = models.DiscoveredExtension
    return set(
        db.scalars(
            select(model.workstation_fingerprint)
            .where(
                model.account_id == account_id,
                model.agent_kind == agent_kind,
                model.extension_kind == extension_kind,
                model.extension_id == extension_id,
                model.present.is_(True),
            )
            .distinct()
        )
    )


def devices_with_agent(db: Session, *, account_id: UUID, agent_kind: str) -> set[str]:
    """Return fingerprints of devices that reported any extension for the agent."""
    model = models.DiscoveredExtension
    return set(
        db.scalars(
            select(model.workstation_fingerprint)
            .where(
                model.account_id == account_id,
                model.agent_kind == agent_kind,
                model.present.is_(True),
            )
            .distinct()
        )
    )
