"""Separate policy review from tool execution approval."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20270218_policy_proposals"
down_revision = "20270217_tool_set_rules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Store the base fingerprint, reviewed patch and human decision."""
    op.create_table(
        "policy_proposal",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("author", sa.String(64), nullable=False),
        sa.Column("base_digest", sa.String(64), nullable=False),
        *(
            sa.Column(key, JSONB(), nullable=False)
            for key in ("proposer", "patch", "review")
        ),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("decided_by", sa.Uuid()),
        *(
            sa.Column(key, sa.DateTime(), server_default=sa.func.now(), nullable=False)
            for key in ("created_at", "updated_at")
        ),
    )
    op.create_index(
        "ix_policy_queue", "policy_proposal", ["account_id", "status", "expires_at"]
    )
    op.create_index(
        "ix_policy_author", "policy_proposal", ["account_id", "author", "created_at"]
    )


def downgrade() -> None:
    """Remove policy review data."""
    op.drop_table("policy_proposal")
