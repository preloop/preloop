"""Store authenticated loads without backfilling seat reports."""

import sqlalchemy as sa
from alembic import op

revision = "extension_load_link"
down_revision = "console_proposal_backfill"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add an independent, account-scoped load observation."""
    op.create_table(
        "extension_load_link",
        sa.Column("id", sa.Uuid(), primary_key=True, index=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        *(
            sa.Column(
                key,
                sa.Uuid(),
                sa.ForeignKey(target + ".id", ondelete="CASCADE"),
                nullable=False,
            )
            for key, target in (
                ("account_id", "account"),
                ("agent_id", "managed_agent"),
                ("session_id", "runtime_session"),
            )
        ),
        sa.Column("fingerprint", sa.String(128), nullable=False),
        sa.Column("agent_kind", sa.String(64), nullable=False),
        sa.Column("extension_kind", sa.String(16), nullable=False),
        sa.Column("extension_id", sa.String(128), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_extension_load_principal",
        "extension_load_link",
        ["account_id", "agent_id", "observed_at"],
    )


def downgrade() -> None:
    """Remove only direct observations."""
    op.drop_table("extension_load_link")
