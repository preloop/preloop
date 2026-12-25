"""Add optional MCP built-in prefixes and rule approval behavior."""

import sqlalchemy as sa
from alembic import op

revision = "20270304_builtin_prefix"
down_revision = "20270303_audit_spend_reads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Preserve existing account tool names by default."""
    op.add_column(
        "tool_access_rules",
        sa.Column("approval_behavior", sa.String(24), nullable=True),
    )
    op.add_column(
        "account",
        sa.Column(
            "prefix_builtin_tools",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    """Remove the optional naming preference."""
    op.drop_column("tool_access_rules", "approval_behavior")
    op.drop_column("account", "prefix_builtin_tools")
