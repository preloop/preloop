"""Supply status coverage to consoles already past the inserted repair."""

from preloop.models.alembic.versions import console_zero_repair

revision = "20270223_console_zero_forward"
down_revision = "20270222_console_key_forward"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Validate and repair the covering index under the original lock limits."""
    console_zero_repair.upgrade()


def downgrade() -> None:
    """Leave coverage intact until the published revision restores its index."""
