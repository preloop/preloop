"""Persist immutable management previews, replay keys and audit links."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "agent_holds"
down_revision = "20270221_console_sign_in_repair"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the account-scoped management request journal."""
    op.create_table(
        "agent_hold",
        sa.Column("id", sa.Uuid(), primary_key=True, index=True),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("digest", sa.String(), nullable=False),
        sa.Column("revision", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("receipts", JSONB(), nullable=False),
        *(
            sa.Column(name, sa.DateTime(), nullable=False, server_default=sa.func.now())
            for name in ("created_at", "updated_at")
        ),
        sa.UniqueConstraint(
            "account_id", "user_id", "request_id", name="uq_agent_request"
        ),
    )


def downgrade() -> None:
    """Remove only the management request journal."""
    op.drop_table("agent_hold")
