"""Fit the price prefix and a full 255-character alias in a dismissal."""

import sqlalchemy as sa
from alembic import op

revision = "price_gap_item_id_width"
down_revision = "agent_usage_unpriced"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Widen the existing per-person key without changing any dismissal."""
    op.alter_column(
        "price_gap_dismissal",
        "item_id",
        existing_type=sa.String(255),
        type_=sa.String(261),
    )


def downgrade() -> None:
    """Refuse to narrow if any id would lose characters, even trailing spaces."""
    guard = "ck_price_gap_dismissal_item_id_fits_255"
    op.create_check_constraint(
        guard, "price_gap_dismissal", "char_length(item_id) <= 255"
    )
    op.alter_column(
        "price_gap_dismissal",
        "item_id",
        existing_type=sa.String(261),
        type_=sa.String(255),
    )
    op.drop_constraint(guard, "price_gap_dismissal", type_="check")
