"""Migration ``20270127_claude_org_policy``: round trip of the policy columns."""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect

from preloop.models import models

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "preloop/models/alembic/versions/20270127_claude_org_policy.py"
)
POLICY_COLUMNS = {
    "bootstrap_mode",
    "hook_fail_mode",
    "allow_device_opt_out",
    "decision_max_age_seconds",
}


def _load_migration():
    spec = importlib.util.spec_from_file_location("claude_org_policy", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns(conn, table: str) -> set[str]:
    return {c["name"] for c in inspect(conn).get_columns(table)}


def test_policy_columns_round_trip(db_session):
    """protects=the policy and device report columns drop and come back with the
    model's shape; fails_when=either direction errors or drifts from the model;
    no_claim=production data volumes."""
    migration = _load_migration()
    conn = db_session.connection()
    with Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()
        assert not POLICY_COLUMNS & _columns(conn, "claude_org_connection")
        assert "decision_revision" not in _columns(conn, "claude_org_device")
        migration.upgrade()
    assert _columns(conn, "claude_org_connection") == {
        c.name for c in models.ClaudeOrgConnection.__table__.columns
    }
    assert _columns(conn, "claude_org_device") == {
        c.name for c in models.ClaudeOrgDevice.__table__.columns
    }
