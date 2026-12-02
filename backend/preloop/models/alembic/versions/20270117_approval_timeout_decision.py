"""Store the workflow timeout decision and snapshot it on each request."""

import sqlalchemy as sa
from alembic import op

revision = "20270117_approval_timeout"
down_revision = "20270116_agent_approval"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Keep existing workflows and pending approvals on decline."""
    for table in ("approval_workflow", "approval_request"):
        op.add_column(
            table,
            sa.Column(
                "timeout_decision",
                sa.String(7),
                nullable=False,
                server_default="decline",
            ),
        )


def downgrade() -> None:
    """Remove timeout decisions."""
    for table in ("approval_request", "approval_workflow"):
        op.drop_column(table, "timeout_decision")
