"""Track the creating membership of an MCP server for own-server grants."""

import sqlalchemy as sa
from alembic import op

revision = "20270221_server_owners"
down_revision = "20270220_browser_observation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Leave existing servers unowned and make the new grant opt-in."""
    op.add_column(
        "mcp_server",
        sa.Column(
            "owner_user_id", sa.UUID(), sa.ForeignKey("user.id", ondelete="SET NULL")
        ),
    )
    op.execute("""
        INSERT INTO permission
            (id, name, description, category, is_active, created_at, updated_at)
        VALUES (gen_random_uuid(), 'manage_own_mcp_servers',
                'Edit, connect, scan and delete servers you created',
                'mcp_servers', true, now(), now())
        ON CONFLICT (name) DO NOTHING
    """)
    op.execute("""
        INSERT INTO role_permission
            (id, role_id, permission_id, granted_at, created_at, updated_at)
        SELECT gen_random_uuid(), r.id, p.id, now(), now(), now()
        FROM role r JOIN permission p ON p.name = 'manage_own_mcp_servers'
        WHERE r.is_system_role AND r.account_id IS NULL AND r.name IN ('owner', 'admin')
        ON CONFLICT (role_id, permission_id) DO NOTHING
    """)


def downgrade() -> None:
    """Remove ownership and its permission bindings."""
    op.execute("DELETE FROM permission WHERE name = 'manage_own_mcp_servers'")
    op.drop_column("mcp_server", "owner_user_id")
