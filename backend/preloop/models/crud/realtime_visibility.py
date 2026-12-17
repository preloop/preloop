"""Resolve the authoritative scope of realtime events."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models


def execution_scope(db: Session, execution_id: UUID) -> tuple[str, str] | None:
    """Return the owning account and flow ids without loading execution content."""
    flow, run = models.Flow, models.FlowExecution
    row = db.execute(
        select(flow.account_id, flow.id)
        .join(run, run.flow_id == flow.id)
        .where(run.id == execution_id)
    ).one_or_none()
    if row is None or row.account_id is None:
        return None
    return str(row.account_id), str(row.id)
