"""Migration ``20270127_runner_org_source`` (issue #2866): round trip."""

import importlib.util
import uuid
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text

from preloop.models import models
from preloop.services.runner_service import hash_runner_token

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "preloop/models/alembic/versions/20270127_runner_org_source.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location(MIGRATION_PATH.stem, MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_round_trip_deletes_org_runners_and_keeps_user_runners(db_session, test_user):
    """protects=the downgrade deletes claude_org runners (their devices then
    remove themselves on 401) and keeps user runners, and the upgrade
    restores the model's columns with user as the default; fails_when=an
    inventory runner survives the downgrade, a user runner is lost, or the
    shape drifts from the model; no_claim=production data volumes."""

    def runner(source: str) -> models.FlowRunner:
        row = models.FlowRunner(
            account_id=test_user.account_id,
            registered_by_user_id=test_user.id,
            name=f"{source}-runner",
            enrollment_source=source,
            token_hash=hash_runner_token(str(uuid.uuid4())),
            capabilities={},
            labels=[],
        )
        db_session.add(row)
        return row

    user_runner, org_runner = runner("user"), runner("claude_org")
    db_session.flush()
    migration = _load_migration()
    conn = db_session.connection()
    with Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()
        names = {c["name"] for c in inspect(conn).get_columns("flow_runner")}
        assert "enrollment_source" not in names
        migration.upgrade()
    ids = set(conn.execute(text("SELECT id FROM flow_runner")).scalars())
    assert user_runner.id in ids and org_runner.id not in ids
    columns = {c["name"] for c in inspect(conn).get_columns("flow_runner")}
    assert columns == {c.name for c in models.FlowRunner.__table__.columns}
    source = conn.execute(
        text("SELECT enrollment_source FROM flow_runner WHERE id = :id"),
        {"id": user_runner.id},
    ).scalar_one()
    assert source == "user"
