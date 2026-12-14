"""Record classifier name, category, latency and cache hit on policy hits."""

import sqlalchemy as sa
from alembic import op

revision = "20270218_notice_hit_classifier"
down_revision = "20270217_run_monitor"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Nullable metadata columns; existing hits and old writers leave them null."""
    op.add_column(
        "policy_notice_hit",
        sa.Column("classifier_name", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "policy_notice_hit",
        sa.Column("classifier_category", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "policy_notice_hit",
        sa.Column("classifier_latency_ms", sa.Integer(), nullable=True),
    )
    op.add_column(
        "policy_notice_hit",
        sa.Column("classifier_cache_hit", sa.Boolean(), nullable=True),
    )


def downgrade() -> None:
    """Drop the classifier metadata columns."""
    op.drop_column("policy_notice_hit", "classifier_cache_hit")
    op.drop_column("policy_notice_hit", "classifier_latency_ms")
    op.drop_column("policy_notice_hit", "classifier_category")
    op.drop_column("policy_notice_hit", "classifier_name")
