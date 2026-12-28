"""Separate administrator consent for pinned dependency sources."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "review_context_grant"
down_revision = "20270315_rest_api_base_urls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Start with no authorized sources, including existing review flows."""
    op.create_table(
        "review_context_grant",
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
            "flow_id",
            sa.UUID(),
            sa.ForeignKey("flow.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "granted_by_user_id",
            sa.UUID(),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
        ),
        sa.Column("scope", postgresql.JSONB(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column(
            "revoked_by_user_id",
            sa.UUID(),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
        ),
    )
    op.create_index("ix_review_context_grant_id", "review_context_grant", ["id"])
    op.create_index(
        "uq_review_context_grant_active",
        "review_context_grant",
        ["flow_id"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )

    op.create_table(
        "review_context_receipt",
        sa.Column(
            "id",
            sa.UUID(),
            sa.ForeignKey("flow_execution.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "grant_id",
            sa.UUID(),
            sa.ForeignKey("review_context_grant.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("digest", sa.String(64), nullable=False),
    )


def downgrade() -> None:
    """Remove the grant table without touching execution bindings."""
    op.drop_table("review_context_receipt")
    op.drop_table("review_context_grant")
