"""Append-only device receipts; callers own transactions."""

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, literal, select, tuple_
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import extension_policy_delivery as deliveries
from preloop.models.crud.expected_device import crud_expected_device

#: Upper bound on one page of receipts.
MAX_PAGE = 200


LOCKED = (
    r"(^|[^a-z])(locked|needs administrator|permission denied|read.only|"
    r"access is denied)($|[^a-z])"
)


def snapshot_match() -> Any:
    """Bind the latest delivery to the same account, device, outcome and bytes."""
    r, d = models.ExtensionReceipt, models.ExtensionPolicyDelivery
    return and_(
        r.id == d.receipt_id,
        r.account_id == d.account_id,
        r.workstation_fingerprint == d.workstation_fingerprint,
        r.agent_kind == d.agent_kind,
        r.platform == d.platform,
        r.result == d.state,
        r.policy_revision_hash.is_not_distinct_from(d.policy_revision_hash),
        r.received_at == d.reported_at,
    )


def runner_match() -> Any:
    """Require the runner principal to belong to the same tenant and workstation."""
    r, runner = models.ExtensionReceipt, models.FlowRunner
    return and_(
        r.source == "runner",
        select(runner.id)
        .where(
            runner.id == r.runner_id,
            runner.account_id == r.account_id,
            runner.workstation_fingerprint == r.workstation_fingerprint,
        )
        .exists(),
    )


def safe_reason(reason: str | None) -> str | None:
    """Retain a repair category without copying paths or device error text."""
    if not reason:
        return None
    return "locked" if re.search(LOCKED, reason, re.IGNORECASE) else "unavailable"


def append(
    db: Session,
    *,
    account_id: UUID,
    agent_kind: str,
    workstation_fingerprint: str,
    source: str,
    platform: str,
    result: str,
    policy_revision_hash: str | None,
    reason: str | None,
    target_path: str | None,
    observed_at: datetime | None,
    runner_id: UUID | None = None,
    reported_by_user_id: UUID | None = None,
    event_id: UUID | None = None,
) -> tuple[models.ExtensionReceipt, bool]:
    """Keep one report and move the latest snapshot only forward in time.

    The device's own clock is never trusted past the server clock: a future
    ``observed_at`` is clamped to the time of receipt. A report observed
    before the newest kept receipt is stored but leaves the snapshot alone,
    so a delayed reply cannot overwrite a newer result.

    Args:
        db: Session.
        account_id: Account the caller was authenticated for.
        agent_kind: Agent whose overlay was written.
        workstation_fingerprint: Device the report is about.
        source: ``runner`` for the device's own credential, ``manual`` for an
            administrator's assertion.
        platform: Operating system of the device.
        result: ``delivered``, ``not_delivered`` or ``removed``.
        policy_revision_hash: Hash of the overlay written, when any.
        reason: Why delivery failed, when it did.
        target_path: Where the device wrote or tried to write.
        observed_at: When the device applied the overlay, when it said so.
        runner_id: Authenticated runner, for ``runner`` receipts.
        reported_by_user_id: Administrator, for ``manual`` receipts.
        event_id: Optional stable id for a reporter's retry.

    Returns:
        The stored receipt and whether it advanced the snapshot in this call.

    Raises:
        ValueError: A retry changed the report or lacks a dated source.
    """
    # Serialize with the discovery writers, including the first report for
    # a device where there is no snapshot row to lock yet.
    crud_expected_device.lock_account(db, account_id=account_id)
    received = datetime.now(UTC)
    observed = min(observed_at or received, received)
    model = models.ExtensionReceipt
    # Keep one append-only history. The event key points to the same receipt
    # and binds the complete report without retaining a second copy of it.
    if event_id is not None:
        reporter = runner_id if source == "runner" else reported_by_user_id
        if reporter is None or observed_at is None:
            raise ValueError("Event ID requires a reporter and observation time.")
        key = models.DiscoveryReceipt
        identity = dict(
            account_id=account_id,
            workstation_fingerprint=workstation_fingerprint,
            source_ref=reporter,
            event_id=event_id,
        )
        digest = hashlib.sha256(
            json.dumps(
                [
                    source,
                    agent_kind,
                    platform,
                    result,
                    policy_revision_hash,
                    reason,
                    target_path,
                    observed_at.astimezone(UTC).isoformat(),
                ]
            ).encode()
        ).hexdigest()
        prior = db.scalar(select(key).filter_by(**identity))
        if prior is not None:
            original = db.scalar(
                select(model).where(
                    model.id == prior.id,
                    model.account_id == account_id,
                    model.agent_kind == agent_kind,
                    model.workstation_fingerprint == workstation_fingerprint,
                )
            )
            if prior.digest != digest or original is None:
                raise ValueError("This event already has a different receipt.")
            return original, False
    snapshot = deliveries.latest(
        db,
        account_id=account_id,
        agent_kind=agent_kind,
        workstation_fingerprint=workstation_fingerprint,
    )
    newest = None
    if snapshot is not None:
        # A writer from before receipt history has only the server timestamp.
        # Keep that snapshot until a newer observation arrives.
        newest = (
            db.scalar(
                select(model.observed_at).where(
                    model.id == snapshot.receipt_id,
                    model.account_id == account_id,
                    model.agent_kind == agent_kind,
                    model.workstation_fingerprint == workstation_fingerprint,
                    model.received_at == snapshot.reported_at,
                )
            )
            or snapshot.reported_at
        )
    row = model(
        account_id=account_id,
        agent_kind=agent_kind,
        workstation_fingerprint=workstation_fingerprint,
        source=source,
        runner_id=runner_id,
        reported_by_user_id=reported_by_user_id,
        platform=platform,
        result=result,
        policy_revision_hash=policy_revision_hash,
        reason=safe_reason(reason),
        observed_at=observed,
        received_at=received,
    )
    db.add(row)
    db.flush()
    if event_id is not None:
        db.add(key(id=row.id, digest=digest, **identity))
        db.flush()
    latest = (
        newest is None or observed > newest or (event_id is None and observed == newest)
    )
    if latest:
        deliveries.record(
            db,
            account_id=account_id,
            agent_kind=agent_kind,
            workstation_fingerprint=workstation_fingerprint,
            platform=platform,
            state=result,
            policy_revision_hash=policy_revision_hash,
            reason=reason,
            target_path=target_path,
            reported_at=received,
            receipt_id=row.id,
        )
    return row, latest


