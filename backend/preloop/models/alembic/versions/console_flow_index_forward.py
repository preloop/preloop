"""Repair databases that reached the console revisions before the flow index."""

from preloop.models.alembic.versions import console_flow_index

revision = "20270222_flow_index_forward"
down_revision = "20270221_console_sign_in_forward"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Reuse the original schema, validity and concurrent build checks."""
    console_flow_index.upgrade()


def downgrade() -> None:
    """Only the owning revision removes the index."""
