"""Idempotent receipts for Fix and run again.

One row per ``(account, caller, request id)``. The first request that inserts
the row owns the plan; a resubmission of the same id reads the row back, so a
lost response or a double click never saves twice or starts a second run.
"""

from typing import Any
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models


def get(
    db: Session, account_id: UUID, user_id: UUID, request_id: UUID
) -> models.RunRepair | None:
    """Read one receipt inside the exact account and caller scope.

    Args:
        db: Database session.
        account_id: Caller's account.
        user_id: Caller.
        request_id: Client request id of the confirmed plan.

    Returns:
        The receipt, or None when this caller never submitted the id.
    """
    return (
        db.query(models.RunRepair)
        .filter_by(account_id=account_id, user_id=user_id, request_id=request_id)
        .populate_existing()
        .one_or_none()
    )


def claim(
    db: Session,
    *,
    account_id: UUID,
    user_id: UUID,
    request_id: UUID,
    execution_id: UUID,
    flow_id: UUID,
    plan_digest: str,
    revision_before: int,
    changes: dict[str, Any],
) -> tuple[models.RunRepair, bool]:
    """Insert the receipt once; report whether this call created it.

    Args:
        db: Database session. The insert is committed before returning.
        account_id: Caller's account.
        user_id: Caller.
        request_id: Client request id of the confirmed plan.
        execution_id: Original failed run.
        flow_id: Flow of the original run.
        plan_digest: Digest of the confirmed preview.
        revision_before: Flow revision the plan was confirmed against.
        changes: Fields the plan saves before retrying.

    Returns:
        The stored receipt and True when this call inserted it.
    """
    result = db.execute(
        insert(models.RunRepair)
        .values(
            account_id=account_id,
            user_id=user_id,
            request_id=request_id,
            execution_id=execution_id,
            flow_id=flow_id,
            plan_digest=plan_digest,
            revision_before=revision_before,
            changes=changes,
            state="applying",
        )
        .on_conflict_do_nothing(constraint="uq_run_repair_request")
        .returning(models.RunRepair.id)
    )
    created = result.scalar_one_or_none() is not None
    db.commit()
    row = get(db, account_id, user_id, request_id)
    if row is None:  # pragma: no cover - deleted by a cascade in between
        raise LookupError("Repair receipt disappeared")
    return row, created


def record(db: Session, row: models.RunRepair, **fields: Any) -> models.RunRepair:
    """Write the outcome of one step and commit it at once.

    Args:
        db: Database session.
        row: Receipt to update.
        **fields: Columns to set, for example ``state`` or ``child_execution_id``.

    Returns:
        The refreshed receipt.
    """
    db.execute(
        update(models.RunRepair).where(models.RunRepair.id == row.id).values(**fields)
    )
    db.commit()
    db.refresh(row)
    return row


def for_execution(
    db: Session, account_id: UUID, execution_id: UUID, limit: int = 20
) -> list[models.RunRepair]:
    """List the newest repairs that started from one run, for lineage links.

    Args:
        db: Database session.
        account_id: Caller's account.
        execution_id: Original run.
        limit: Maximum rows.

    Returns:
        Receipts, newest first.
    """
    return (
        db.query(models.RunRepair)
        .filter_by(account_id=account_id, execution_id=execution_id)
        .order_by(models.RunRepair.created_at.desc())
        .limit(limit)
        .all()
    )
