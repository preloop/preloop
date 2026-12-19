"""Store scoped work selections and one receipt per selected target.

Revision ID: work_36
Revises: work_09

A selection freezes the targets a person previewed (with the revision each
one had) so applying it later acts on exactly those rows, never on arrivals.
Items carry the preview outcome and, after apply, the receipt for that row.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "work_36"
down_revision = "work_09"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the selection and item tables."""
    op.create_table(
        "work_selection",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "account_id",
            UUID(as_uuid=True),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "actor_user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("query_hash", sa.String(64), nullable=False),
        sa.Column("filters", JSONB, nullable=False, server_default="{}"),
        sa.Column("state", sa.String(16), nullable=False, server_default="previewed"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('run', 'flow', 'runner')", name="ck_work_selection_kind"
        ),
        sa.CheckConstraint(
            "state IN ('previewed', 'applying', 'applied')",
            name="ck_work_selection_state",
        ),
    )
    op.create_index(
        "ix_work_selection_account_created",
        "work_selection",
        ["account_id", "created_at"],
    )
    op.create_table(
        "work_selection_item",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "selection_id",
            UUID(as_uuid=True),
            sa.ForeignKey("work_selection.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("target_id", UUID(as_uuid=True), nullable=False),
        sa.Column("revision", sa.String(64), nullable=True),
        sa.Column("name", sa.String(300), nullable=True),
        sa.Column("subject", sa.String(500), nullable=True),
        sa.Column("preview_outcome", sa.String(16), nullable=False),
        sa.Column("preview_reason", sa.String(64), nullable=True),
        sa.Column("apply_outcome", sa.String(16), nullable=True),
        sa.Column("apply_reason", sa.String(64), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "selection_id", "target_id", name="uq_work_selection_item_target"
        ),
    )
    op.create_index(
        "ix_work_selection_item_selection_position",
        "work_selection_item",
        ["selection_id", "position"],
    )


def downgrade() -> None:
    """Drop the selection tables."""
    op.drop_index(
        "ix_work_selection_item_selection_position", table_name="work_selection_item"
    )
    op.drop_table("work_selection_item")
    op.drop_index("ix_work_selection_account_created", table_name="work_selection")
    op.drop_table("work_selection")
