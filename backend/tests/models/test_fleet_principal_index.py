"""Verify concurrent Fleet indexes against their mapped PostgreSQL definitions."""

from types import ModuleType
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Engine, Table, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.alembic.versions import fleet_linked_index, fleet_principal_index
from preloop.models.crud import crud_api_usage


def _index(connection: Connection, migration: ModuleType) -> tuple[int, bool, str]:
    """Read identity, validity and normalized DDL in the test schema."""
    oid, valid, definition = connection.execute(
        text(
            "SELECT indexrelid, indisvalid, pg_get_indexdef(indexrelid) "
            "FROM pg_index WHERE indexrelid = to_regclass(:name)"
        ),
        {"name": migration.INDEX},
    ).one()
    return oid, valid, definition


@pytest.mark.parametrize(
    "migration",
    [fleet_principal_index, fleet_linked_index],
    ids=["principal", "linked"],
)
def test_fleet_index_repair_replay_and_rollback(
    db_engine: Engine, migration: ModuleType
) -> None:
    """Retry a real failed concurrent build without editing system catalogs."""
    table = models.ApiUsage.__table__
    assert isinstance(table, Table)
    model = next(i for i in table.indexes if i.name == migration.INDEX)
    options = model.dialect_options["postgresql"]
    assert model.columns.keys() == ["account_id", "timestamp"]
    linked = migration is fleet_linked_index
    extra = (
        [
            "flow_id",
            "flow_execution_id",
            "runtime_session_id",
            "api_key_id",
            "ai_model_id",
            "user_id",
        ]
        if linked
        else []
    )
    assert options["include"] == [
        "runtime_principal_type",
        "runtime_principal_id",
        *extra,
        "prompt_tokens",
        "completion_tokens",
        "cache_read_tokens",
        "cache_creation_tokens",
        "estimated_cost",
        "currency",
        "cost_source",
        "id",
    ]
    predicate = (
        "flow_id IS NOT NULL OR flow_execution_id IS NOT NULL"
        if linked
        else "flow_execution_id IS NULL"
    )
    assert predicate in str(options["where"])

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
            with Session(connection) as db:
                for source in ("model_gateway", "other"):
                    crud_api_usage.create(
                        db,
                        obj_in=dict(
                            endpoint="/example",
                            method="POST",
                            status_code=200,
                            duration=0.1,
                            action_type=source,
                            flow_execution_id=uuid4() if linked else None,
                            runtime_principal_type="\U0001f600" * 64,
                            runtime_principal_id="\U0001f600" * 255,
                            account_id=uuid4(),
                        ),
                    )
            model.create(connection)
            _, _, expected = _index(connection, migration)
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
                assert _index(connection, migration)[1] is False
                migration.upgrade()
                original = _index(connection, migration)
                assert original[1:] == (True, expected)
                migration.upgrade()
                assert _index(connection, migration) == original
                migration.downgrade()
                assert _index(connection, migration) == original
                assert (
                    connection.scalar(text("SELECT to_regclass('sentinel')"))
                    is not None
                )
        finally:
            connection.rollback()
            connection.execute(text("RESET search_path"))
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            connection.commit()
