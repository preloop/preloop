"""Migration ``20270129_claude_device_stateless``: round trip of the flag."""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect

from preloop.models import models

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "preloop/models/alembic/versions/20270129_claude_device_stateless.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "claude_org_device_stateless", MIGRATION_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns(conn) -> dict[str, dict]:
    return {c["name"]: c for c in inspect(conn).get_columns("claude_org_device")}


def test_stateless_column_round_trip(db_session):
    """protects=the device ``stateless`` column drops and comes back not null
    with a false default, matching the model; fails_when=either direction
    errors, the column stays nullable or drifts from the model;
    no_claim=production data volumes."""
    migration = _load_migration()
    conn = db_session.connection()
    with Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()
        assert "stateless" not in _columns(conn)
        migration.upgrade()
    columns = _columns(conn)
    assert columns["stateless"]["nullable"] is False
    assert "false" in str(columns["stateless"]["default"]).lower()
    assert set(columns) == {c.name for c in models.ClaudeOrgDevice.__table__.columns}
