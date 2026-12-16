"""Store the last observed operational count in each scoped time bucket."""

import sqlalchemy as sa
from alembic import op

revision = "briefing_snapshot"
down_revision = "console_views"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Start with no history. Current counts cannot describe earlier buckets."""
    op.create_table(
        "briefing_snapshot",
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
        ),
        sa.Column("scope", sa.String(64), nullable=False),
        sa.Column("metric", sa.String(48), nullable=False),
        sa.Column("bucket", sa.DateTime, nullable=False),
        sa.Column("observed_at", sa.DateTime, nullable=False),
        sa.Column("value", sa.BigInteger, nullable=False),
        sa.UniqueConstraint(
            "account_id", "scope", "metric", "bucket", name="uq_briefing_sample"
        ),
    )


def downgrade() -> None:
    """Drop only the operational samples."""
    op.drop_table("briefing_snapshot")
