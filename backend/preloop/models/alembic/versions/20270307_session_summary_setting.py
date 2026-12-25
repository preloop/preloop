"""Add the per account session summary setting.

Revision ID: 20270307_session_summary_setting
Revises: 20270307_notification_switches
"""

import sqlalchemy as sa
from alembic import op

revision = "20270307_session_summary_setting"
down_revision = "20270307_notification_switches"
branch_labels = None
depends_on = None

TABLE = "session_summary_setting"


def upgrade() -> None:
    """Create the table. No rows: an account without one keeps summaries on."""
    op.create_table(
        TABLE,
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "account_id",
            sa.UUID(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "ai_model_id",
            sa.UUID(),
            sa.ForeignKey("ai_model.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("ai_model_name", sa.String(255), nullable=True),
        sa.Column(
            "consecutive_failures", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "auto_disabled", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column("last_failure_reason", sa.String(64), nullable=True),
        sa.Column("last_failure_model", sa.String(255), nullable=True),
        sa.Column("last_failure_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_by_user_id",
            sa.UUID(),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index(f"ix_{TABLE}_account_id", TABLE, ["account_id"], unique=True)
    op.create_index(f"ix_{TABLE}_ai_model_id", TABLE, ["ai_model_id"])


def downgrade() -> None:
    """Drop the table. Summaries return to always on with the default model."""
    op.drop_table(TABLE)
