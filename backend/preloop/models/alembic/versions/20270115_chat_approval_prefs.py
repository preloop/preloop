"""Preserve private delivery for existing pairings and opt in new members."""

import sqlalchemy as sa
from alembic import op

revision = "20270115_chat_approval_prefs"
down_revision = "20270114_slack_app_workspace"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Backfill existing identities, then default new pairings to chat only."""
    op.add_column(
        "chat_identity",
        sa.Column(
            "approval_notifications",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.alter_column(
        "chat_identity", "approval_notifications", server_default=sa.false()
    )
    op.add_column(
        "chat_link_code",
        sa.Column(
            "approval_notifications",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    """Restore implicit delivery for paired members."""
    op.drop_column("chat_link_code", "approval_notifications")
    op.drop_column("chat_identity", "approval_notifications")
