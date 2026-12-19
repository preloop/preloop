"""Store the outcomes an account chose on Start.

Revision ID: 20270219_console_outcome
Revises: agent_reservation
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20270219_console_outcome"
down_revision = "agent_reservation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the outcome table. Old guide intents stay untouched."""
    op.create_table(
        "console_outcome",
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
        sa.Column("choice", sa.String(16), nullable=False),
        sa.Column(
            "chosen_by_id",
            sa.Uuid,
            sa.ForeignKey("user.id", ondelete="SET NULL"),
        ),
        sa.Column("chosen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("targets", JSONB, nullable=False, server_default="{}"),
        sa.Column("revision", sa.Integer, nullable=False, server_default="1"),
        sa.UniqueConstraint("account_id", "choice", name="uq_console_outcome_choice"),
        sa.CheckConstraint(
            "choice IN ('approve','review','govern','automate','team')",
            name="ck_console_outcome_choice",
        ),
    )


def downgrade() -> None:
    """Drop chosen outcomes only; setup and guide state are separate."""
    op.drop_table("console_outcome")
