"""Durable personal notification timers and receipts."""

import sqlalchemy as sa
from alembic import op

revision = "20270319_notification_delivery"
down_revision = "20270319_runner_mcp"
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
    op.create_index(
        "ix_notification_event_category",
        "notification_event",
        ["account_id", "kind", "due"],
    )
    op.create_table(
        "notification_summary",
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
        sa.Column("kind", sa.String(48), nullable=False),
        sa.Column("batch_id", sa.UUID(), nullable=False),
        sa.Column("due", sa.DateTime()),
        sa.Column("available_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "account_id", "user_id", "kind", name="uq_notification_summary"
        ),
    )
    op.create_index(
        "ix_notification_summary_due",
        "notification_summary",
        ["due", "id"],
        postgresql_where=sa.text("due IS NOT NULL"),
    )
    op.create_table(
        "notification_delivery",
        sa.Column("summary_id", sa.UUID()),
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
        "ix_notification_members",
        "notification_delivery",
        ["summary_id", "channel"],
        postgresql_where=sa.text("summary_id IS NOT NULL"),
    )
    op.create_index(
        "ix_notification_lane",
        "notification_delivery",
        ["channel", "due", "id"],
        postgresql_where=sa.text("due IS NOT NULL AND summary_id IS NULL"),
    )
    op.create_index(
        "ix_notification_due",
        "notification_delivery",
        ["due", "id"],
        postgresql_where=sa.text("due IS NOT NULL AND summary_id IS NULL"),
    )


def downgrade() -> None:
    """Remove only notification receipts."""
    op.drop_table("notification_event", if_exists=True)
    op.drop_table("notification_delivery")
    op.drop_table("notification_summary", if_exists=True)
