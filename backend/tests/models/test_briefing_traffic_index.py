"""Verify the concurrent briefing traffic index against the mapped PostgreSQL definition."""

from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Engine, Table, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.alembic.versions import briefing_traffic_index as migration
from preloop.models.crud import crud_api_usage
from preloop.models.gateway_usage import CUSTOMER_GATEWAY_PREDICATE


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


def test_briefing_traffic_index_repair_replay_and_rollback(db_engine: Engine) -> None:
    """Retry a real failed concurrent build without editing system catalogs."""
    table = models.ApiUsage.__table__
    assert isinstance(table, Table)
    model = next(i for i in table.indexes if i.name == migration.INDEX)
    options = model.dialect_options["postgresql"]
    assert model.columns.keys() == ["account_id", "timestamp"]
    assert str(options["where"]) == CUSTOMER_GATEWAY_PREDICATE
    assert options["include"] == [
        "status_code",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "estimated_cost",
        "cache_read_tokens",
        "cache_creation_tokens",
        "cost_source",
        "currency",
        "reasoning_tokens",
    ]

    schema = f"Traffic_{uuid4().hex}"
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
                for cost in (0.0, 1.25):
                    crud_api_usage.create(
                        db,
                        obj_in=dict(
                            endpoint="/example",
                            method="POST",
                            status_code=200,
                            duration=0.1,
                            action_type="model_gateway",
                            estimated_cost=cost,
                            account_id=uuid4(),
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
                assert (
                    connection.scalar(text("SELECT to_regclass('sentinel')"))
                    is not None
                )
        finally:
            connection.rollback()
            connection.execute(text("RESET search_path"))
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            connection.commit()
