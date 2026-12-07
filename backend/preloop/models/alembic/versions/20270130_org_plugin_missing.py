"""Record seats whose Claude organization plugin could not run (#2872).

Chains onto ``20270130_org_evidence_merge`` so the stateless-device flag and
the extension-load-evidence table stay on the same head as this table.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20270130_org_plugin_missing"
down_revision = "20270130_org_evidence_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the per-seat install failure table."""
    op.create_table(
        "claude_org_plugin_install_failure",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "connection_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("claude_org_connection.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("host_ref", sa.String(64), nullable=False),
        sa.Column("reason", sa.String(16), nullable=False),
        sa.Column("claude_code_version", sa.String(32), nullable=True),
        sa.Column("report_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "connection_id", "host_ref", name="uq_claude_org_plugin_install_host"
        ),
        sa.CheckConstraint(
            "reason IN ('read_only','not_installed')",
            name="ck_claude_org_plugin_install_reason",
        ),
    )
    op.create_index(
        "ix_claude_org_plugin_install_failure_account_id",
        "claude_org_plugin_install_failure",
        ["account_id"],
    )
    op.create_index(
        "ix_claude_org_plugin_install_connection_seen",
        "claude_org_plugin_install_failure",
        ["connection_id", "last_seen_at"],
    )


def downgrade() -> None:
    """Drop the table."""
    op.drop_index(
        "ix_claude_org_plugin_install_connection_seen",
        table_name="claude_org_plugin_install_failure",
    )
    op.drop_index(
        "ix_claude_org_plugin_install_failure_account_id",
        table_name="claude_org_plugin_install_failure",
    )
    op.drop_table("claude_org_plugin_install_failure")
