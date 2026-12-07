"""Merge the device stateless and extension load evidence revisions."""

revision = "20270130_org_evidence_merge"
down_revision = (
    "20270129_claude_device_stateless",
    "20270129_extension_load_evidence",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
