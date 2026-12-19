"""Repair service key columns on consoles already past the inserted revisions."""

from preloop.models.alembic.versions import console_key_repair

revision = "20270222_console_key_forward"
down_revision = "20270222_console_owner_forward"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Preserve existing grants and headers and reject incompatible definitions."""
    console_key_repair.upgrade()


def downgrade() -> None:
    """Leave service grants and their interpretation to the owning revision."""
