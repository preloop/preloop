"""Store what a hook's text says about who wrote it.

Revision ID: 20270325_hook_ownership
Revises: 20270323_console_session

Schema only. The stored text is encrypted, so the post-deploy runner
(``preloop.models.backfills``) reads the hooks that exist already, in batches.
Until then a hook keeps the state its device reported.
"""

import sqlalchemy as sa
from alembic import op

revision = "20270325_hook_ownership"
down_revision = "20270323_console_session"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the two facts and register the backfill."""
    op.add_column("extension_content", sa.Column("preloop_commands", sa.Integer()))
    op.add_column(
        "extension_content",
        sa.Column(
            "preloop_own", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
    )
    op.execute(
        "INSERT INTO agent_usage_backfill(name) VALUES ('hook_ownership') "
        "ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    """Forget the facts. Flags that were corrected stay corrected."""
    op.execute("DELETE FROM agent_usage_backfill WHERE name = 'hook_ownership'")
    op.drop_column("extension_content", "preloop_own")
    op.drop_column("extension_content", "preloop_commands")
