"""Record the hosted launch intent and terminal notification claim."""

import sqlalchemy as sa
from alembic import op

revision = "20270111_flow_runtime_attempt"
down_revision = "20270111_approval_session_digest"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Existing runs remain readable without an attempt or launch intent."""
    op.create_table(
        "agent_image_pull_failure",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("generation", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(1024), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
    )
    op.add_column("flow_execution", sa.Column("runtime_attempt_id", sa.Uuid()))
    op.add_column("flow_execution", sa.Column("runtime_launch_name", sa.String(80)))
    op.add_column(
        "flow_execution",
        sa.Column("terminal_effects_claimed_at", sa.DateTime(timezone=True)),
    )


def downgrade() -> None:
    """Drop the private runtime bookkeeping."""
    op.drop_column("flow_execution", "terminal_effects_claimed_at")
    op.drop_column("flow_execution", "runtime_launch_name")
    op.drop_column("flow_execution", "runtime_attempt_id")
    op.drop_table("agent_image_pull_failure")
