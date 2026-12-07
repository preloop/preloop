"""Claude organization device: stateless flag from the plugin report.

Revision ID: 20270129_claude_device_stateless
Revises: 20270128_claude_seat_ownership

``stateless`` is true when the device's latest plugin report said the plugin
runs without a writable data directory (read-only or ephemeral environment,
issue #2870). Each report overwrites it.
"""

import sqlalchemy as sa
from alembic import op

revision = "20270129_claude_device_stateless"
down_revision = "20270128_claude_seat_ownership"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the stateless column."""
    op.add_column(
        "claude_org_device",
        sa.Column(
            "stateless",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    """Drop the stateless column."""
    op.drop_column("claude_org_device", "stateless")
