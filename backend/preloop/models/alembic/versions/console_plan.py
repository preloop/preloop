"""Store owners, skips and history of the shared rollout plan.

Revision ID: 20270219_console_plan
Revises: 20270219_console_outcome
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20270219_console_plan"
down_revision = "20270219_console_outcome"
branch_labels = None
depends_on = None


def _user(name: str) -> sa.Column:
    """A nullable membership reference that outlives a removed member."""
    return sa.Column(name, sa.Uuid, sa.ForeignKey("user.id", ondelete="SET NULL"))


def upgrade() -> None:
    """Create the plan step table. Completion is never stored."""
    op.create_table(
        "console_plan_step",
        sa.Column("id", sa.Uuid, primary_key=True, index=True),
        sa.Column(
            "created_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "account_id",
            sa.Uuid,
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("step_key", sa.String(16), nullable=False),
        sa.Column("scope", JSONB, nullable=False, server_default="{}"),
        _user("owner_id"),
        _user("assigned_by_id"),
        sa.Column(
            "invitation_id",
            sa.Uuid,
            sa.ForeignKey("user_invitation.id", ondelete="SET NULL"),
        ),
        sa.Column("skipped_reason", sa.String(1000)),
        _user("skipped_by_id"),
        sa.Column("skipped_at", sa.DateTime(timezone=True)),
        sa.Column("history", JSONB, nullable=False, server_default="[]"),
        sa.Column("revision", sa.Integer, nullable=False, server_default="1"),
        sa.UniqueConstraint("account_id", "step_key", name="uq_console_plan_step"),
        sa.CheckConstraint(
            "step_key IN ('team','agents','review','presets','controls','reports')",
            name="ck_console_plan_step_key",
        ),
        sa.CheckConstraint(
            "skipped_reason IS NULL OR length(btrim(skipped_reason)) > 0",
            name="ck_console_plan_step_reason",
        ),
    )
    op.create_index("ix_console_plan_step_owner_id", "console_plan_step", ["owner_id"])


def downgrade() -> None:
    """Drop plan metadata only. No account setup depends on it."""
    op.drop_index("ix_console_plan_step_owner_id", table_name="console_plan_step")
    op.drop_table("console_plan_step")
