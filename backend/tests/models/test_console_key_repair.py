"""Exercise the service key migration in an isolated, quoted PostgreSQL schema."""

from importlib import import_module

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.orm import Session

from preloop.models.alembic.versions import console_key_repair as repair

ancestor = import_module("preloop.models.alembic.versions.20270222_agent_key_header")


@pytest.fixture
def key_tables(db_session: Session) -> Operations:
    """Create just the two affected tables, shadowing the public schema."""
    connection = db_session.connection()
    execute = connection.exec_driver_sql
    execute('CREATE SCHEMA "Key ""repair"""')
    execute('SET LOCAL search_path TO "Key ""repair""", public')
    for table in ("mcp_server", "upstream_connection"):
        execute(f"CREATE TABLE {table} (id int PRIMARY KEY)")
        execute(f"INSERT INTO {table} VALUES (1), (2)")
    return Operations(MigrationContext.configure(connection))


@pytest.mark.parametrize(
    "start", ["fresh", "419", "main421", "425", "427", "header_only", "flag_only"]
)
def test_service_key_upgrade(key_tables: Operations, start: str) -> None:
    """Exercise the applicable DDL on legacy rows and replay without data loss."""
    execute = key_tables.get_bind().exec_driver_sql
    with Operations.context(key_tables.get_context()):
        # Fresh and pre-owner paths run the original migration. The two
        # previously installed console tails skip it entirely.
        if start in {"fresh", "419", "main421"}:
            ancestor.upgrade()
        if start == "header_only":
            execute(
                "ALTER TABLE mcp_server ADD agent_key_header varchar(128) "
                "NOT NULL DEFAULT 'Authorization'"
            )
        if start == "flag_only":
            execute(
                "ALTER TABLE upstream_connection ADD is_service_key boolean "
                "NOT NULL DEFAULT false"
            )
        if start in {"main421", "header_only"}:
            execute("UPDATE mcp_server SET agent_key_header = 'X-Example' WHERE id = 1")
        if start in {"main421", "flag_only"}:
            execute("UPDATE upstream_connection SET is_service_key = true WHERE id = 1")
        repair.upgrade()
        assert execute(
            "SELECT agent_key_header FROM mcp_server ORDER BY id"
        ).scalars().all() == [
            "X-Example" if start in {"main421", "header_only"} else "Authorization",
            "Authorization",
        ]
        assert execute(
            "SELECT is_service_key FROM upstream_connection ORDER BY id"
        ).scalars().all() == [start in {"main421", "flag_only"}, False]
        execute("UPDATE mcp_server SET agent_key_header = 'X-Test' WHERE id = 1")
        execute("UPDATE upstream_connection SET is_service_key = true WHERE id = 1")
        repair.downgrade()
        repair.upgrade()
        repair.upgrade()
        for table in ("mcp_server", "upstream_connection"):
            execute(f"INSERT INTO {table} (id) VALUES (3)")
        assert execute("SELECT * FROM mcp_server ORDER BY id").all() == [
            (1, "X-Test"),
            (2, "Authorization"),
            (3, "Authorization"),
        ]
        assert execute("SELECT * FROM upstream_connection ORDER BY id").all() == [
            (1, True),
            (2, False),
            (3, False),
        ]


@pytest.mark.parametrize(
    ("table", "name", "definition"),
    [
        (
            "mcp_server",
            "agent_key_header",
            "varchar(80) NOT NULL DEFAULT 'Authorization'",
        ),
        ("mcp_server", "agent_key_header", "varchar(128) DEFAULT 'Authorization'"),
        ("mcp_server", "agent_key_header", "varchar(128) NOT NULL DEFAULT 'Other'"),
        ("upstream_connection", "is_service_key", "integer NOT NULL DEFAULT 0"),
        ("upstream_connection", "is_service_key", "boolean DEFAULT false"),
        ("upstream_connection", "is_service_key", "boolean NOT NULL DEFAULT true"),
    ],
)
def test_incompatible_service_column(
    key_tables: Operations, table: str, name: str, definition: str
) -> None:
    """Refuse schema drift without rewriting a column or assuming its meaning."""
    key_tables.execute(f"ALTER TABLE {table} ADD {name} {definition}")
    with (
        Operations.context(key_tables.get_context()),
        pytest.raises(RuntimeError, match=name),
    ):
        repair.upgrade()
