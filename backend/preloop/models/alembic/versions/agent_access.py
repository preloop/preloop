"""Keep a scoped agent selection and an idempotent issuance receipt."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "agent_access"
down_revision = "contribution_quota"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the journal without changing existing agents or credentials."""
    op.create_table(
        "agent_access",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column(
            "account_id",
            sa.UUID,
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.UUID, nullable=False),
        sa.Column("operation_id", sa.UUID, nullable=False),
        sa.Column("agent_id", sa.UUID, unique=True),
        sa.Column("tool_set_id", sa.UUID, unique=True),
        sa.Column("credential_id", sa.UUID),
        sa.Column("issued_at", sa.DateTime),
        sa.Column("previous_credential_id", sa.UUID),
        sa.Column("revision", sa.String(64)),
        sa.Column("scope_revision", sa.String(64)),
        sa.Column("selection", JSONB),
        sa.Column(
            "created_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("account_id", "user_id", "operation_id"),
    )


def downgrade() -> None:
    """Revoke scoped keys before removing their additional runtime limit."""
    op.execute(
        """UPDATE api_key SET is_active = false
        FROM agent_access
        WHERE api_key.account_id = agent_access.account_id
          AND api_key.context_data ->> 'agent_access' = agent_access.id::text"""
    )
    op.execute(
        """UPDATE managed_agent_credential SET status = 'revoked', revoked_at = now()
        FROM agent_access WHERE managed_agent_credential.id = agent_access.credential_id"""
    )
    op.drop_table("agent_access")
