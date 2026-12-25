"""Repair ownership on consoles that skipped the server owners ancestor."""

import sqlalchemy as sa
from alembic import op

revision = "20270222_console_owner_repair"
down_revision = "20270222_console_flow_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Complete only missing pieces in the active schema, preserving existing rows."""
    bind = op.get_bind()
    schema = bind.scalar(sa.select(sa.func.current_schema()))
    if not schema:
        raise RuntimeError("No current schema for server ownership")
    inspector = sa.inspect(bind)
    columns = inspector.get_columns("mcp_server", schema=schema)
    if not any(column["name"] == "owner_user_id" for column in columns):
        op.add_column(
            "mcp_server",
            sa.Column("owner_user_id", sa.UUID(), nullable=True),
            schema=schema,
        )

    keys = inspector.get_foreign_keys(
        "mcp_server", schema=schema, postgresql_ignore_search_path=True
    )
    if not any(
        key["constrained_columns"] == ["owner_user_id"]
        and key["referred_schema"] == schema
        and key["referred_table"] == "user"
        and key["referred_columns"] == ["id"]
        and key["options"].get("ondelete") == "SET NULL"
        for key in keys
    ):
        op.create_foreign_key(
            None,
            "mcp_server",
            "user",
            ["owner_user_id"],
            ["id"],
            source_schema=schema,
            referent_schema=schema,
            ondelete="SET NULL",
        )

    # A previous upgrade may already have the column but lack a grant or binding.
    prefix = bind.dialect.identifier_preparer.quote_schema(schema)
    op.execute(f"""
        INSERT INTO {prefix}.permission
            (id, name, description, category, is_active, created_at, updated_at)
        VALUES (gen_random_uuid(), 'manage_own_mcp_servers',
                'Edit, connect, scan and delete servers you created',
                'mcp_servers', true, now(), now())
        ON CONFLICT (name) DO NOTHING
    """)
    op.execute(f"""
        INSERT INTO {prefix}.role_permission
            (id, role_id, permission_id, granted_at, created_at, updated_at)
        SELECT gen_random_uuid(), r.id, p.id, now(), now(), now()
        FROM {prefix}.role r JOIN {prefix}.permission p
            ON p.name = 'manage_own_mcp_servers'
        WHERE r.is_system_role AND r.account_id IS NULL AND r.name IN ('owner', 'admin')
        ON CONFLICT (role_id, permission_id) DO NOTHING
    """)


def downgrade() -> None:
    """Keep data and grants intact until the owning revision is downgraded."""
