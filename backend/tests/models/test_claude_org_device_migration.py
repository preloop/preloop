"""Migration ``20270126_claude_org_device``: round trip on existing connections."""

import importlib.util
import uuid
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text

from preloop.models import models
from preloop.models.crud import crud_api_key

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "preloop/models/alembic/versions/20270126_claude_org_device.py"
)


POLICY_PATH = MIGRATION_PATH.with_name("20270127_claude_org_policy.py")
RUNNER_SOURCE_PATH = MIGRATION_PATH.with_name("20270127_runner_org_source.py")


def _load_migration(path: Path = MIGRATION_PATH):
    spec = importlib.util.spec_from_file_location(f"mig_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_round_trip_keeps_connections_and_retires_credentials(db_session, test_user):
    """protects=criterion 10: downgrade and upgrade run on a database with an
    existing connection, the shape matches the models afterwards, and the
    downgrade deactivates org enrollment keys; fails_when=either direction
    errors, a column drifts from the model, or a key survives the downgrade;
    no_claim=production data volumes."""
    binding, _ = crud_api_key.create_runtime_key(
        db_session,
        name="binding",
        account_id=test_user.account_id,
        user_id=test_user.id,
        commit=False,
    )
    connection = models.ClaudeOrgConnection(
        account_id=test_user.account_id,
        name="Example",
        api_key_id=binding.id,
        claude_organization_uuid=str(uuid.uuid4()),
        allowed_email_domains=[],
    )
    db_session.add(connection)
    enro, _ = crud_api_key.create_runtime_key(
        db_session,
        name="enro",
        account_id=test_user.account_id,
        user_id=test_user.id,
        scopes=["enrollment:org_device"],
        commit=False,
    )
    db_session.flush()

    migration = _load_migration()
    policy = _load_migration(POLICY_PATH)
    runner_source = _load_migration(RUNNER_SOURCE_PATH)
    block = _load_migration(MIGRATION_PATH.with_name("20270128_claude_org_block.py"))
    conn = db_session.connection()
    seats = _load_migration(
        MIGRATION_PATH.with_name("20270128_claude_seat_ownership.py")
    )
    stateless = _load_migration(
        MIGRATION_PATH.with_name("20270129_claude_device_stateless.py")
    )
    naming = _load_migration(
        MIGRATION_PATH.with_name("20270201_agent_default_names.py")
    )
    with Operations.context(MigrationContext.configure(conn)):
        naming.downgrade()
        stateless.downgrade()
        seats.downgrade()
        block.downgrade()
        runner_source.downgrade()
        policy.downgrade()
        migration.downgrade()
        assert "claude_org_device" not in inspect(conn).get_table_names()
        active = conn.execute(
            text("SELECT is_active FROM api_key WHERE id = :id"), {"id": enro.id}
        ).scalar_one()
        assert active is False
        migration.upgrade()
        policy.upgrade()
        runner_source.upgrade()
        block.upgrade()
        seats.upgrade()
        stateless.upgrade()
        naming.upgrade()

    inspector = inspect(conn)
    columns = {c["name"] for c in inspector.get_columns("claude_org_device")}
    assert columns == {c.name for c in models.ClaudeOrgDevice.__table__.columns}
    conn_cols = {c["name"] for c in inspector.get_columns("claude_org_connection")}
    assert {"discovery_enabled", "max_devices"} <= conn_cols
    row = conn.execute(
        text(
            "SELECT discovery_enabled, max_devices FROM claude_org_connection "
            "WHERE id = :id"
        ),
        {"id": connection.id},
    ).one()
    assert tuple(row) == (False, 1000)
