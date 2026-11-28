"""Add the subscription_quota table (latest quota windows per credential)."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270106_subscription_quota"
down_revision = "20270106_extension_capabilities"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create ``subscription_quota``, one row per subscription credential."""
    op.create_table(
        "subscription_quota",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "secret_reference_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("secret_reference.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("status", sa.String(64), nullable=True),
        sa.Column("windows", postgresql.JSONB(), nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "last_ai_model_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("ai_model.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "last_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("last_agent_name", sa.String(255), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_subscription_quota_account_id", "subscription_quota", ["account_id"]
    )
    op.create_index("ix_subscription_quota_id", "subscription_quota", ["id"])


def downgrade() -> None:
    """Drop ``subscription_quota``."""
    op.drop_table("subscription_quota")
