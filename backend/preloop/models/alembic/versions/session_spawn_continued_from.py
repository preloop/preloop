"""Link a continued worker invocation to the one that asked."""

import sqlalchemy as sa
from alembic import op

revision = "20270310_spawn_continued"
down_revision = "20270309_activity_feed_idx"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the link; existing invocations continue nothing."""
    op.add_column(
        "session_spawn",
        sa.Column(
            "continued_from_id",
            sa.UUID(),
            sa.ForeignKey("session_spawn.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_session_spawn_continued_from_id",
        "session_spawn",
        ["continued_from_id"],
    )


def downgrade() -> None:
    """Remove the link."""
    op.drop_index("ix_session_spawn_continued_from_id", table_name="session_spawn")
    op.drop_column("session_spawn", "continued_from_id")
