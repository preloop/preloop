"""Keep one account-scoped audit receipt for each agent mutation."""

import sqlalchemy as sa
from alembic import op

revision = "action_receipts"
down_revision = "20270218_console_merge"
branch_labels = None
depends_on = None

FIELDS = ("acting_agent_id", "conversation_id", "plan_id", "change_id")


def upgrade() -> None:
    """Add nullable provenance without rewriting old rows."""
    for field in FIELDS:
        kind = "VARCHAR(255)" if field == "acting_agent_id" else "UUID"
        op.execute(f"ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS {field} {kind}")
    with op.get_context().autocommit_block():
        for field in (*FIELDS, "time_id"):
            name = (
                "ix_audit_log_account_time_id"
                if field == "time_id"
                else f"ix_audit_log_{field}"
            )
            if op.get_bind().scalar(
                sa.text(
                    "SELECT NOT indisvalid FROM pg_index WHERE indexrelid=to_regclass(:name)"
                ),
                {"name": name},
            ):
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            unique = "UNIQUE " if field == "change_id" else ""
            definition = (
                "(account_id, timestamp, id)"
                if field == "time_id"
                else f"(account_id, {field}) WHERE {field} IS NOT NULL"
            )
            op.execute(
                f"CREATE {unique}INDEX CONCURRENTLY IF NOT EXISTS {name} "
                f"ON audit_log {definition}"
            )


def downgrade() -> None:
    """Remove only the new lookup indexes and fields."""
    op.drop_index(
        "ix_audit_log_account_time_id", table_name="audit_log", if_exists=True
    )
    for field in reversed(FIELDS):
        op.drop_column("audit_log", field)
