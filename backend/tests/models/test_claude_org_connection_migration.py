"""Migration ``20270108_claude_org_connection``: round trip down and up."""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect

from preloop.models import models

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "preloop/models/alembic/versions/20270108_claude_org_connection.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "claude_org_connection_migration", MIGRATION_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_downgrade_then_upgrade_restores_the_model_shape(db_session):
    migration = _load_migration()
    connection = db_session.connection()
    with Operations.context(MigrationContext.configure(connection)):
        migration.downgrade()
        assert "claude_org_connection" not in inspect(connection).get_table_names()
        migration.upgrade()

    inspector = inspect(connection)
    columns = {c["name"] for c in inspector.get_columns("claude_org_connection")}
    assert columns == {c.name for c in models.ClaudeOrgConnection.__table__.columns}
    unique = {
        u["name"] for u in inspector.get_unique_constraints("claude_org_connection")
    }
    assert {
        "uq_claude_org_connection_account_org",
        "uq_claude_org_connection_api_key",
    } <= unique
