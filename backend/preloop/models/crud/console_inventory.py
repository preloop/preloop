"""Scoped console inventory counts, including resources owned through a parent."""

from typing import Any
from uuid import UUID

from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.base import CRUDBase


def inventory(
    db: Session,
    account_id: UUID,
    *,
    ranges: dict[str, tuple[UUID, UUID]] | None = None,
    audit_exceptions: int = 0,
) -> dict[str, int]:
    """Count each collection independently, optionally checking ID ranges.

    Args:
        db: Caller-owned session.
        account_id: Owner of the records.
        ranges: Inclusive bounds for a generated inventory, by collection.
        audit_exceptions: Expected number of account setup events outside the range.

    Returns:
        Exact totals, regardless of state or time window.

    Raises:
        ValueError: A row is outside the supplied fixture bounds.
    """
    flows = select(models.Flow.id).where(models.Flow.account_id == account_id)
    servers = select(models.MCPServer.id).where(
        models.MCPServer.account_id == account_id
    )
    totals: dict[str, int] = {}
    for name, key, scope in (
        ("flows", models.Flow.id, models.Flow.account_id == account_id),
        ("runs", models.FlowExecution.id, models.FlowExecution.flow_id.in_(flows)),
        (
            "sessions",
            models.RuntimeSession.id,
            models.RuntimeSession.account_id == account_id,
        ),
        ("tools", models.MCPTool.id, models.MCPTool.mcp_server_id.in_(servers)),
        (
            "approvals",
            models.ApprovalRequest.id,
            models.ApprovalRequest.account_id == account_id,
        ),
        ("events", models.AuditLog.id, models.AuditLog.account_id == account_id),
    ):
        query = select(func.count()).select_from(key.class_).where(scope)
        if ranges:
            query = query.add_columns(func.count().filter(~key.between(*ranges[name])))
        row = db.execute(query).one()
        if ranges and row[1] != (audit_exceptions if name == "events" else 0):
            raise ValueError(f"Found non-fixture {name}")
        totals[name] = row[0]
    return totals


def insert_batch(
    db: Session, collection: CRUDBase[Any], rows: list[dict[str, Any]]
) -> int:
    """Insert a bounded, uniform batch and return the database's row count.

    RETURNING selects SQLAlchemy's multi-VALUES path on PostgreSQL. Plain
    executemany with psycopg issues a separate statement for every row.
    Explicit nulls keep mixed statuses in the same statement.
    """
    if not rows:
        return 0
    statement = insert(collection.model).returning(collection.model.id)
    return len(
        db.scalars(statement, rows, execution_options={"render_nulls": True}).all()
    )
