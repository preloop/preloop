"""Check sparse Inbox indexes against their PostgreSQL model definitions."""

from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Engine, Table, text
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.alembic.versions import inbox_sparse_indexes as migration
from preloop.models.crud import crud_api_usage


def test_inbox_sparse_indexes_replay(db_engine: Engine) -> None:
    """Replay the release without rebuilding valid indexes or changing their DDL."""
    schema = f"Inbox_{uuid4().hex}"
    with db_engine.connect() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            expected = {}
            tables = {}
            for model in (models.ApiUsage, models.ApprovalRequest):
                mapped = model.__table__
                assert isinstance(mapped, Table)
                tables[mapped.name] = mapped
                connection.execute(
                    text(
                        f'CREATE TABLE "{schema}".{mapped.name} (LIKE {mapped.name} INCLUDING DEFAULTS)'
                    )
                )
            connection.execute(text(f'SET search_path TO "{schema}"'))
            # Exercise both covering indexes at the four-byte UTF-8 limit.
            wide = "".join(chr(0x10000 + i * 137) for i in range(255 + 255 + 64))
            with Session(connection) as db:
                crud_api_usage.create(
                    db,
                    obj_in=dict(
                        endpoint="/example",
                        method="POST",
                        status_code=500,
                        duration=0.1,
                        account_id=uuid4(),
                        ai_model_id=uuid4(),
                        action_type="model_gateway",
                        total_tokens=1,
                        estimated_cost=None,
                        model_alias=wide[:255],
                        provider_name=wide[255:510],
                        error_class=wide[510:],
                    ),
                )
            for table, name, _ in migration.INDEXES:
                index = next(i for i in tables[table].indexes if i.name == name)
                index.create(connection)
                expected[name] = connection.scalar(
                    text("SELECT pg_get_indexdef(to_regclass(:name))"), {"name": name}
                )
                index.drop(connection)
            connection.commit()
            context = MigrationContext.configure(connection)
            with Operations.context(context), context.begin_transaction():
                migration.upgrade()
                original = {
                    name: connection.scalar(
                        text("SELECT to_regclass(:name)::oid"), {"name": name}
                    )
                    for name in expected
                }
                migration.upgrade()
                migration.downgrade()
                for name, definition in expected.items():
                    assert (
                        connection.scalar(
                            text(
                                "SELECT pg_get_indexdef(indexrelid) FROM pg_index "
                                "WHERE indexrelid = to_regclass(:name) "
                                "AND indexrelid = :original AND indisvalid"
                            ),
                            {"name": name, "original": original[name]},
                        )
                        == definition
                    )
        finally:
            connection.rollback()
            connection.execute(text("RESET search_path"))
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            connection.commit()
