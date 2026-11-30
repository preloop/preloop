"""Store each user's onboarding intent and Next steps dismissals."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270108_user_guide_preference"
down_revision = "20270107_ext_policy_delivery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create user_guide_preference."""
    op.create_table(
        "user_guide_preference",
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
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("intent", sa.String(16), nullable=True),
        sa.Column("welcome_dismissed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "next_steps_hidden",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column(
            "skipped_steps",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("legacy_migrated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "intent IN ('govern','flows','explore')",
            name="ck_user_guide_preference_intent",
        ),
    )
    op.create_index(
        "ix_user_guide_preference_user_id",
        "user_guide_preference",
        ["user_id"],
        unique=True,
    )


def downgrade() -> None:
    """Drop user_guide_preference."""
    op.drop_index(
        "ix_user_guide_preference_user_id", table_name="user_guide_preference"
    )
    op.drop_table("user_guide_preference")
