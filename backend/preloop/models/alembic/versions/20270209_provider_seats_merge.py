"""Merge agent default names and provider subscription revisions."""

revision = "20270209_provider_seats_merge"
down_revision = (
    "20270201_agent_default_names",
    "20270208_provider_subscriptions",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
