"""Verify browser observations on databases already past the console chain."""

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from preloop.models.alembic.versions import console_observation_repair as repair


@pytest.mark.parametrize("existing", [False, True])
def test_repair_skipped_observations(db_session: Session, existing: bool) -> None:
    """Create the missing table once and keep any recorded observation."""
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
