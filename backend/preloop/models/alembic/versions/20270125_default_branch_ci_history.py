"""Track default-branch CI transitions.

Revision ID: 20270125_default_branch_ci
Revises: 20270124_local_model_keep_warm
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270125_default_branch_ci"
down_revision = "20270124_local_model_keep_warm"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the transition table and repository history index."""
    op.create_table(
        "default_branch_ci_transition",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "tracker_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tracker.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("repository", sa.String(512), nullable=False),
        sa.Column("branch", sa.String(255), nullable=False),
        sa.Column("head_sha", sa.String(64)),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_default_branch_ci_transition_id", "default_branch_ci_transition", ["id"]
    )
    op.create_index(
        "ix_default_branch_ci_repo_time",
        "default_branch_ci_transition",
        ["tracker_id", "repository", "observed_at"],
        unique=True,
    )


def downgrade() -> None:
    """Remove captured CI history."""
    op.drop_table("default_branch_ci_transition")
