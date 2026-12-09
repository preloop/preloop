"""Merge subscription seats and agent state revisions."""

revision = "20270210_sub_agent_merge"
down_revision = (
    "20270209_provider_seats_merge",
    "20270208_agent_state_merge",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
