"""Narrow ownership projections for realtime delivery."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models


def execution_scope(db: Session, execution_id: UUID) -> tuple[UUID, UUID] | None:
    """Return the account and flow of a run eligible for account delivery."""
    run, flow = models.FlowExecution, models.Flow
    row = db.execute(
        select(flow.account_id, flow.id)
        .join(run, run.flow_id == flow.id)
        .where(run.id == execution_id, flow.builtin_agent.is_(False))
    ).one_or_none()
    if row is None or row[0] is None:
        return None
    return row[0], row[1]
