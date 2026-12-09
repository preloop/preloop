"""Merge agent default names and retained subscription ownership."""

revision = "20270208_agent_state_merge"
down_revision = (
    "20270201_agent_default_names",
    "20270208_retained_subscription",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Join the two independent changes to the agent registry."""


def downgrade() -> None:
    """Return to the two parent revisions."""
