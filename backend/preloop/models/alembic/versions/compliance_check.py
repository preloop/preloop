"""Preserve control checks, finding decisions and weekly delivery receipts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "compliance_check"
down_revision = "agent_reservation"
branch_labels = None
depends_on = None


def _base() -> list[sa.Column]:
    """Return fresh columns matching the model base."""
    return [
        sa.Column("id", sa.Uuid(), primary_key=True, index=True),
        *(
            sa.Column(key, sa.DateTime(), nullable=False, server_default=sa.func.now())
            for key in ("created_at", "updated_at")
        ),
    ]


def _ref(key: str, table: str) -> sa.Column:
    """Reference a parent with matching retention."""
    return sa.Column(
        key, sa.Uuid(), sa.ForeignKey(table + ".id", ondelete="CASCADE"), nullable=False
    )


def upgrade() -> None:
    """Install account-scoped report storage."""
    op.add_column(
        "governance_finding",
        sa.Column("decision_history", JSONB(), nullable=False, server_default="[]"),
    )
    op.create_table(
        "compliance_check",
        *_base(),
        _ref("account_id", "account"),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("snapshot", JSONB(), nullable=False),
    )
    op.create_index(
        "ix_checks_account_time", "compliance_check", ["account_id", "created_at"]
    )
    op.create_table(
        "delivery_schedule",
        *_base(),
        _ref("account_id", "account"),
        _ref("project_id", "project"),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("settings", JSONB(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("next_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.UniqueConstraint("account_id", "project_id"),
    )
    op.create_table(
        "delivery_receipt",
        *_base(),
        _ref("schedule_id", "delivery_schedule"),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recipient_id", sa.Uuid(), nullable=False),
        sa.Column(
            "execution_id",
            sa.Uuid(),
            sa.ForeignKey("flow_execution.id", ondelete="SET NULL"),
        ),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("email", sa.String(), nullable=False),
        sa.UniqueConstraint("schedule_id", "due_at", "recipient_id"),
    )
    op.create_index(
        "ix_report_recipient", "delivery_receipt", ["recipient_id", "due_at"]
    )


def downgrade() -> None:
    """Drop the report ledger, snapshots and review history."""
    op.drop_table("delivery_receipt")
    op.drop_table("delivery_schedule")
    op.drop_table("compliance_check")
    op.drop_column("governance_finding", "decision_history")
