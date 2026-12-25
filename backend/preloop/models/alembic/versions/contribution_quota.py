"""Serialize monthly Cloud contribution funding."""

import sqlalchemy as sa
from alembic import op

revision = "contribution_quota"
down_revision = "contribution"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create monthly balances without assuming an entitlement."""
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


def downgrade() -> None:
    """Remove only the Cloud funding ledger."""
    op.drop_table("contribution_quota")
