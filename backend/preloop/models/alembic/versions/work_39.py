"""Version runner scheduling settings and retire runners.

Revision ID: work_39
Revises: work_37

``revision`` increases with every scheduling, consent, capacity or pause
change, so a bulk action previewed against one setting can tell that it
changed before apply. ``retired_at`` stops new leases and refuses the
runner's reconnects once its assigned work has finished.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "work_39"
down_revision = "work_37"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the revision (constant default, no rewrite) and retirement columns."""
    op.add_column(
        "flow_runner",
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "flow_runner",
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "flow_runner",
        sa.Column(
            "retired_by",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "user.id", ondelete="SET NULL", name="fk_flow_runner_retired_by"
            ),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_flow_runner_account_retired", "flow_runner", ["account_id", "retired_at"]
    )


def downgrade() -> None:
    """Drop the runner revision and retirement columns."""
    op.drop_index("ix_flow_runner_account_retired", table_name="flow_runner")
    op.drop_constraint("fk_flow_runner_retired_by", "flow_runner", type_="foreignkey")
    op.drop_column("flow_runner", "retired_by")
    op.drop_column("flow_runner", "retired_at")
    op.drop_column("flow_runner", "revision")
