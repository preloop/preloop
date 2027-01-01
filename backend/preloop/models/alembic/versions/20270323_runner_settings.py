"""Keep local runner names stable and fence replaced settings."""

import sqlalchemy as sa
from alembic import op

revision = "20270323_runner_settings"
down_revision = "20270322_velocity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Existing registrations use their original name and v1 wire format."""
    op.add_column("mcp_server", sa.Column("runner_local_name", sa.String(63)))
    op.add_column("mcp_server", sa.Column("runner_revision", sa.UUID()))


def downgrade() -> None:
    """Remove local update metadata."""
    op.drop_column("mcp_server", "runner_revision")
    op.drop_column("mcp_server", "runner_local_name")
