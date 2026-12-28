"""Persist redacted MCP Code Mode execution receipts."""

import sqlalchemy as sa
from alembic import op

revision = "20270310_mcp_code_execution"
down_revision = "20270313_publish_as_person"
branch_labels = None
depends_on = None

TABLE = "mcp_code_execution"


def upgrade() -> None:
    """Create the tenant-owned trace store."""
    op.create_table(
        TABLE,
        sa.Column("id", sa.UUID(), primary_key=True, index=True),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "account_id",
            sa.UUID(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("identity", sa.JSON(), nullable=False),
        sa.Column("source_digest", sa.String(64), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("error", sa.String(32)),
        sa.Column("limits", sa.JSON(), nullable=False),
        sa.Column("usage", sa.JSON(), nullable=False),
        sa.Column("children", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    """Drop the trace store."""
    op.drop_table(TABLE)
