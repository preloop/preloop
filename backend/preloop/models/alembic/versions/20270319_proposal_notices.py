"""Schedule proposal reminders and track private delivery receipts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20270319_proposal_notices"
down_revision = "20270318_run_principal_idx"


def upgrade() -> None:
    """Leave historical proposals alone and schedule new ones on creation."""
    op.add_column("policy_proposal", sa.Column("delivery", JSONB()))
    op.add_column("policy_proposal", sa.Column("notice_at", sa.DateTime(timezone=True)))
    op.create_index(
        "ix_policy_notice_due",
        "policy_proposal",
        ["notice_at"],
        postgresql_where=sa.text("notice_at IS NOT NULL"),
    )


def downgrade() -> None:
    """Remove only the notification schedule and receipts."""
    op.drop_index("ix_policy_notice_due", table_name="policy_proposal")
    op.drop_column("policy_proposal", "notice_at")
    op.drop_column("policy_proposal", "delivery")
