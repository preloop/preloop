"""Index the foreign keys to a run that a flow delete has to look up.

Revision ID: 20270321_run_reference_idx
Revises: 20270319_notification_delivery

Deleting a run makes PostgreSQL look for the rows that point at it, once per
run and per key. These keys had no index led by their column, so each lookup
read the whole referencing table and a flow delete slowed down with data that
has nothing to do with the flow.

Nullable columns get a partial index: most rows never name a run.
"""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270321_run_reference_idx"
down_revision = "20270319_notification_delivery"
branch_labels = None
depends_on = None

#: (index, table, column, column is nullable)
INDEXES = (
    ("ix_chat_work_run_execution_id", "chat_work", "run_execution_id", True),
    ("ix_delivery_receipt_execution_id", "delivery_receipt", "execution_id", True),
    ("ix_flow_conversation_execution_id", "flow_conversation", "execution_id", True),
    (
        "ix_flow_conversation_message_execution_id",
        "flow_conversation_message",
        "execution_id",
        True,
    ),
    ("ix_issue_lifecycle_execution_id", "issue_lifecycle", "execution_id", True),
    ("ix_run_repair_child_execution_id", "run_repair", "child_execution_id", True),
    (
        "ix_sm_item_implementation_execution_id",
        "security_maintenance_item",
        "implementation_execution_id",
        True,
    ),
    (
        "ix_sm_item_recheck_execution_id",
        "security_maintenance_item",
        "recheck_execution_id",
        True,
    ),
    (
        "ix_sm_decision_execution_id",
        "security_maintenance_decision",
        "execution_id",
        True,
    ),
    (
        "ix_sm_baseline_audit_execution_id",
        "security_maintenance_baseline",
        "audit_execution_id",
        False,
    ),
    ("ix_session_binding_execution_id", "session_binding", "execution_id", False),
)


def _schema() -> str:
    """Qualify both table and index even when search_path has a fallback."""
    bind = op.get_bind()
    schema = bind.execute(sa.select(sa.func.current_schema())).scalar_one()
    return bind.dialect.identifier_preparer.quote_schema(schema)


def upgrade() -> None:
    """Build concurrently and replace only an interrupted build on retry."""
    with concurrent_index_ddl(op.get_context()):
        schema = _schema()
        for index, table, column, nullable in INDEXES:
            valid = op.get_bind().scalar(
                sa.text(
                    "SELECT indisvalid FROM pg_index "
                    "WHERE indexrelid = to_regclass(:index) "
                    "AND indrelid = to_regclass(:table)"
                ),
                {"index": f"{schema}.{index}", "table": f"{schema}.{table}"},
            )
            if valid is True:
                continue
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {schema}.{index}")
            where = f" WHERE {column} IS NOT NULL" if nullable else ""
            op.execute(
                f"CREATE INDEX CONCURRENTLY {index} ON {schema}.{table} "
                f"({column}){where}"
            )


def downgrade() -> None:
    """Remove the indexes from the active schema."""
    with concurrent_index_ddl(op.get_context()):
        schema = _schema()
        for index, *_ in reversed(INDEXES):
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {schema}.{index}")
