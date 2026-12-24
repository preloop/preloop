"""Let a member ask an admin to connect an MCP server."""

import sqlalchemy as sa
from alembic import op

revision = "20270305_server_request"
down_revision = "20270305_approval_routes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add one table. No existing row changes."""
    op.create_table(
        "server_request",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "requester_id",
            sa.Uuid(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("server_key", sa.String(300), nullable=False),
        sa.Column("catalog_id", sa.String(64)),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("url", sa.String(2048)),
        sa.Column("reason", sa.String(300), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("decided_by", sa.Uuid()),
        sa.Column("decision_reason", sa.String(300)),
        sa.Column("server_id", sa.Uuid()),
    )
    op.create_index(
        "uq_server_request_pending",
        "server_request",
        ["account_id", "requester_id", "server_key"],
        unique=True,
        postgresql_where=sa.text("state = 'pending'"),
    )
    op.create_index(
        "ix_server_request_queue",
        "server_request",
        ["account_id", "state", "created_at", "id"],
    )


def downgrade() -> None:
    """Drop the requests."""
    op.drop_table("server_request")
