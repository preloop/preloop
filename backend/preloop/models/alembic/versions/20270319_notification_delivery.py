"""Durable personal notification timers and receipts."""

import sqlalchemy as sa
from alembic import op

revision = "20270319_notification_delivery"
down_revision = "20270319_proposal_notices"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add an empty queue. Existing requests are never backfilled."""
    op.create_table(
        "notification_event",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "account_id",
            sa.UUID(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("item", sa.String(320), nullable=False),
        sa.Column("kind", sa.String(48), nullable=False),
        sa.Column("phase", sa.String(80), nullable=False),
        sa.Column("due", sa.DateTime(), nullable=False),
        sa.Column("cursor", sa.UUID()),
        sa.Column("recipient", sa.UUID()),
        sa.UniqueConstraint(
            "account_id", "item", "phase", name="uq_notification_event"
        ),
    )
    op.create_index("ix_notification_event_due", "notification_event", ["due", "id"])
    op.create_table(
        "notification_delivery",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "account_id",
            sa.UUID(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.UUID(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("item", sa.String(320), nullable=False),
        sa.Column("kind", sa.String(48), nullable=False),
        sa.Column("phase", sa.String(80), nullable=False),
        sa.Column("channel", sa.String(80), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(64)),
        sa.Column("due", sa.DateTime()),
        sa.Column("expires", sa.DateTime()),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.UniqueConstraint(
            "account_id",
            "item",
            "user_id",
            "channel",
            "phase",
            name="uq_notification_destination",
        ),
    )
    op.create_index(
        "ix_notification_due",
        "notification_delivery",
        ["due", "id"],
        postgresql_where=sa.text("due IS NOT NULL"),
    )


def downgrade() -> None:
    """Remove only notification receipts."""
    op.drop_table("notification_event", if_exists=True)
    op.drop_table("notification_delivery")
