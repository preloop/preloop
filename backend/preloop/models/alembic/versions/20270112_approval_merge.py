"""Join approval history retention and session-bound decisions."""

revision = "20270112_approval_merge"
down_revision = (
    "20270111_keep_approval_history",
    "20270111_approval_session_digest",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Join both approval revisions after their DDL has run."""


def downgrade() -> None:
    """Restore both predecessor heads."""