def count(
    db: Session,
    *,
    account_id: UUID,
    agent_kind: str,
    workstation_fingerprint: str | None = None,
) -> int:
    """Count receipts in scope, independent of any loaded page."""
    model = models.ExtensionReceipt
    query = select(func.count(model.id)).where(
        model.account_id == account_id, model.agent_kind == agent_kind
    )
    if workstation_fingerprint is not None:
        query = query.where(model.workstation_fingerprint == workstation_fingerprint)
    return int(db.scalar(query) or 0)


def page(
    db: Session,
    *,
    account_id: UUID,
    agent_kind: str,
    workstation_fingerprint: str | None = None,
    before: tuple[datetime, UUID] | None = None,
    limit: int = 50,
) -> list[models.ExtensionReceipt]:
    """Return receipts newest first, after an optional keyset cursor.

    Args:
        db: Session.
        account_id: Account the reader belongs to; no other account is read.
        agent_kind: Agent kind.
        workstation_fingerprint: Narrow to one device.
        before: ``(observed_at, id)`` of the last row already shown.
        limit: Page size, capped at ``MAX_PAGE``.

    Returns:
        Up to ``limit + 1`` rows; the extra row signals another page.
    """
    model = models.ExtensionReceipt
    query = select(model).where(
        model.account_id == account_id, model.agent_kind == agent_kind
    )
    if workstation_fingerprint is not None:
        query = query.where(model.workstation_fingerprint == workstation_fingerprint)
    if before is not None:
        at, ident = before
        query = query.where(
            tuple_(model.observed_at, model.id) < tuple_(literal(at), literal(ident))
        )
    limit = max(1, min(limit, MAX_PAGE))
    return list(
        db.scalars(
            query.order_by(model.observed_at.desc(), model.id.desc()).limit(limit + 1)
        )
    )
