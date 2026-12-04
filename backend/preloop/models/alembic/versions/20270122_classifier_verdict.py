"""Classifier detector verdict cache and per-session segment state (#2760).

``classifier_verdict`` caches one verdict per (account, classifier, config
hash, segment key) so each conversation turn classifies only new segments.
``classifier_segment_state`` records per runtime session which flagged
segments were approved and which already produced a hit. Neither table holds
scanned text, and nothing references them, so the downgrade drops them.

Revision ID: 20270122_classifier_verdict
Revises: 20270121_surviving_row_fks
Create Date: 2026-12-04
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270122_classifier_verdict"
down_revision = "20270121_surviving_row_fks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create both tables."""
    op.create_table(
        "classifier_verdict",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("classifier_name", sa.String(64), nullable=False),
        sa.Column("config_hash", sa.String(64), nullable=False),
        sa.Column("segment_key", sa.String(64), nullable=False),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("category", sa.String(64), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("model_alias", sa.String(255), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "account_id",
            "classifier_name",
            "config_hash",
            "segment_key",
            name="uq_classifier_verdict_segment",
        ),
    )
    op.create_index(
        "ix_classifier_verdict_expires_at", "classifier_verdict", ["expires_at"]
    )
    op.create_table(
        "classifier_segment_state",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("runtime_session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("rule_id", sa.String(255), nullable=False),
        sa.Column("segment_key", sa.String(64), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("hit_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "account_id",
            "runtime_session_id",
            "rule_id",
            "segment_key",
            name="uq_classifier_segment_state",
        ),
    )
    op.create_index(
        "ix_classifier_segment_state_expires_at",
        "classifier_segment_state",
        ["expires_at"],
    )


def downgrade() -> None:
    """Drop both tables; nothing references them."""
    op.drop_index(
        "ix_classifier_segment_state_expires_at",
        table_name="classifier_segment_state",
    )
    op.drop_table("classifier_segment_state")
    op.drop_index("ix_classifier_verdict_expires_at", table_name="classifier_verdict")
    op.drop_table("classifier_verdict")
