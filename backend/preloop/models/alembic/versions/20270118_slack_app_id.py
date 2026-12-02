"""Store the Slack app ID for connection display."""

import sqlalchemy as sa
from alembic import op

revision = "20270118_slack_app_id"
down_revision = "20270118_permission_pool_idx"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Keep the app ID optional for existing connections."""
    op.add_column(
        "chat_connection", sa.Column("slack_app_id", sa.String(32), nullable=True)
    )


def downgrade() -> None:
    """Remove Slack app identifiers."""
    op.drop_column("chat_connection", "slack_app_id")
