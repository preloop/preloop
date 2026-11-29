"""Record which enforcement overlay revision each device applied."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270107_ext_policy_delivery"
down_revision = "20270106_subscription_quota"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create extension_policy_delivery."""
    op.create_table(
        "extension_policy_delivery",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("agent_kind", sa.String(64), nullable=False),
        sa.Column("workstation_fingerprint", sa.String(128), nullable=False),
        sa.Column("platform", sa.String(16), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("policy_revision_hash", sa.String(64), nullable=True),
        sa.Column("reason", sa.String(500), nullable=True),
        sa.Column("target_path", sa.String(500), nullable=True),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "account_id",
            "agent_kind",
            "workstation_fingerprint",
            name="uq_extension_policy_delivery_device",
        ),
        sa.CheckConstraint(
            "state IN ('delivered','not_delivered','removed')",
            name="extension_policy_delivery_state_check",
        ),
    )
    op.create_index(
        "ix_extension_policy_delivery_account_id",
        "extension_policy_delivery",
        ["account_id"],
    )


def downgrade() -> None:
    """Drop extension_policy_delivery."""
    op.drop_index(
        "ix_extension_policy_delivery_account_id",
        table_name="extension_policy_delivery",
    )
    op.drop_table("extension_policy_delivery")
