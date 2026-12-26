"""Tenant-scoped storage for bounded MCP execution traces."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.models import models

Execution = models.MCPCodeExecution
RETENTION = timedelta(days=30)


def create(db: Session, execution: Execution) -> bool:
    """Prune expired traces in batches on admission."""
    expired = (
        select(Execution.id)
        .where(
            Execution.started_at < datetime.now(UTC) - RETENTION,
            Execution.state != "retired",
        )
        .limit(100)
        .with_for_update(skip_locked=True)
    )
    db.execute(
        delete(Execution)
        .where(Execution.id.in_(expired), Execution.mode == "read")
        .execution_options(synchronize_session=False)
    )
    # Leave only a tombstone for a retired mutation. Forgetting the ID would
    # permit a delayed retry to repeat externally committed effects.
    db.execute(
        update(Execution)
        .where(Execution.id.in_(expired), Execution.mode != "read")
        .values(
            state="retired",
            identity={},
            reviews=None,
            children=[],
            source_digest="",
            limits={},
            usage={},
            error=None,
            policy_reason=None,
            policy_id=None,
            model_withheld=True,
        )
        .execution_options(synchronize_session=False)
    )
    db.add(execution)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if db.scalar(select(Execution.id).where(Execution.id == execution.id)) is None:
            raise
        return False
    return True


def get(
    db: Session, *, account_id: UUID, execution_id: UUID, lock: bool = False
) -> Execution | None:
    """Serialize claims, receipts, cancellation and completion on one row."""
    # SQLite ignores FOR UPDATE. Acquire its writer lock before reading so
    # concurrent decisions/claims see the preceding commit in local deployments.
    if lock and db.get_bind().dialect.name == "sqlite":
        db.execute(
            update(Execution)
            .where(Execution.id == execution_id, Execution.account_id == account_id)
            .values(updated_at=Execution.updated_at)
        )
    query = (
        select(Execution)
        .execution_options(populate_existing=True)
        .where(
            Execution.account_id == account_id,
            Execution.id == execution_id,
            Execution.started_at >= datetime.now(UTC) - RETENTION,
        )
    )
    return db.scalar(query.with_for_update() if lock else query)


def save(db: Session) -> None:
    """Commit a locked transition before returning to the gateway."""
    db.commit()
