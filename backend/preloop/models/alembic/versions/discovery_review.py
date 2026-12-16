"""Add scoped reviews and one durable Inbox event per review."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "discovery_review"
down_revision = "discovery_rule"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Keep assignment and review state independent of delivery."""
    op.create_table(
        "discovery_receipt",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "created_at", sa.DateTime, server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime, server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "account_id",
            sa.Uuid,
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("workstation_fingerprint", sa.String(128), nullable=False),
        sa.Column("source_ref", sa.Uuid, nullable=False),
        sa.Column("event_id", sa.Uuid, nullable=False),
        sa.Column("runner", sa.Boolean, nullable=False),
        sa.Column("platform", sa.String(16), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("policy_hash", sa.String(64)),
        sa.Column("observed_at", sa.DateTime(timezone=True)),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "account_id",
            "workstation_fingerprint",
            "source_ref",
            "event_id",
            name="uq_discovery_receipt_event",
        ),
    )
    op.create_index(
        "ix_discovery_receipt_device",
        "discovery_receipt",
        ["account_id", "workstation_fingerprint", "received_at"],
    )
    op.create_table(
        "discovery_review",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "created_at", sa.DateTime, server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime, server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "account_id",
            sa.Uuid,
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "rule_id", sa.Uuid, sa.ForeignKey("discovery_rule.id", ondelete="CASCADE")
        ),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("event_key", sa.String(64), nullable=False),
        sa.Column("agent_kind", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("subject", sa.String(128), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("facts", JSONB, nullable=False),
        *(
            sa.Column(key, sa.Uuid, sa.ForeignKey("user.id", ondelete="SET NULL"))
            for key in ("recipient_id", "opened_by", "closed_by")
        ),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint(
            "account_id", "event_key", name="uq_discovery_review_event"
        ),
    )
    op.create_index(
        "ix_discovery_queue",
        "discovery_review",
        ["account_id", "state", "opened_at", "id"],
    )
    op.create_index(
        "ix_discovery_subject",
        "discovery_review",
        ["account_id", "agent_kind", "kind", "subject"],
    )
    op.create_table(
        "discovery_notice",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "created_at", sa.DateTime, server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime, server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "review_id",
            sa.Uuid,
            sa.ForeignKey("discovery_review.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
    )


def downgrade() -> None:
    """Remove the outbox before its subjects."""
    op.drop_table("discovery_notice")
    op.drop_table("discovery_review")
    op.drop_table("discovery_receipt")
