"""Claude organization plugin policy and device report columns.

Revision ID: 20270127_claude_org_policy
Revises: 20270126_claude_org_device

Rollback note: rows the plugin reported are ordinary ``discovered_extension``
rows and age out with the 90-day purge. To remove them at once, delete the
rows whose ``workstation_fingerprint`` is a ``claude_org_device``
``plugin_device_ref`` before downgrading ``20270126_claude_org_device``.
"""

import sqlalchemy as sa
from alembic import op

revision = "20270127_claude_org_policy"
down_revision = "20270126_claude_org_device"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the connection policy and the device report columns."""
    op.add_column(
        "claude_org_connection",
        sa.Column(
            "bootstrap_mode", sa.String(8), nullable=False, server_default="auto"
        ),
    )
    op.add_column(
        "claude_org_connection",
        sa.Column(
            "hook_fail_mode", sa.String(8), nullable=False, server_default="open"
        ),
    )
    op.add_column(
        "claude_org_connection",
        sa.Column(
            "allow_device_opt_out",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.add_column(
        "claude_org_connection",
        sa.Column(
            "decision_max_age_seconds",
            sa.Integer(),
            nullable=False,
            server_default="86400",
        ),
    )
    op.create_check_constraint(
        "ck_claude_org_connection_bootstrap_mode",
        "claude_org_connection",
        "bootstrap_mode IN ('off','offer','auto')",
    )
    op.create_check_constraint(
        "ck_claude_org_connection_hook_fail_mode",
        "claude_org_connection",
        "hook_fail_mode IN ('open','closed')",
    )
    op.add_column(
        "claude_org_device",
        sa.Column("bootstrap_changed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "claude_org_device",
        sa.Column("decision_revision", sa.String(80), nullable=True),
    )


def downgrade() -> None:
    """Drop the columns."""
    op.drop_column("claude_org_device", "decision_revision")
    op.drop_column("claude_org_device", "bootstrap_changed_at")
    op.drop_constraint(
        "ck_claude_org_connection_hook_fail_mode", "claude_org_connection"
    )
    op.drop_constraint(
        "ck_claude_org_connection_bootstrap_mode", "claude_org_connection"
    )
    for column in (
        "decision_max_age_seconds",
        "allow_device_opt_out",
        "hook_fail_mode",
        "bootstrap_mode",
    ):
        op.drop_column("claude_org_connection", column)
