"""Restore the policy review queue on previously upgraded console databases."""

from preloop.models.alembic.versions import console_policy_repair

revision = "console_proposal_backfill"
down_revision = "agent_access_request"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Check again for databases already beyond the preference repair."""
    console_policy_repair.upgrade()


def downgrade() -> None:
    """Keep proposals until the owning policy migration is downgraded."""
