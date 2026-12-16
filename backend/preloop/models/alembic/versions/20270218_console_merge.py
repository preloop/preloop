"""Join console preferences, management holds and session bindings."""

revision = "20270218_console_merge"
down_revision = ("20270218_console_preference", "agent_holds", "work_16")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Join the three independent branches without changing their tables."""


def downgrade() -> None:
    """Restore the independent heads."""
