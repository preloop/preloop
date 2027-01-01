"""Keep existing remote registrations account-wide, including named creators."""

import sqlalchemy as sa
from alembic import op

revision = "20270323_private_mcp"
down_revision = "20270323_runner_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Keep local consent on the runner binding."""
    op.add_column(
        "mcp_server",
        sa.Column("only_me", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "user",
        sa.Column(
            "hidden_mcp_servers",
            sa.ARRAY(sa.UUID()),
            nullable=False,
            server_default="{}",
        ),
    )
    op.add_column(
        "account",
        sa.Column(
            "member_private_servers",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )


def downgrade() -> None:
    """Require explicit cleanup before installing a reader without isolation."""
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM mcp_server WHERE only_me) THEN
                RAISE EXCEPTION 'Share or remove private remote servers before downgrade';
            END IF;
        END $$;
    """)
    op.drop_column("user", "hidden_mcp_servers")
    op.drop_column("account", "member_private_servers")
    op.drop_column("mcp_server", "only_me")
