"""Keep-warm state of local models (#2779).

One row per local model the keep-warm ping has tried: the in-flight lease
that bounds pings to one per model, and the last success and failure. No
prompt or reply text.

Revision ID: 20270124_local_model_keep_warm
Revises: 20270124_session_summary_failure
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270124_local_model_keep_warm"
down_revision = "20270124_session_summary_failure"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the table."""
    op.create_table(
        "local_model_keep_warm",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "ai_model_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("ai_model.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "lease_until",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="Set while a ping is in flight; expires if the pinger dies",
        ),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_failure_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "last_failure_reason",
            sa.String(64),
            nullable=True,
            comment="Reason code, never text",
        ),
        sa.Column(
            "last_latency_ms",
            sa.Integer(),
            nullable=True,
            comment="Wall time of the last ping",
        ),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "ai_model_id", name="local_model_keep_warm_ai_model_id_key"
        ),
    )
    op.create_index("ix_local_model_keep_warm_id", "local_model_keep_warm", ["id"])
    op.create_index(
        "ix_local_model_keep_warm_account_id", "local_model_keep_warm", ["account_id"]
    )


def downgrade() -> None:
    """Drop the table."""
    op.drop_table("local_model_keep_warm")
