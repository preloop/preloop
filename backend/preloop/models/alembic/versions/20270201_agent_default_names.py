"""Store the naming identity for new agent enrollments and candidates."""

import sqlalchemy as sa
from alembic import op

revision = "20270201_agent_default_names"
down_revision = "20270131_org_runner_owner"
branch_labels = None
depends_on = None

_COLUMNS = {
    "managed_agent": (
        sa.Column("enrollment_os_user", sa.String(128)),
        sa.Column("name_is_default", sa.Boolean()),
    ),
    "discovered_agent_candidate": (
        sa.Column("display_name", sa.String(255)),
        sa.Column("hostname", sa.String(128)),
        sa.Column("os_user", sa.String(128)),
    ),
    "claude_org_device": (
        sa.Column("enrollment_hostname", sa.String(128)),
        sa.Column("enrollment_os_user", sa.String(128)),
    ),
}


def upgrade() -> None:
    """Store naming metadata without rewriting existing names."""
    for table, columns in _COLUMNS.items():
        for column in columns:
            op.add_column(table, column)


def downgrade() -> None:
    """Remove naming metadata."""
    for table, columns in _COLUMNS.items():
        for column in reversed(columns):
            op.drop_column(table, column.name)
