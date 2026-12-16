"""Reserve hosted reviewer events per account, repository and event."""

import sqlalchemy as sa
from alembic import op

revision = "work_31"
down_revision = "work_13"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the transactional review event reservation table."""
    op.create_table(
        "review_scope",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column(
            "account_id",
            sa.UUID,
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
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
        sa.Column("event", sa.String(64), nullable=False),
        sa.Column(
            "flow_id",
            sa.UUID,
            sa.ForeignKey("flow.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("request_id", sa.UUID, nullable=False),
        sa.Column("created_by", sa.UUID, sa.ForeignKey("user.id", ondelete="SET NULL")),
        sa.Column(
            "created_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "account_id",
            "tracker_id",
            "project_id",
            "event",
            name="uq_review_scope_event",
        ),
    )
    op.create_index("ix_review_scope_account_id", "review_scope", ["account_id"])
    op.create_index("ix_review_scope_flow_id", "review_scope", ["flow_id"])


def downgrade() -> None:
    """Remove reviewer event reservations."""
    op.drop_table("review_scope")
