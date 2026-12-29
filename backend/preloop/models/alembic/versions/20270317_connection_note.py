"""Store the account note that MCP clients receive when they connect."""

import sqlalchemy as sa
from alembic import op

revision = "20270317_connection_note"
down_revision = "20270316_ext_risk_check"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add an empty note. Clients see no change until somebody writes one."""
    op.add_column("account", sa.Column("mcp_connection_note", sa.Text(), nullable=True))


def downgrade() -> None:
    """Remove the note."""
    op.drop_column("account", "mcp_connection_note")
