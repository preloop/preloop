"""Allow webhook notes to wait for an execution's first runtime session."""

import sqlalchemy as sa

from alembic import op

revision = "20270129_flow_execution_notes"
down_revision = "20270128_claude_seat_ownership"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Persist an indexed execution target alongside session and agent targets."""
    op.add_column(
        "agent_control_command",
        sa.Column("flow_execution_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_agent_control_command_flow_execution_id",
        "agent_control_command",
        "flow_execution",
        ["flow_execution_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_agent_control_command_flow_execution_id",
        "agent_control_command",
        ["flow_execution_id"],
    )


def downgrade() -> None:
    """Drop the execution target and its index."""
    op.drop_index(
        "ix_agent_control_command_flow_execution_id", table_name="agent_control_command"
    )
    op.drop_constraint(
        "fk_agent_control_command_flow_execution_id",
        "agent_control_command",
        type_="foreignkey",
    )
    op.drop_column("agent_control_command", "flow_execution_id")
