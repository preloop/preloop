"""Let an account allow publishing as the person, and drop the unused ledger."""

import sqlalchemy as sa
from alembic import op

revision = "20270312_publish_as_person"
down_revision = "20270311_audit_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the account's switch, off, and remove the monthly funding ledger.

    The column has a constant default, so no row is rewritten. No server read
    the ledger outside a pull request quote that no installation could
    confirm, so nothing depends on it while old and new servers overlap.
    """
    op.add_column(
        "agent_settings",
        sa.Column("publish", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.execute("DROP TABLE IF EXISTS contribution_quota")


def downgrade() -> None:
    """Restore the empty ledger and remove the switch."""
    op.create_table(
        "contribution_quota",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "account_id",
            sa.UUID(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("used", sa.Integer(), nullable=False),
        sa.Column("reserved", sa.Integer(), nullable=False),
        sa.UniqueConstraint("account_id", "month", name="uq_contribution_month"),
        sa.CheckConstraint(
            "used >= 0 AND reserved >= 0", name="ck_contribution_balance"
        ),
    )
    op.create_index("ix_contribution_quota_id", "contribution_quota", ["id"])
    op.drop_column("agent_settings", "publish")
