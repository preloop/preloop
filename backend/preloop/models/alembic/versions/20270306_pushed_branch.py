"""Queue branches that interactive sessions pushed for a pull request lookup."""

import sqlalchemy as sa
from alembic import op

revision = "20270306_pushed_branch"
down_revision = "20270307_notification_switches"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add one empty table. No existing row changes."""
    op.create_table(
        "pushed_branch",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "runtime_session_id",
            sa.Uuid(),
            sa.ForeignKey("runtime_session.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("activity_id", sa.Uuid(), nullable=False),
        sa.Column("host", sa.String(255), nullable=False),
        sa.Column("repo", sa.String(300), nullable=False),
        sa.Column("branch", sa.String(255), nullable=False),
        sa.Column("pushed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "runtime_session_id", "host", "repo", "branch", name="uq_pushed_branch"
        ),
    )
    op.create_index("ix_pushed_branch_due", "pushed_branch", ["due_at"])
    op.create_index(
        "ix_pushed_branch_lookup",
        "pushed_branch",
        ["account_id", "host", "repo", "branch"],
    )


def downgrade() -> None:
    """Drop the queue. Confirmed links live on the recorded tool calls."""
    op.drop_table("pushed_branch")
