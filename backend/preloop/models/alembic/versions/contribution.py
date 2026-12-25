"""Keep the reviewed public request and its receipts private."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "contribution"
down_revision = "discovery_review"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the owner and thread journals without changing existing grants."""
    op.create_table(
        "contribution",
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
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revision", sa.String(), nullable=False),
        sa.Column("review", JSONB(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("result", JSONB(), nullable=False),
    )
    op.create_index("ix_contribution_id", "contribution", ["id"])
    op.create_index(
        "ix_contribution_owner", "contribution", ["account_id", "user_id", "updated_at"]
    )
    op.create_index(
        "ix_contribution_thread",
        "contribution",
        ["conversation_id", "confirmed_at", "id"],
    )


def downgrade() -> None:
    """Remove private drafts and receipts."""
    op.drop_table("contribution")
