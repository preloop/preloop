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


def ordinary_usage(account_id: UUID | str) -> ColumnElement[bool]:
    """Require every populated resource link to be ordinary in this account.

    Legacy rows can have only an execution, a session or a typed principal.
    Never coalesce competing links before checking them. The uncorrelated
    sets keep the marker check off individual requests and the same predicate
    can run in a key scan, count, detail query or attribution expression.

    Args:
        account_id: Account already selected by the report.

    Returns:
        A predicate on ApiUsage for projections that can identify work.
    """
    usage, run, session = models.ApiUsage, models.FlowExecution, models.RuntimeSession
    flows = ordinary_flow_ids(account_id).cte()
    flow_ids = select(flows.c.id)
    runs = select(run.id).where(run.flow_id.in_(flow_ids))
    sessions = select(session.id).where(session.account_id == account_id)
    # A gateway principal can outlive the ledger's nullable foreign keys.
    # Only interpret the UUID prefix for the execution principal type.
    principal = usage.runtime_principal_id
    principal_run = func.lower(func.left(principal, 36))
    return and_(
        or_(usage.flow_id.is_(None), usage.flow_id.in_(flow_ids)),
        or_(usage.flow_execution_id.is_(None), usage.flow_execution_id.in_(runs)),
        or_(
            usage.runtime_session_id.is_(None),
            and_(
                usage.runtime_session_id.in_(sessions),
                flow_visibility.ordinary_session_id(
                    usage.runtime_session_id, account_id
                ),
            ),
        ),
        or_(
            usage.runtime_principal_type.is_distinct_from("flow_execution"),
            principal.is_(None),
            and_(
                func.substr(principal, 37, 1).in_(("", ":", "-")),
                or_(
                    principal_run == cast(usage.flow_execution_id, String),
                    principal_run.in_(runs.with_only_columns(cast(run.id, String))),
                ),
            ),
        ),
    )
