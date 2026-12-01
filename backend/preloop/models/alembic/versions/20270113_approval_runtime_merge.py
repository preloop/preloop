"""Join the published approval merge with flow runtime attempts."""

revision = "20270113_approval_runtime_merge"
down_revision = ("20270112_approval_merge", "20270111_flow_runtime_attempt")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Join both predecessor heads."""


def downgrade() -> None:
    """Restore both predecessor heads."""
