"""Tenant-scoped storage for bounded, read-only MCP execution traces."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from preloop.models import models

Execution = models.MCPCodeExecution
RETENTION = timedelta(days=30)


def create(db: Session, execution: Execution) -> None:
    """Prune expired traces in batches on admission."""
    expired = (
        select(Execution.id)
        .where(Execution.started_at < datetime.now(UTC) - RETENTION)
        .limit(100)
        .with_for_update(skip_locked=True)
    )
    db.execute(
        delete(Execution)
        .where(Execution.id.in_(expired))
        .execution_options(synchronize_session=False)
    )
    db.add(execution)
    db.commit()


def get(
    db: Session, *, account_id: UUID, execution_id: UUID, lock: bool = False
) -> Execution | None:
    """Serialize claims, receipts, cancellation and completion on one row."""
    query = select(Execution).where(
        Execution.account_id == account_id,
        Execution.id == execution_id,
        Execution.started_at >= datetime.now(UTC) - RETENTION,
    )
    return db.scalar(query.with_for_update() if lock else query)


def save(db: Session) -> None:
    """Commit a locked transition before returning to the gateway."""
    db.commit()
