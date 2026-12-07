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


#: A later migration whose table references this one; it is stepped down
#: first and back up last so this round trip runs on a head database.
DEVICE_MIGRATION_PATH = MIGRATION_PATH.with_name("20270126_claude_org_device.py")
POLICY_MIGRATION_PATH = MIGRATION_PATH.with_name("20270127_claude_org_policy.py")
RUNNER_SOURCE_MIGRATION_PATH = MIGRATION_PATH.with_name("20270127_runner_org_source.py")
BLOCK_MIGRATION_PATH = MIGRATION_PATH.with_name("20270128_claude_org_block.py")


def _load_migration(path: Path = MIGRATION_PATH):
    spec = importlib.util.spec_from_file_location(f"mig_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_downgrade_then_upgrade_restores_the_model_shape(db_session):
    migration = _load_migration()
    connection = db_session.connection()
    devices = _load_migration(DEVICE_MIGRATION_PATH)
    policy = _load_migration(POLICY_MIGRATION_PATH)
    runner_source = _load_migration(RUNNER_SOURCE_MIGRATION_PATH)
    block = _load_migration(BLOCK_MIGRATION_PATH)
    seats = _load_migration(
        MIGRATION_PATH.with_name("20270128_claude_seat_ownership.py")
    )
    plugin_missing = _load_migration(
        MIGRATION_PATH.with_name("20270130_org_plugin_missing.py")
    )
    evidence = _load_migration(
        MIGRATION_PATH.with_name("20270129_extension_load_evidence.py")
    )
    with Operations.context(MigrationContext.configure(connection)):
        # Both tables reference claude_org_connection, so they step down
        # before it and come back after the connection exists again.
        plugin_missing.downgrade()
        evidence.downgrade()
        seats.downgrade()
        block.downgrade()
        runner_source.downgrade()
        policy.downgrade()
        devices.downgrade()
        migration.downgrade()
        assert "claude_org_connection" not in inspect(connection).get_table_names()
        migration.upgrade()
        devices.upgrade()
        policy.upgrade()
        runner_source.upgrade()
        block.upgrade()
        seats.upgrade()
        evidence.upgrade()
        plugin_missing.upgrade()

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
