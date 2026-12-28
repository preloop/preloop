"""Let an account allow publishing as the person, and count a person's limits."""

import sqlalchemy as sa
from alembic import op

revision = "20270313_publish_as_person"
down_revision = "20270312_allowance_notice"
branch_labels = None
depends_on = None

WATCHED = (
    "confirmed_at IS NOT NULL AND status IN ('publication_pending', 'opened', "
    "'closed', 'declined', 'merged', 'released', 'available', 'change_ready', "
    "'authorizing', 'confirmed', 'running')"
)


def upgrade() -> None:
    """Add the account's switch, off, and what the limits are counted over.

    Every new column is nullable or has a constant default, so no row is
    rewritten, and the previous release neither reads nor writes them. The
    indexes are partial and the table is small. The monthly funding ledger
    is left in place while the previous release may still read it.
    """
    op.add_column(
        "agent_settings",
        sa.Column("publish", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "contribution",
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "contribution", sa.Column("run_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index(
        "ix_contribution_published",
        "contribution",
        ["account_id", "user_id", "published_at"],
        postgresql_where=sa.text("published_at IS NOT NULL"),
    )
    op.create_index(
        "ix_contribution_run",
        "contribution",
        ["account_id", "user_id", "run_at"],
        postgresql_where=sa.text("run_at IS NOT NULL"),
    )
    op.create_index(
        "ix_contribution_watched",
        "contribution",
        ["id"],
        postgresql_where=sa.text(WATCHED),
    )


def downgrade() -> None:
    """Remove the indexes, the two moments and the switch."""
    op.drop_index("ix_contribution_watched", table_name="contribution")
    op.drop_index("ix_contribution_run", table_name="contribution")
    op.drop_index("ix_contribution_published", table_name="contribution")
    op.drop_column("contribution", "run_at")
    op.drop_column("contribution", "published_at")
    op.drop_column("agent_settings", "publish")
