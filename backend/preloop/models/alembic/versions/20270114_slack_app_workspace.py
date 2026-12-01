"""Route a centrally installed Slack app to one active workspace connection."""

import sqlalchemy as sa
from alembic import op

revision = "20270114_slack_app_workspace"
down_revision = "20270113_approval_runtime_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Preserve existing per-connection callbacks and index shared installations."""
    op.add_column(
        "chat_connection",
        sa.Column(
            "slack_oauth_install",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.create_index(
        "uq_chat_slack_app_workspace",
        "chat_connection",
        ["workspace_id"],
        unique=True,
        postgresql_where=sa.text("enabled AND slack_oauth_install"),
    )


def downgrade() -> None:
    """Remove shared-app routing metadata."""
    op.drop_index("uq_chat_slack_app_workspace", table_name="chat_connection")
    op.drop_column("chat_connection", "slack_oauth_install")
