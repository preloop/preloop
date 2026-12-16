"""Track repository subscription and last delivery independently."""

import sqlalchemy as sa
from alembic import op

revision = "work_28"
down_revision = "20270218_console_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Store evidence only after a check or an authenticated event."""
    op.create_table(
        "tracker_hook_receipt",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column(
            "tracker_id",
            sa.UUID,
            sa.ForeignKey("tracker.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "project_id",
            sa.UUID,
            sa.ForeignKey("project.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("subscription", sa.String(24), nullable=False),
        sa.Column("checked_at", sa.DateTime),
        sa.Column("delivered_at", sa.DateTime),
        sa.Column("delivery_ref", sa.String(64)),
        sa.Column("event", sa.String(100)),
        sa.Column(
            "created_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("tracker_id", "project_id"),
    )


def downgrade() -> None:
    """Remove repository evidence."""
    op.drop_table("tracker_hook_receipt")
