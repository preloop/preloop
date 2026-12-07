"""Migration ``20270129_extension_load_evidence`` (#2869), down and up."""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "preloop/models/alembic/versions/20270129_extension_load_evidence.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "extension_load_evidence_migration", MIGRATION_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _connection_columns(connection) -> set[str]:
    return {
        col["name"] for col in inspect(connection).get_columns("claude_org_connection")
    }


def test_downgrade_then_upgrade(db_session):
    """protects=the migration drops and recreates the table, its NULLS NOT
    DISTINCT unique key and the two connection columns; fails_when=a
    downgrade leaves the table or columns behind, or the upgrade loses the
    unique key; no_claim=data kept across a downgrade (the table is
    dropped by design)."""
    migration = _load_migration()
    connection = db_session.connection()
    with Operations.context(MigrationContext.configure(connection)):
        migration.downgrade()
        assert "extension_load_evidence" not in inspect(connection).get_table_names()
        columns = _connection_columns(connection)
        assert not {"telemetry_tool_details", "telemetry_key_sealed"} & columns
        migration.upgrade()
    inspector = inspect(connection)
    assert "extension_load_evidence" in inspector.get_table_names()
    assert {"telemetry_tool_details", "telemetry_key_sealed"} <= _connection_columns(
        connection
    )
    uniques = {
        u["name"]: u
        for u in inspector.get_unique_constraints("extension_load_evidence")
    }
    assert "uq_extension_load_evidence" in uniques
    assert uniques["uq_extension_load_evidence"]["column_names"] == [
        "account_id",
        "connection_id",
        "seat_email",
        "agent_kind",
        "extension_kind",
        "extension_id",
    ]
