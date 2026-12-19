"""Save a caller's creation receipt atomically with the flow."""

import sqlalchemy as sa
from alembic import op

revision = "flow_creation"
down_revision = "extension_decision_revision"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add request uniqueness and retain a tombstone if the flow is deleted."""
    op.create_table(
        "flow_creation",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column(
            "account_id",
            sa.UUID,
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.UUID,
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("request_id", sa.UUID, nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("flow_id", sa.UUID, sa.ForeignKey("flow.id", ondelete="SET NULL")),
        sa.Column(
            "created_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "account_id", "user_id", "request_id", name="uq_flow_creation_request"
        ),
    )
    op.create_index("ix_flow_creation_flow_id", "flow_creation", ["flow_id"])


def downgrade() -> None:
    """Drop creation receipts without changing any flows."""
    op.drop_table("flow_creation")
