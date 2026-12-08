"""Credit Claude organization runners to the member their seat claimed.

A bootstrapped Claude organization device used to register its
inventory-only runner to the connecting admin unless the seat was verified.
The member whose email the seat claimed is now the owner (the admin stays
the fallback when no active member matches), so runners that already exist
are re-credited the same way. Rejected seats keep the admin.

Downgrade leaves the data as it is: the old attribution is not recoverable
and the new one is still correct for the older code.
"""

from alembic import op

revision = "20270131_org_runner_owner"
down_revision = "20270130_org_plugin_missing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Point each organization runner at its seat's active member."""
    op.execute(
        """
        UPDATE flow_runner AS r
        SET registered_by_user_id = d.member_user_id
        FROM claude_org_device AS d
        JOIN "user" AS u ON u.id = d.member_user_id
        WHERE r.claude_org_device_id = d.id
          AND r.enrollment_source = 'claude_org'
          AND d.identity_state <> 'rejected'
          AND u.is_active
          AND u.account_id = d.account_id
          AND r.registered_by_user_id IS DISTINCT FROM d.member_user_id
        """
    )


def downgrade() -> None:
    """Nothing to undo; see the module docstring."""
