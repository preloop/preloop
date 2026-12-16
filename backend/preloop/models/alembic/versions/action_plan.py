"""Store signed dry runs separately from mutable application receipts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "action_plan"
down_revision = "console_proposal_backfill"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the owner and thread journals without changing existing grants."""
    op.create_table(
        "action_plan",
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
        sa.Column(
            "user_id",
            sa.UUID(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            sa.UUID(),
            sa.ForeignKey("flow_conversation.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("digest", sa.String(), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("result", JSONB(), nullable=False),
    )
    op.create_index("ix_action_plan_id", "action_plan", ["id"])
    op.create_index(
        "ix_action_plan_owner", "action_plan", ["account_id", "user_id", "created_at"]
    )
    op.create_index(
        "ix_action_plan_thread", "action_plan", ["conversation_id", "created_at"]
    )


def downgrade() -> None:
    """Remove only the plan journal. Committed audit records remain."""
    op.drop_table("action_plan")
