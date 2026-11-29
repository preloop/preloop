"""The outcomes migration upgrades, downgrades and upgrades again (AC 1)."""

import importlib
from typing import Any

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect


def _tables(db_session: Any) -> set[str]:
    return set(inspect(db_session.connection()).get_table_names())


def test_downgrade_drops_both_tables_and_upgrade_restores_them(
    db_session: Any,
) -> None:
    """Protects the rollback plan: the downgrade drops exactly the two new
    tables and a re-upgrade recreates them with their indexes (rejects a
    downgrade that leaves a table behind or an upgrade that is not
    repeatable)."""
    migration = importlib.import_module(
        "preloop.models.alembic.versions.20270109_outcomes"
    )
    assert migration.revision == "20270109_outcomes"
    before = _tables(db_session)
    assert {"outcome_definition", "outcome_event"} <= before
    context = MigrationContext.configure(db_session.connection())
    with Operations.context(context):
        migration.downgrade()
        assert before - _tables(db_session) == {"outcome_definition", "outcome_event"}
        migration.upgrade()
    assert _tables(db_session) == before
    indexes = {
        index["name"]
        for index in inspect(db_session.connection()).get_indexes("outcome_event")
    }
    assert {
        "ix_outcome_event_account_occurred",
        "ix_outcome_event_runtime_session",
        "ix_outcome_event_activity",
    } <= indexes
