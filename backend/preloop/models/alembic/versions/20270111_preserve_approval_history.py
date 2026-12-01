"""Preserve approval history when a tool configuration is removed."""

from alembic import op

revision = "20270111_keep_approval_history"
down_revision = "20270110_audit_tool_call_ts_idx"
branch_labels = None
depends_on = None

TABLE = "approval_request"
KEY = "approval_request_tool_configuration_id_fkey"


def upgrade() -> None:
    """Retain the request when its original route is pruned."""
    op.drop_constraint(KEY, TABLE, type_="foreignkey")
    op.alter_column(TABLE, "tool_configuration_id", nullable=True)
    op.create_foreign_key(
        KEY,
        TABLE,
        "tool_configuration",
        ["tool_configuration_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    """Restore the required binding if every retained request still has one."""
    op.alter_column(TABLE, "tool_configuration_id", nullable=False)
    op.drop_constraint(KEY, TABLE, type_="foreignkey")
    op.create_foreign_key(
        KEY,
        TABLE,
        "tool_configuration",
        ["tool_configuration_id"],
        ["id"],
        ondelete="CASCADE",
    )
