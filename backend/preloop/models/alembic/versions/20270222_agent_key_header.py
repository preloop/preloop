"""Allow dedicated service keys alongside member OAuth grants."""

import sqlalchemy as sa
from alembic import op

revision = "20270222_agent_key_header"
down_revision = "20270221_server_owners"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Preserve the server authentication type for every existing grant."""
    op.add_column(
        "mcp_server",
        sa.Column(
            "agent_key_header",
            sa.String(128),
            nullable=False,
            server_default="Authorization",
        ),
    )
    op.add_column(
        "upstream_connection",
        sa.Column(
            "is_service_key", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )


def downgrade() -> None:
    """Remove unsupported service grants before removing their discriminator."""
    op.execute("DELETE FROM upstream_connection WHERE is_service_key")
    op.drop_column("upstream_connection", "is_service_key")
    op.drop_column("mcp_server", "agent_key_header")
