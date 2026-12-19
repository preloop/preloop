"""Restore the policy review queue and tool set presets on previously upgraded console databases."""

from preloop.models.alembic.versions import console_policy_repair, console_set_repair

revision = "console_proposal_backfill"
down_revision = "agent_access_request"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Check again for databases already beyond the preference repair."""
    console_policy_repair.upgrade()
    console_set_repair.upgrade()


def downgrade() -> None:
    """Keep data until the owning main revisions are downgraded."""
