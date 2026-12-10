"""Count observed MCP client activity across token rotations."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "20270214_oauth_mcp_usage"
down_revision = "20270213_sub_id_quota_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the client usage counters."""
    op.create_table(
        "oauth_mcp_usage",
        sa.Column("id", UUID(), primary_key=True),
        sa.Column(
            "account_id",
            UUID(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            UUID(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("client_id", sa.String(255), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("tool_calls", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint("account_id", "user_id", "client_id"),
    )


def downgrade() -> None:
    """Remove client usage counters."""
    op.drop_table("oauth_mcp_usage")
