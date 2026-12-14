"""Store set-specific policy and durable principal assignments."""

import sqlalchemy as sa
from alembic import op

revision = "20270217_tool_set_rules"
down_revision = "20270217_login_identity_reason"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Preserve existing catalogue selections and credential bindings."""
    op.add_column(
        "tool_set",
        sa.Column("read_only", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_table(
        "tool_set_rule",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tool_set_id",
            sa.Uuid(),
            sa.ForeignKey("tool_set.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "mcp_server_id",
            sa.Uuid(),
            sa.ForeignKey("mcp_server.id", ondelete="CASCADE"),
        ),
        sa.Column("tool_name", sa.String(255), nullable=False),
        sa.Column("decision", sa.String(20), nullable=False),
        sa.CheckConstraint("decision IN ('deny', 'require_approval', 'allow')"),
        *(
            sa.Column(key, sa.DateTime(), nullable=False, server_default=sa.func.now())
            for key in ("created_at", "updated_at")
        ),
    )
    for table in ("user", "team", "managed_agent"):
        op.add_column(
            table,
            sa.Column(
                "tool_set_id",
                sa.Uuid(),
                sa.ForeignKey("tool_set.id", deferrable=True, initially="IMMEDIATE"),
            ),
        )
        op.create_index(f"ix_{table}_tool_set_id", table, ["tool_set_id"])


def downgrade() -> None:
    """Remove principal bindings before removing set-specific policy."""
    for table in ("user", "team", "managed_agent"):
        op.drop_column(table, "tool_set_id")
    op.drop_table("tool_set_rule")
    op.drop_column("tool_set", "read_only")
