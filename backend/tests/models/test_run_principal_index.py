"""Verify the index of receipts whose principal names another run."""

from importlib import import_module
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Engine, Table, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.flow_visibility import ordinary_session_id

migration = import_module("preloop.models.alembic.versions.20270318_run_principal_idx")


def _index(connection: Connection) -> tuple[int, bool, str]:
    """Read identity, validity and normalized DDL in the test schema."""
    oid, valid, definition = connection.execute(
        text(
            "SELECT indexrelid, indisvalid, pg_get_indexdef(indexrelid) "
            "FROM pg_index WHERE indexrelid = to_regclass(:name)"
        ),
        {"name": migration.INDEX},
    ).one()
    return oid, valid, definition


def test_run_principal_index_repair_replay_and_rollback(db_engine: Engine) -> None:
    """The migration builds what the model declares, also after a failed build."""
    table = models.ApiUsage.__table__
    assert isinstance(table, Table)
    model = next(i for i in table.indexes if i.name == migration.INDEX)
    schema = f"Principal_{uuid4().hex}"
    with db_engine.connect() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            connection.execute(
                text(
                    f'CREATE TABLE "{schema}".api_usage '
                    "(LIKE api_usage INCLUDING DEFAULTS)"
                )
            )
            connection.execute(text(f'SET search_path TO "{schema}"'))
            connection.execute(
                text(
                    "INSERT INTO api_usage (id, endpoint, method, status_code, "
                    "duration, action_type, timestamp, runtime_session_id, "
                    "runtime_principal_type, runtime_principal_id) "
                    "SELECT gen_random_uuid(), '/example', 'POST', 200, 0.1, "
                    "'other', now(), gen_random_uuid(), 'flow_execution', "
                    "repeat(U&'\\+01F600', 255) FROM generate_series(1, 2)"
                )
            )
            model.create(connection)
            _, _, expected = _index(connection)
            connection.execute(
                text(f"ALTER INDEX {migration.INDEX} RENAME TO sentinel")
            )
            connection.commit()
            context = MigrationContext.configure(connection)
            with Operations.context(context), context.begin_transaction():
                # A failed unique build leaves an invalid index, as an
                # interrupted concurrent build would.
                with context.autocommit_block(), pytest.raises(IntegrityError):
                    connection.execute(
                        text(
                            f"CREATE UNIQUE INDEX CONCURRENTLY {migration.INDEX} "
                            "ON api_usage (endpoint)"
                        )
                    )
                assert _index(connection)[1] is False
                migration.upgrade()
                original = _index(connection)
                assert original[1:] == (True, expected)
                migration.upgrade()
                assert _index(connection) == original
                migration.downgrade()
                assert _index(connection) == original
        finally:
            connection.rollback()
            connection.execute(text("RESET search_path"))
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            connection.commit()


def test_the_hidden_session_read_can_use_the_index(db_session: Session) -> None:
    """The query implies the partial predicate, whatever the statistics say."""
    others = db_session.scalars(
        text(
            "SELECT i.relname FROM pg_index x "
            "JOIN pg_class i ON i.oid = x.indexrelid "
            "WHERE x.indrelid = 'api_usage'::regclass AND NOT x.indisprimary "
            "AND i.relname <> :keep"
        ),
        {"keep": migration.INDEX},
    ).all()
    for name in others:
        db_session.execute(text(f'DROP INDEX "{name}"'))
    db_session.execute(text("SET LOCAL enable_seqscan = off"))
    session = models.RuntimeSession
    statement = select(session.id).where(ordinary_session_id(session.id, uuid4()))
    sql = statement.compile(
        db_session.get_bind(), compile_kwargs={"literal_binds": True}
    )
    plan = db_session.connection().exec_driver_sql(f"EXPLAIN {sql}").scalars().all()
    assert migration.INDEX in "\n".join(plan)
