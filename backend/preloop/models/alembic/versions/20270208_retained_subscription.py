"""Preserve subscription ownership when an operator offboards an agent."""

import sqlalchemy as sa
from alembic import op

revision = "20270208_retained_subscription"
down_revision = "20270131_org_runner_owner"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Track operator-retained subscription ownership on archived agents."""
    op.add_column(
        "managed_agent",
        sa.Column(
            "retains_subscription_ownership",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    """Remove retained subscription ownership."""
    op.drop_column("managed_agent", "retains_subscription_ownership")
