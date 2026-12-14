"""Add the account flow governor policy (#2542)."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270217_flow_governor_policy"
down_revision = "20270218_notice_hit_classifier"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create ``flow_governor_policy``, one row per account."""
    op.create_table(
        "flow_governor_policy",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column(
            "rules",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("escalate_after_hours", sa.Integer(), nullable=True),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "updated_by_user_id",
            sa.Uuid(),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("account_id", name="uq_flow_governor_policy_account"),
    )
    op.create_index(
        "ix_flow_governor_policy_id", "flow_governor_policy", ["id"], unique=False
    )


def downgrade() -> None:
    """Drop ``flow_governor_policy``."""
    op.drop_index("ix_flow_governor_policy_id", table_name="flow_governor_policy")
    op.drop_table("flow_governor_policy")
