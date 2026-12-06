"""Inventory-only runners enrolled by a Claude organization bootstrap.

Revision ID: 20270127_runner_org_source
Revises: 20270127_claude_org_policy

Rollback: the downgrade deletes every ``claude_org`` runner first, so their
credentials stop working and the devices remove themselves at their next
poll (revoked credential rule, issue #2866).
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270127_runner_org_source"
down_revision = "20270127_claude_org_policy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add enrollment_source and claude_org_device_id to flow_runner."""
    op.add_column(
        "flow_runner",
        sa.Column(
            "enrollment_source",
            sa.String(length=16),
            nullable=False,
            server_default="user",
        ),
    )
    op.create_check_constraint(
        "ck_flow_runner_enrollment_source",
        "flow_runner",
        "enrollment_source IN ('user', 'claude_org')",
    )
    op.add_column(
        "flow_runner",
        sa.Column("claude_org_device_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_flow_runner_claude_org_device",
        "flow_runner",
        "claude_org_device",
        ["claude_org_device_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    """Delete inventory-only runners, then drop the columns."""
    op.execute("DELETE FROM flow_runner WHERE enrollment_source = 'claude_org'")
    op.drop_constraint(
        "fk_flow_runner_claude_org_device", "flow_runner", type_="foreignkey"
    )
    op.drop_column("flow_runner", "claude_org_device_id")
    op.drop_constraint("ck_flow_runner_enrollment_source", "flow_runner", type_="check")
    op.drop_column("flow_runner", "enrollment_source")
