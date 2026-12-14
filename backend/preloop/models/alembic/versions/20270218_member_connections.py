"""Store isolated upstream grants and machine assignments."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "20270218_member_connections"
down_revision = "20270217_login_identity_reason"
branch_labels = None
depends_on = None


def _base() -> list[sa.Column]:
    return [
        sa.Column("id", UUID(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
    ]


def _ref(name: str, table: str, *, nullable: bool = True) -> sa.Column:
    return sa.Column(
        name,
        UUID(),
        sa.ForeignKey(table + ".id", ondelete="CASCADE"),
        nullable=nullable,
    )


def upgrade() -> None:
    """All preexisting servers keep their account connection."""
    op.add_column(
        "mcp_server",
        sa.Column(
            "connection_mode", sa.String(16), nullable=False, server_default="shared"
        ),
    )
    op.create_check_constraint(
        "ck_mcp_server_connection_mode",
        "mcp_server",
        "connection_mode IN ('shared', 'per_member')",
    )
    op.create_table(
        "upstream_connection",
        *_base(),
        _ref("server_id", "mcp_server", nullable=False),
        _ref("user_id", "user"),
        _ref("agent_id", "managed_agent"),
        _ref("api_key_id", "api_key"),
        sa.Column("encrypted_config", sa.Text()),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("authorization_id", UUID(), nullable=False),
        sa.Column("provider_identity", sa.String(255)),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.Column("lease_id", UUID()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("retry_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "num_nonnulls(user_id, agent_id, api_key_id) = 1",
            name="ck_upstream_connection_owner",
        ),
        *(
            sa.UniqueConstraint("server_id", key)
            for key in ("user_id", "agent_id", "api_key_id")
        ),
    )
    op.create_table(
        "upstream_assignment",
        *_base(),
        _ref("server_id", "mcp_server", nullable=False),
        _ref("agent_id", "managed_agent"),
        _ref("api_key_id", "api_key"),
        _ref("connection_id", "upstream_connection", nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("consented_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("server_id", "agent_id"),
        sa.UniqueConstraint("server_id", "api_key_id"),
        sa.CheckConstraint(
            "num_nonnulls(agent_id, api_key_id) = 1",
            name="ck_upstream_assignment_principal",
        ),
    )
    op.add_column(
        "upstream_mcp_oauth_transaction", _ref("connection_id", "upstream_connection")
    )


def downgrade() -> None:
    """Discard member grants before restoring the shared-only schema."""
    op.execute(
        "DELETE FROM upstream_mcp_oauth_transaction WHERE connection_id IS NOT NULL"
    )
    op.drop_column("upstream_mcp_oauth_transaction", "connection_id")
    op.drop_table("upstream_assignment")
    op.drop_table("upstream_connection")
    op.drop_column("mcp_server", "connection_mode")
