"""Persist monitor handoff settings and fence non-replayable execution effects."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270217_run_monitor"
down_revision = "20270216_tool_sets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Old workers and queued executions leave both columns null."""
    op.add_column(
        "flow_execution", sa.Column("monitor_config", postgresql.JSONB(), nullable=True)
    )
    op.add_column(
        "flow_execution",
        sa.Column(
            "external_effect_claimed_at", sa.DateTime(timezone=True), nullable=True
        ),
    )


def downgrade() -> None:
    """Remove only controller handoff metadata after draining upgraded workers."""
    op.drop_column("flow_execution", "external_effect_claimed_at")
    op.drop_column("flow_execution", "monitor_config")
