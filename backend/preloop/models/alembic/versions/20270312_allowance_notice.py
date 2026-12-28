"""Record which allowance warnings an account was sent.

Adds ``hosted_allowance_notice`` and an index that lets the warning job read
only the month rows of the ledger that changed since its last pass.

Revision ID: 20270312_allowance_notice
Revises: 20270311_audit_identity
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "20270312_allowance_notice"
down_revision = "20270311_audit_identity"
branch_labels = None
depends_on = None

_TABLE = "hosted_allowance_notice"
_CHANGED = "ix_hosted_spend_month_changed"


def upgrade() -> None:
    """Create the notice table and the ledger index of the warning job."""
    op.create_table(
        _TABLE,
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "account_id",
            UUID(as_uuid=True),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("basis", sa.String(16), nullable=False),
        sa.Column("period", sa.Date(), nullable=False),
        sa.Column("threshold", sa.Integer(), nullable=False),
        sa.Column("also_crossed", JSONB(), nullable=False, server_default="[]"),
        sa.Column("limit_usd", sa.Numeric(20, 10), nullable=False),
        sa.Column("spent_usd", sa.Numeric(20, 10), nullable=False),
        sa.Column("delivered", JSONB(), nullable=False, server_default="{}"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt", sa.DateTime(timezone=True)),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "account_id",
            "basis",
            "period",
            "limit_usd",
            "threshold",
            name="uq_hosted_allowance_notice",
        ),
        sa.CheckConstraint(
            "basis IN ('monthly', 'one_time', 'introduction')",
            name="ck_hosted_allowance_notice_basis",
        ),
        sa.CheckConstraint(
            "threshold IN (0, 50, 75, 90, 100)",
            name="ck_hosted_allowance_notice_threshold",
        ),
    )
    op.create_index(op.f("ix_hosted_allowance_notice_id"), _TABLE, ["id"])
    op.create_index(
        "ix_hosted_allowance_notice_due",
        _TABLE,
        ["next_attempt", "id"],
        postgresql_where=sa.text("next_attempt IS NOT NULL"),
    )
    op.create_index(_CHANGED, "hosted_spend_month", ["period", "updated_at"])


def downgrade() -> None:
    """Drop the notice table and the ledger index."""
    op.drop_index(_CHANGED, table_name="hosted_spend_month")
    op.drop_table(_TABLE)
