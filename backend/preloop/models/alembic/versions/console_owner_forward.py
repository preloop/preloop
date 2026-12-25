"""Repair ownership on databases already beyond the console ownership revision."""

from preloop.models.alembic.versions import console_owner_repair

revision = "20270222_console_owner_forward"
down_revision = "20270222_flow_index_forward"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Reuse the schema-scoped repair, preserving existing owners and grants."""
    console_owner_repair.upgrade()


def downgrade() -> None:
    """Leave ownership intact until the owning revision is downgraded."""
