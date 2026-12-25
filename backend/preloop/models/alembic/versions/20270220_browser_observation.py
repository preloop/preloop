"""Isolate optional browser security observations from user-facing analytics."""

import sqlalchemy as sa
from alembic import op

revision = "20270220_browser_observation"
down_revision = "20270219_set_presets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add an empty table with no backfill or changes to existing auth rows."""
    op.create_table(
        "browser_observation",
        sa.Column("id", sa.UUID(), primary_key=True, index=True),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "user_id",
            sa.UUID(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("browser_key", sa.String(64), nullable=False, index=True),
        sa.Column("session_key", sa.String(64), nullable=False),
        sa.Column("registration", sa.Boolean(), nullable=False),
        sa.Column("first_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.UniqueConstraint(
            "user_id", "browser_key", "session_key", name="uq_browser_session"
        ),
    )


def downgrade() -> None:
    """Remove only the optional security history."""
    op.drop_table("browser_observation")
