"""Remember signed deliveries for the lifetime of their admitted execution."""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270219_signed_delivery"
down_revision = "20270305_server_request"
branch_labels = None
depends_on = None

INDEX = "uq_flow_execution_flow_id_id"


def upgrade() -> None:
    """Build the composite FK target without blocking execution writes."""
    with concurrent_index_ddl(op.get_context()):
        valid = op.get_bind().scalar(
            sa.text(
                "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)"
            ),
            {"name": INDEX},
        )
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        op.execute(
            f"CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} "
            "ON flow_execution (flow_id, id)"
        )
    op.create_table(
        "signed_webhook_delivery",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("flow_id", sa.UUID(), nullable=False),
        sa.Column("execution_id", sa.UUID(), nullable=False),
        sa.Column("delivery_key", sa.String(200), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["flow_id", "execution_id"],
            ["flow_execution.flow_id", "flow_execution.id"],
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_signed_delivery_execution", "signed_webhook_delivery", ["execution_id"]
    )
    op.create_index(
        "uq_signed_webhook_delivery",
        "signed_webhook_delivery",
        ["flow_id", "delivery_key"],
        unique=True,
        postgresql_where=sa.text("delivery_key LIKE 'delivery:%'"),
    )
    op.create_index(
        "ix_signed_webhook_content",
        "signed_webhook_delivery",
        ["flow_id", "delivery_key", "created_at"],
        postgresql_where=sa.text("delivery_key LIKE 'content:%'"),
    )


def downgrade() -> None:
    """Remove receipts without modifying execution keys."""
    op.drop_table("signed_webhook_delivery")
    op.drop_index(INDEX, table_name="flow_execution")
