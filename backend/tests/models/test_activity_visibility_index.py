"""Verify the concurrent activity visibility index against its model."""

from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Engine, Index, Table, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateIndex

from preloop.models import models
from preloop.models.alembic.versions import activity_visibility_index as migration
from preloop.models.crud import crud_runtime_session_activity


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


def _model_index() -> Index:
    """Find the activity visibility index on the mapped table."""
    table = models.RuntimeSessionActivity.__table__
    assert isinstance(table, Table)
    return next(i for i in table.indexes if i.name == migration.INDEX)


def test_activity_visibility_index_definition() -> None:
    """Keep the partial key aligned with the all-age execution probe."""
    model = _model_index()
    options = model.dialect_options["postgresql"]
    assert model.columns.keys() == [
        "account_id",
        "runtime_session_id",
        "flow_execution_id",
    ]
    assert str(options["where"]) == "flow_execution_id IS NOT NULL"
    assert not options["include"]
    ddl = str(CreateIndex(model).compile(dialect=postgresql.dialect()))
    assert ddl == (
        f"CREATE INDEX {migration.INDEX} ON runtime_session_activity "
        f"{migration.DEFINITION}"
    )


def test_activity_visibility_index_repair_replay_and_rollback(
    db_engine: Engine,
) -> None:
    """Retry a real failed concurrent build without editing system catalogs."""
    model = _model_index()
    schema = f"Visibility_{uuid4().hex}"
    with db_engine.connect() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            connection.execute(
                text(
                    f'CREATE TABLE "{schema}".runtime_session_activity '
                    "(LIKE runtime_session_activity INCLUDING DEFAULTS)"
                )
            )
            connection.execute(text(f'SET search_path TO "{schema}"'))
            with Session(connection) as db:
                account_id, session_id = uuid4(), uuid4()
                for execution_id in (None, uuid4()):
                    crud_runtime_session_activity.create(
                        db,
                        obj_in=dict(
                            account_id=account_id,
                            runtime_session_id=session_id,
                            flow_execution_id=execution_id,
                            activity_type="tool_call",
                        ),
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
                            "ON runtime_session_activity (runtime_session_id)"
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
                assert (
                    connection.scalar(text("SELECT to_regclass('sentinel')"))
                    is not None
                )
        finally:
            connection.rollback()
            connection.execute(text("RESET search_path"))
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            connection.commit()
