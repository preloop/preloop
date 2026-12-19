"""Verify the concurrent flow index against the mapped PostgreSQL definition."""

from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Engine, Table, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.alembic.versions import console_flow_index as migration
from preloop.models.alembic.versions import console_flow_index_forward as forward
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


def test_flow_index_upgrade_replay_repair_and_downgrade(db_engine: Engine) -> None:
    """Retry a real failed concurrent build without editing system catalogs."""
    table = models.ApiUsage.__table__
    assert isinstance(table, Table)
    model = next(i for i in table.indexes if i.name == migration.INDEX)
    options = model.dialect_options["postgresql"]
    assert model.columns.keys() == ["account_id", "timestamp"]
    assert str(options["where"]) == CUSTOMER_GATEWAY_PREDICATE
    assert options["include"] == [
        "id",
        "flow_id",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "estimated_cost",
        "cache_read_tokens",
        "cache_creation_tokens",
        "flow_execution_id",
        "runtime_session_id",
        "runtime_principal_type",
        "runtime_principal_id",
    ]

    schema = f"Flow_{uuid4().hex}"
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
            # Fill every included value and both keys. Use four bytes per
            # character for the two bounded strings, without repeated runs.
            wide = "".join(chr(0x10000 + n) for n in range(64 + 255))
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
                            flow_id=uuid4(),
                            flow_execution_id=uuid4(),
                            runtime_session_id=uuid4(),
                            prompt_tokens=8,
                            completion_tokens=2,
                            total_tokens=10,
                            cache_read_tokens=1,
                            cache_creation_tokens=2,
                            runtime_principal_type=wide[:64],
                            runtime_principal_id=wide[64:],
                        ),
                    )
            model.create(connection)
            _, _, expected = _index(connection)
            model.drop(connection)
            connection.commit()
            context = MigrationContext.configure(connection)
            with Operations.context(context), context.begin_transaction():
                migration.upgrade()
                original = _index(connection)
                assert original[1:] == (True, expected)
                migration.upgrade()
                assert _index(connection) == original
                forward.upgrade()
                forward.downgrade()
                assert _index(connection) == original
                migration.downgrade()
                assert (
                    connection.scalar(
                        text("SELECT to_regclass(:name)"), {"name": migration.INDEX}
                    )
                    is None
                )

                # Previously upgraded consoles skipped the owning revision.
                forward.upgrade()
                repaired = _index(connection)
                assert repaired[1:] == (True, expected)
                forward.upgrade()
                assert _index(connection) == repaired

                # Both retained rows have the same endpoint. A failed unique
                # build leaves the same invalid state as an interrupted build.
                for upgrade in (migration.upgrade, forward.upgrade):
                    migration.downgrade()
                    with context.autocommit_block(), pytest.raises(IntegrityError):
                        connection.execute(
                            text(
                                f"CREATE UNIQUE INDEX CONCURRENTLY {migration.INDEX} "
                                "ON api_usage (endpoint)"
                            )
                        )
                    assert _index(connection)[1] is False
                    upgrade()
                    assert _index(connection)[1:] == (True, expected)
        finally:
            connection.rollback()
            connection.execute(text("RESET search_path"))
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            connection.commit()
