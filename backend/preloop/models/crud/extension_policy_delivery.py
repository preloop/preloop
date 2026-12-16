"""Tenant-scoped per-device overlay delivery reports; callers own transactions."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import func, select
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
    source_ref: UUID | None = None,
    runner: bool = False,
    event_id: UUID | None = None,
    observed_at: datetime | None = None,
    current: str | None = None,
    revision: int | None = None,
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
        source_ref: Authenticated reporter id, when available.
        runner: Whether the reporter is bound to this device.
        event_id: Stable id for replay detection from newer reporters.
        observed_at: Reported event time for out-of-order detection.
        current: Current rendered hash when verifying a repair.
        revision: Account policy revision for that render.

    Returns:
        The stored row.
    """
    from . import device_evidence
    from .expected_device import crud_expected_device

    crud_expected_device.lock_account(db, account_id=account_id)
    model = models.ExtensionPolicyDelivery
    row = db.scalar(
        select(model).where(
            model.account_id == account_id,
            model.agent_kind == agent_kind,
            model.workstation_fingerprint == workstation_fingerprint,
        )
    )
    received = datetime.now(UTC)
    if source_ref:
        event = models.DiscoveryReceipt
        stream = select(event).where(
            event.account_id == account_id,
            event.workstation_fingerprint == workstation_fingerprint,
        )
        prior = (
            db.scalar(
                stream.where(event.source_ref == source_ref, event.event_id == event_id)
            )
            if event_id
            else None
        )
        if prior:
            if row is None or (
                prior.runner,
                prior.observed_at,
                prior.platform,
                prior.state,
                prior.policy_hash,
            ) != (runner, observed_at, platform, state, policy_revision_hash):
                raise ValueError("This event already has a different receipt.")
            return row
        last = (
            db.scalar(
                stream.order_by(
                    func.coalesce(event.observed_at, event.received_at).desc()
                ).limit(1)
            )
            if observed_at
            else None
        )
        db.add(
            event(
                account_id=account_id,
                workstation_fingerprint=workstation_fingerprint,
                runner=runner,
                source_ref=source_ref,
                event_id=event_id or uuid4(),
                observed_at=observed_at,
                received_at=received,
                platform=platform,
                state=state,
                policy_hash=policy_revision_hash,
            )
        )
        if (
            row
            and observed_at
            and observed_at
            <= ((last.observed_at or last.received_at) if last else row.reported_at)
        ):
            db.flush()
            return row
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
    row.reported_at = received
    db.flush()
    device_evidence.received(
        db,
        account_id,
        workstation_fingerprint,
        receipt=row,
        observed_at=observed_at,
        current=current,
        revision=revision,
    )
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
