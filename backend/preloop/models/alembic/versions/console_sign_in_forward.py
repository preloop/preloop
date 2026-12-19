"""Repair databases that reached the price gap revision before sign-in recovery."""

from preloop.models.alembic.versions import console_sign_in_repair

revision = "20270221_console_sign_in_forward"
down_revision = "price_gap_item_id_width"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Reuse the active-schema check and the original nullable column upgrade."""
    console_sign_in_repair.upgrade()


def downgrade() -> None:
    """The upstream sign-in revision owns the column and existing diagnostics."""
