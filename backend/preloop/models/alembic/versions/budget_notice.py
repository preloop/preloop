"""Persist current-period budget crossings and recipient deliveries."""

import sqlalchemy as sa
from alembic import op

revision = "budget_notice"
down_revision = "work_31"


def upgrade() -> None:
    """Keep the Inbox item and channel attempts in the same row."""
    op.add_column(
        "budget_policies",
        sa.Column(
            "reviewed_delivery", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.create_table(
        "budget_notice",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "account_id",
            sa.UUID,
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "policy_id",
            sa.UUID,
            sa.ForeignKey("budget_policies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("period_start", sa.DateTime(timezone=True)),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("recipient", sa.String, nullable=False),
        sa.Column("user_id", sa.UUID),
        sa.Column("crossing_id", sa.UUID, nullable=False),
        sa.Column("spent", sa.Float, nullable=False),
        sa.Column("projected", sa.Float),
        sa.Column("threshold", sa.Float),
        sa.Column("refused", sa.Boolean, nullable=False),
        sa.Column("advance_impossible", sa.Boolean, nullable=False),
        sa.Column("email", sa.String, nullable=False),
        sa.Column("mobile", sa.String, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("next_attempt", sa.DateTime(timezone=True)),
        sa.UniqueConstraint(
            "account_id",
            "policy_id",
            "period_start",
            "kind",
            "recipient",
            name="uq_budget_notice_crossing",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index(
        "ix_budget_notice_inbox",
        "budget_notice",
        ["account_id", "user_id", "period_start"],
    )
    op.create_index("ix_budget_notice_due", "budget_notice", ["next_attempt"])


def downgrade() -> None:
    """Remove only the notice ledger."""
    op.drop_table("budget_notice")
    op.drop_column("budget_policies", "reviewed_delivery")
