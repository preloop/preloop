"""Invalidate pending note reviews on every change, including a change back."""

import sqlalchemy as sa
from alembic import op

revision = "20270319_note_revision"
down_revision = "20270318_run_principal_idx"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Existing notes start with a null revision until first edited."""
    op.add_column("account", sa.Column("mcp_note_revision", sa.UUID(), nullable=True))


def downgrade() -> None:
    """Keep the text of the note."""
    op.drop_column("account", "mcp_note_revision")
