"""Account-bound resource links for identifying reports, independent of billing."""

from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Select, String, and_, cast, func, or_, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import flow_visibility


def report_scope(db: Session, account_id: UUID) -> tuple[UUID, ...]:
    """Partition named cache entries when an account gains a reserved host."""
    flow = models.Flow
    return tuple(
        db.scalars(
            select(flow.id)
            .where(flow.account_id == account_id, ~flow_visibility.ordinary_flow())
            .order_by(flow.id)
        )
    )


def ordinary_flow_ids(account_id: UUID | str) -> Select[Any]:
    """Select ordinary flows in the reporting account outside the usage scan."""
    flow = models.Flow
    return select(flow.id).where(
        flow.account_id == account_id, flow_visibility.ordinary_flow()
    )


def ordinary_usage(
    account_id: UUID | str, *, candidates: Select[tuple[UUID | None]] | None = None
) -> ColumnElement[bool]:
    """Require every populated resource link to be ordinary in this account.

    Legacy rows can have only an execution, a session or a typed principal.
    Never coalesce competing links before checking them. The uncorrelated
    sets keep the marker check off individual requests and the same predicate
    can run in a key scan, count, detail query or attribution expression.

    Args:
        account_id: Account already selected by the report.
        candidates: Session IDs in the report selection. Only the starting
            IDs are restricted. Their history is checked at all ages.

    Returns:
        A predicate on ApiUsage for projections that can identify work.
    """
    from .spend_visibility import ordinary_usage as identifiable_usage

    return identifiable_usage(
        account_id, models.ApiUsage.account_id == account_id, candidates=candidates
    )
