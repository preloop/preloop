"""Retain daily database sizes across worker restarts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20270308_database_size"
down_revision = "20270308_provider_prices"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the daily history."""
    op.create_table(
        "database_size_sample",
        sa.Column("id", sa.UUID(), primary_key=True, index=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("day", sa.Date(), nullable=False, unique=True),
        sa.Column("taken_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("total_bytes", sa.BigInteger(), nullable=False),
        sa.Column("budget_bytes", sa.BigInteger(), nullable=False),
        sa.Column("relations", JSONB(), nullable=False),
        sa.Column("gateway_calls", sa.BigInteger()),
    )


def downgrade() -> None:
    """Remove only the daily history."""
    op.drop_table("database_size_sample")
