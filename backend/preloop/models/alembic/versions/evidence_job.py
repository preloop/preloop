"""Store signed evidence commitments until cancellation or retrieval."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "evidence_job"
down_revision = "action_receipts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the expiring job table."""
    op.create_table(
        "evidence_job",
        sa.Column("id", sa.UUID, primary_key=True, index=True),
        sa.Column(
            "account_id",
            sa.UUID,
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.UUID,
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("operator_id", sa.UUID),
        sa.Column("expires_at", sa.DateTime(timezone=True), index=True, nullable=False),
        sa.Column("selection", JSONB, nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("signature", JSONB, nullable=False),
        sa.Column(
            "created_at", sa.DateTime, server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime, server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    """Drop the temporary commitments."""
    op.drop_table("evidence_job")
