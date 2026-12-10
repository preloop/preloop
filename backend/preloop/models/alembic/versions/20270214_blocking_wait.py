"""Bound the time a workflow holds an MCP call open."""

from alembic import op
import sqlalchemy as sa

revision = "20270214_blocking_wait"
down_revision = "20270213_sub_id_quota_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Give existing workflows a 100 second blocking wait."""
    op.add_column(
        "approval_workflow",
        sa.Column(
            "blocking_wait_seconds", sa.Integer(), nullable=False, server_default="100"
        ),
    )


def downgrade() -> None:
    """Remove the blocking wait setting."""
    op.drop_column("approval_workflow", "blocking_wait_seconds")
