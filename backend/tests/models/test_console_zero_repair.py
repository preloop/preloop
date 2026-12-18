"""Check both stamped histories and interrupted concurrent zero-price builds."""

from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Engine, Table, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.alembic.versions import console_zero_repair as repair


def _index(connection: Connection, name: str) -> tuple[int, bool, str] | None:
    """Return only an index in our schema, even with public on the path."""
    row = connection.execute(
        text(
            "SELECT indexrelid, indisvalid, pg_get_indexdef(indexrelid) "
            "FROM pg_index JOIN pg_class ON indexrelid = oid "
            "WHERE relnamespace = (SELECT oid FROM pg_namespace WHERE nspname = current_schema()) "
            "AND relname = :name"
        ),
        {"name": name},
    ).one_or_none()
    return None if row is None else (row[0], row[1], row[2])


@pytest.mark.parametrize(
    "start",
    [
        "fresh",
        "main422",
        "console429",
        "missing",
        "both",
        "invalid",
        "predicate",
        "include",
        "keys",
        "swap",
    ],
)
def test_console_zero_upgrade(db_engine: Engine, start: str) -> None:
    """Exercise applicable revisions, preserving data and correct index OIDs."""
    schema = f'"Zero ""{uuid4().hex}"'
    table = models.ApiUsage.__table__
    assert isinstance(table, Table)
    model = next(index for index in table.indexes if index.name == repair.TARGET)
    target = repair.TARGET
    old = repair.published.OLD
    with db_engine.connect() as connection:
        sql = connection.exec_driver_sql
        sql(f"CREATE SCHEMA {schema}")
        try:
            sql(f"CREATE TABLE {schema}.api_usage (LIKE api_usage INCLUDING DEFAULTS)")
            sql(f"SET search_path TO {schema}, public")
            with Session(connection) as db:
                for status, cost in ((200, 1.25), (499, 0), (500, None)):
                    crud.crud_api_usage.create(
                        db,
                        obj_in=dict(
                            endpoint="/example",
                            method="POST",
                            action_type="model_gateway",
                            duration=0.1,
                            status_code=status,
                            estimated_cost=cost,
                            total_tokens=10,
                        ),
                    )
            model.create(connection)
            expected = _index(connection, target)
            assert expected is not None
            model.drop(connection)
            if start != "missing":
                sql(
                    f"CREATE INDEX {old} ON api_usage (account_id, timestamp) "
                    "INCLUDE (ai_model_id, model_alias, provider_name) "
                    f"WHERE {repair.published.PREDICATE}"
                )
            connection.commit()
            context = MigrationContext.configure(connection)
            with Operations.context(context), context.begin_transaction():
                if start in {"fresh", "main422"}:
                    repair.published.upgrade()
                if start == "both":
                    model.create(connection)
                if start == "invalid":
                    with context.autocommit_block(), pytest.raises(IntegrityError):
                        sql(
                            f"CREATE UNIQUE INDEX CONCURRENTLY {target} "
                            "ON api_usage (endpoint)"
                        )
                    invalid = _index(connection, target)
                    assert invalid is not None and not invalid[1]
                if start in {"predicate", "include", "keys", "swap"}:
                    definition = repair.DEFINITION
                    if start == "predicate":
                        definition += " AND status_code <> 499"
                    elif start == "include":
                        definition = definition.replace(", status_code", "")
                    else:
                        definition = definition.replace(
                            "account_id, timestamp", "timestamp, account_id"
                        )
                    sql(f"CREATE INDEX {target} ON api_usage {definition}")
                    if start == "swap":
                        sql(
                            f"CREATE INDEX {repair.SPARE} ON api_usage {repair.DEFINITION}"
                        )
                before = _index(connection, target)
                spare = _index(connection, repair.SPARE)
                repair.upgrade()
                built = _index(connection, target)
                assert built is not None and built[1:] == (True, expected[2])
                if start in {"fresh", "main422", "both"}:
                    assert built == before
                if spare:
                    assert built[0] == spare[0]
                assert _index(connection, old) is None
                assert _index(connection, repair.SPARE) is None
                repair.downgrade()
                assert _index(connection, target) == built
                repair.upgrade()
                assert _index(connection, target) == built
                assert sql(
                    "SELECT status_code, estimated_cost FROM api_usage ORDER BY status_code"
                ).all() == [(200, 1.25), (499, 0), (500, None)]
        finally:
            connection.rollback()
            sql("RESET search_path")
            sql(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            connection.commit()
