"""Verify the concurrent activity indexes against the mapped definitions."""

from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Engine, Table, text
from sqlalchemy.exc import IntegrityError

from preloop.models import models
from preloop.models.alembic.versions import activity_feed_indexes as migration


def _indexes(connection: Connection) -> dict[str, tuple[int, bool, str]]:
    """Read identity, validity and normalized DDL in the test schema."""
    return {
        name: tuple(
            connection.execute(
                text(
                    "SELECT indexrelid, indisvalid, pg_get_indexdef(indexrelid) "
                    "FROM pg_index WHERE indexrelid = to_regclass(:name)"
                ),
                {"name": name},
            ).one()
        )
        for name in migration.INDEXES
    }


def test_activity_indexes_repair_replay_and_rollback(db_engine: Engine) -> None:
    """Retry a real failed concurrent build and match what the model maps."""
    table = models.AuditLog.__table__
    assert isinstance(table, Table)
    mapped = [index for index in table.indexes if index.name in migration.INDEXES]
    assert len(mapped) == len(migration.INDEXES) == 2
    schema = f"Activity_{uuid4().hex}"
    with db_engine.connect() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            connection.execute(
                text(
                    f'CREATE TABLE "{schema}".audit_log '
                    "(LIKE audit_log INCLUDING DEFAULTS)"
                )
            )
            connection.execute(text(f'SET search_path TO "{schema}"'))
            for _ in range(2):
                connection.execute(
                    text(
                        "INSERT INTO audit_log (id, account_id, action, status) "
                        "VALUES (gen_random_uuid(), gen_random_uuid(), 'read', 'ok')"
                    )
                )
            for index in mapped:
                index.create(connection)
            expected = {name: row[2] for name, row in _indexes(connection).items()}
            for name in migration.INDEXES:
                connection.execute(text(f"DROP INDEX {name}"))
            connection.commit()
            context = MigrationContext.configure(connection)
            with Operations.context(context), context.begin_transaction():
                # A failed unique build leaves an invalid index, as an
                # interrupted concurrent build would.
                broken = next(iter(migration.INDEXES))
                with context.autocommit_block(), pytest.raises(IntegrityError):
                    connection.execute(
                        text(
                            f"CREATE UNIQUE INDEX CONCURRENTLY {broken} "
                            "ON audit_log (action)"
                        )
                    )
                migration.upgrade()
                built = _indexes(connection)
                assert {name: row[1:] for name, row in built.items()} == {
                    name: (True, ddl) for name, ddl in expected.items()
                }
                migration.upgrade()
                assert _indexes(connection) == built
                migration.downgrade()
                assert _indexes(connection) == built
        finally:
            connection.rollback()
            connection.execute(text("RESET search_path"))
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            connection.commit()
