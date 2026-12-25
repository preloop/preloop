"""Retire flows without deleting their history.

Revision ID: work_37
Revises: work_36

``retired_at`` marks a flow that no start path may run again; its runs,
receipts and references stay. ``retired_by`` survives the user's removal as
NULL. The index serves the default lists, which leave retired flows out.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "work_37"
down_revision = "work_36"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the nullable retirement columns (no table rewrite) and the index."""
    op.add_column(
        "flow", sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "flow",
        sa.Column(
            "retired_by",
            UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="SET NULL", name="fk_flow_retired_by"),
            nullable=True,
        ),
    )
    op.create_index("ix_flow_account_retired", "flow", ["account_id", "retired_at"])


def downgrade() -> None:
    """Drop the retirement columns."""
    op.drop_index("ix_flow_account_retired", table_name="flow")
    op.drop_constraint("fk_flow_retired_by", "flow", type_="foreignkey")
    op.drop_column("flow", "retired_by")
    op.drop_column("flow", "retired_at")
