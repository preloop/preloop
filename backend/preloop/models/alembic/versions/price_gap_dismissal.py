"""Let each person dismiss an unpriced-model advisory for themselves."""

import sqlalchemy as sa
from alembic import op

revision = "price_gap_dismissal"
down_revision = "delivery_definition"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add per-person price gap dismissals; usage rows are not touched."""
    op.create_table(
        "price_gap_dismissal",
        sa.Column("id", sa.UUID, primary_key=True),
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
        sa.Column("item_id", sa.String(255), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("dismissed_through", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "account_id",
            "user_id",
            "item_id",
            name="uq_price_gap_dismissal_account_user_item",
        ),
    )
    op.create_index(
        "ix_price_gap_dismissal_account_id", "price_gap_dismissal", ["account_id"]
    )


def downgrade() -> None:
    """Drop the dismissals; every gap shows again."""
    op.drop_index("ix_price_gap_dismissal_account_id", "price_gap_dismissal")
    op.drop_table("price_gap_dismissal")
