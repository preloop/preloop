"""Restore tool set presets skipped by previously applied console revisions."""

import sqlalchemy as sa
from alembic import op

revision = "20270219_console_set_repair"
down_revision = "20270218_console_policy_repair"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add only missing columns, avoiding table locks on the normal upgrade path."""
    inspector = sa.inspect(op.get_bind())
    for table, column in (
        (
            "tool_set",
            sa.Column(
                "approve_changes",
                sa.Boolean(),
                server_default=sa.false(),
                nullable=False,
            ),
        ),
        ("tool_set_rule", sa.Column("preset", sa.String(32), nullable=True)),
    ):
        if not any(
            item["name"] == column.name for item in inspector.get_columns(table)
        ):
            op.add_column(table, column)


def downgrade() -> None:
    """Leave preset data to the owning set presets revision."""
