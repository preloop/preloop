"""Add account tool sets and per-credential bindings."""

import sqlalchemy as sa
from alembic import op

revision = "20270216_tool_sets"
down_revision = "20270215_mcp_tool_identity"
branch_labels = None
depends_on = None


def _timestamps() -> list[sa.Column]:
    """Return independent columns for each new table."""
    return [
        sa.Column(name, sa.DateTime(), nullable=False, server_default=sa.func.now())
        for name in ("created_at", "updated_at")
    ]


def upgrade() -> None:
    """Create the sets, membership and binding references."""
    op.create_table(
        "tool_set",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_by", sa.Uuid(), sa.ForeignKey("user.id", ondelete="SET NULL")
        ),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("slug", sa.String(80), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "include_builtins", sa.Boolean(), server_default=sa.true(), nullable=False
        ),
        *_timestamps(),
        sa.UniqueConstraint("account_id", "slug"),
    )
    op.create_table(
        "tool_set_member",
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
            index=True,
        ),
        sa.Column("tool_name", sa.String(255)),
        *_timestamps(),
        sa.CheckConstraint("mcp_server_id IS NOT NULL OR tool_name IS NOT NULL"),
    )
    for table in ("api_key", "oauth_mcp_usage"):
        op.add_column(
            table,
            sa.Column(
                "tool_set_id",
                sa.Uuid(),
                sa.ForeignKey(
                    "tool_set.id",
                    ondelete="NO ACTION",
                    deferrable=True,
                    initially="DEFERRED",
                ),
            ),
        )
        op.create_index(f"ix_{table}_tool_set_id", table, ["tool_set_id"])


def downgrade() -> None:
    """Remove binding columns before dropping the referenced tables."""
    for table in ("api_key", "oauth_mcp_usage"):
        op.drop_column(table, "tool_set_id")
    op.drop_table("tool_set_member")
    op.drop_table("tool_set")
