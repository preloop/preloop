"""Verify the forward repair on both sides of the console migration chain."""

from types import ModuleType

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import String, inspect, text
from sqlalchemy.orm import Session

from preloop.models.alembic.versions import (
    console_sign_in_forward,
    console_sign_in_repair,
)


@pytest.mark.parametrize("repair", [console_sign_in_repair, console_sign_in_forward])
@pytest.mark.parametrize("existing", [False, True])
def test_sign_in_repair_preserves_grants(
    db_session: Session, existing: bool, repair: ModuleType
) -> None:
    """Check only the active schema and leave existing diagnostics in place."""
    db_session.execute(text("CREATE SCHEMA sign_in_repair"))
    db_session.execute(text("SET LOCAL search_path TO sign_in_repair, public"))
    db_session.execute(text("CREATE TABLE upstream_connection (id int PRIMARY KEY)"))
    db_session.execute(text("INSERT INTO upstream_connection VALUES (1)"))
    if existing:
        db_session.execute(
            text("ALTER TABLE upstream_connection ADD sign_in_error varchar(64)")
        )
        db_session.execute(
            text("UPDATE upstream_connection SET sign_in_error = 'access_denied'")
        )

    connection = db_session.connection()
    with Operations.context(MigrationContext.configure(connection)):
        repair.upgrade()
        repair.upgrade()
        repair.downgrade()

    columns = inspect(connection).get_columns(
        "upstream_connection", schema="sign_in_repair"
    )
    assert [c["name"] for c in columns] == ["id", "sign_in_error"]
    assert columns[1]["nullable"]
    diagnostic = columns[1]["type"]
    assert isinstance(diagnostic, String) and diagnostic.length == 64
    assert columns[1]["default"] is None
    assert db_session.execute(text("SELECT * FROM upstream_connection")).one() == (
        1,
        "access_denied" if existing else None,
    )
