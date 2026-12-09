"""Merge subscription identity and quota-window migrations."""

revision = "20270213_sub_id_quota_merge"
down_revision = ("20270212_login_merge_identity", "20270211_seat_quota_windows")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Join the subscription identity and seat quota migration branches."""


def downgrade() -> None:
    """Recreate the two independent migration heads."""
