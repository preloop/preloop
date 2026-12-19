"""Exercise the additive ownership repair against isolated PostgreSQL schemas."""

from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.orm import Session

from preloop.models.alembic.versions import console_owner_forward as forward
from preloop.models.alembic.versions import console_owner_repair as repair


@pytest.mark.parametrize("existing", ["absent", "partial", "complete"])
def test_console_owner_repair(db_session: Session, existing: str) -> None:
    """Preserve owners, orphan rows and scoped permissions across repeated upgrades."""
    connection = db_session.connection()
    schema = 'Owner "repair"'
    execute = connection.exec_driver_sql
    execute('CREATE SCHEMA "Owner ""repair"""')
    execute('SET LOCAL search_path TO "Owner ""repair""", public')
    execute('CREATE TABLE "user" (id uuid PRIMARY KEY)')
    execute("CREATE TABLE mcp_server (id int PRIMARY KEY)")
    for table in ("permission", "role_permission", "role"):
        execute(f"CREATE TABLE {table} (LIKE public.{table} INCLUDING ALL)")
    execute("INSERT INTO mcp_server VALUES (1), (2)")
    owner = uuid4()
    execute('INSERT INTO "user" VALUES (%s)', (owner,))
    if existing != "absent":
        execute("ALTER TABLE mcp_server ADD owner_user_id uuid")
        execute("UPDATE mcp_server SET owner_user_id = %s WHERE id = 1", (owner,))
    if existing == "complete":
        execute(
            "ALTER TABLE mcp_server ADD FOREIGN KEY (owner_user_id) "
            'REFERENCES "user"(id) ON DELETE SET NULL'
        )
    execute("""
        INSERT INTO role (id, name, is_system_role, account_id, created_at, updated_at)
        VALUES (gen_random_uuid(), 'owner', true, null, now(), now()),
               (gen_random_uuid(), 'admin', true, null, now(), now()),
               (gen_random_uuid(), 'developer', true, null, now(), now()),
               (gen_random_uuid(), 'admin', false, gen_random_uuid(), now(), now()),
               (gen_random_uuid(), 'owner', true, gen_random_uuid(), now(), now())
    """)
    if existing != "absent":
        execute("""
            INSERT INTO permission
                (id, name, description, category, is_active, created_at, updated_at)
            VALUES (gen_random_uuid(), 'manage_own_mcp_servers',
                    'Preserved', 'mcp_servers', false, now(), now())
        """)
    with Operations.context(MigrationContext.configure(connection)):
        repair.upgrade()
        grants = execute("SELECT * FROM role_permission ORDER BY id").all()
        repair.upgrade()
        forward.upgrade()
        forward.downgrade()
        repair.downgrade()
    assert execute("SELECT * FROM role_permission ORDER BY id").all() == grants
    assert execute("""
        SELECT r.name, r.is_system_role, r.account_id, p.name
        FROM role_permission rp JOIN role r ON rp.role_id = r.id
        JOIN permission p ON rp.permission_id = p.id ORDER BY r.name
    """).all() == [
        (name, True, None, "manage_own_mcp_servers") for name in ("admin", "owner")
    ]
    assert execute("SELECT is_active FROM permission").scalar_one() == (
        existing == "absent"
    )
    inspector = sa.inspect(connection)
    column = inspector.get_columns("mcp_server", schema=schema)[1]
    assert column["nullable"] and column["default"] is None
    assert isinstance(column["type"], sa.UUID)
    (key,) = inspector.get_foreign_keys("mcp_server", schema=schema)
    assert key["options"]["ondelete"] == "SET NULL"
    assert execute(
        "SELECT owner_user_id FROM mcp_server ORDER BY id"
    ).scalars().all() == [owner if existing != "absent" else None, None]
    execute("UPDATE mcp_server SET owner_user_id = %s WHERE id = 1", (owner,))
    execute('DELETE FROM "user"')
    assert execute(
        "SELECT id FROM mcp_server WHERE owner_user_id IS NULL ORDER BY id"
    ).scalars().all() == [1, 2]
