"""Claude organizations connected to the Anthropic gateway.

Revision ID: 20270108_claude_org_connection
Revises: 20270108_user_guide_preference
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270108_claude_org_connection"
down_revision = "20270108_user_guide_preference"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create claude_org_connection."""
    op.create_table(
        "claude_org_connection",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("claude_organization_uuid", sa.String(64), nullable=False),
        sa.Column(
            "api_key_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("api_key.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "allowed_email_domains",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.UniqueConstraint(
            "account_id",
            "claude_organization_uuid",
            name="uq_claude_org_connection_account_org",
        ),
        sa.UniqueConstraint("api_key_id", name="uq_claude_org_connection_api_key"),
    )
    op.create_index(
        "ix_claude_org_connection_account_id",
        "claude_org_connection",
        ["account_id"],
    )


def downgrade() -> None:
    """Drop claude_org_connection."""
    op.drop_index(
        "ix_claude_org_connection_account_id", table_name="claude_org_connection"
    )
    op.drop_table("claude_org_connection")
