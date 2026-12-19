"""Verify browser observations on databases already past the console chain."""

from types import ModuleType

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from preloop.models.alembic.versions import console_observation_forward_repair
from preloop.models.alembic.versions import console_observation_repair

REPAIRS = [console_observation_repair, console_observation_forward_repair]


@pytest.mark.parametrize("repair", REPAIRS, ids=lambda m: m.revision)
@pytest.mark.parametrize("existing", [False, True])
def test_repair_skipped_observations(
    db_session: Session, existing: bool, repair: ModuleType
) -> None:
    """Create the missing table once and keep any recorded observation.

    The forward repair covers databases already at ``agent_access``, which skip
    both the browser observation revision and the first repair.
    """
    db_session.execute(text("CREATE SCHEMA observation_repair"))
    db_session.execute(text("SET LOCAL search_path TO observation_repair"))
    db_session.execute(text('CREATE TABLE "user" (id uuid PRIMARY KEY)'))
    db_session.execute(
        text("INSERT INTO \"user\" VALUES ('00000000-0000-0000-0000-000000000001')")
    )
    context = MigrationContext.configure(db_session.connection())
    if existing:
        with Operations.context(context):
            repair.upgrade()
        db_session.execute(
            text(
                "INSERT INTO browser_observation (id, user_id, browser_key, "
                "session_key, registration, first_seen, last_seen) VALUES "
                "(gen_random_uuid(), '00000000-0000-0000-0000-000000000001', "
                "'b', 's', false, now(), now())"
            )
        )

    with Operations.context(context):
        repair.upgrade()
        repair.downgrade()
        repair.upgrade()

    connection = db_session.connection()
    tables = inspect(connection).get_table_names(schema="observation_repair")
    assert "browser_observation" in tables
    count = db_session.execute(
        text("SELECT count(*) FROM browser_observation")
    ).scalar_one()
    assert count == (1 if existing else 0)
    constraints = {
        c["name"]
        for c in inspect(connection).get_unique_constraints(
            "browser_observation", schema="observation_repair"
        )
    }
    assert "uq_browser_session" in constraints
