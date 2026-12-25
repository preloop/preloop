"""Supply the covering zero-price index to previously stamped consoles."""

from importlib import import_module

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270223_console_zero_repair"
down_revision = "20270222_console_key_repair"
branch_labels = None
depends_on = None

# Share the published snapshot, independent of later ORM changes.
published = import_module("preloop.models.alembic.versions.20270223_zero_status")
TARGET = published.NEW
SPARE = "ix_api_usage_console_zero_rebuild"
DEFINITION = (
    "(account_id, timestamp) INCLUDE "
    "(ai_model_id, model_alias, provider_name, status_code) "
    f"WHERE {published.PREDICATE}"
)


def _definition(schema: str, name: str) -> str | None:
    """Return normalized DDL, an empty string for invalid builds, or None."""
    row = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT i.indrelid = to_regclass(:table), i.indisvalid, "
                "i.indisunique, pg_get_indexdef(i.indexrelid) "
                "FROM pg_index i WHERE i.indexrelid = to_regclass(:idx)"
            ),
            {"table": f"{schema}.api_usage", "idx": f"{schema}.{name}"},
        )
        .one_or_none()
    )
    if row is None:
        return None
    owns_table, valid, unique, ddl = row
    if not owns_table or (valid and unique):
        raise RuntimeError(f"Unexpected index ownership or uniqueness: {name}")
    return ddl.partition(" USING ")[2] if valid else ""


def _expected(schema: str) -> str:
    """Let this PostgreSQL version canonicalize casts, keys and predicate."""
    bind = op.get_bind()
    bind.exec_driver_sql(
        f"CREATE TEMP TABLE console_zero_shape (LIKE {schema}.api_usage) ON COMMIT DROP"
    )
    bind.exec_driver_sql(
        f"CREATE INDEX console_zero_expected ON console_zero_shape {DEFINITION}"
    )
    ddl = bind.scalar(
        sa.text("SELECT pg_get_indexdef('pg_temp.console_zero_expected'::regclass)")
    )
    return ddl.partition(" USING ")[2]


def upgrade() -> None:
    """Build and verify replacement coverage before retiring any valid index."""
    bind = op.get_bind()
    current = bind.scalar(sa.select(sa.func.current_schema()))
    if not current:
        raise RuntimeError("No current schema for zero-price repair")
    schema = bind.dialect.identifier_preparer.quote_schema(current)
    expected = _expected(schema)
    # Entering autocommit drops the empty reference table. Only the real
    # index needs a concurrent build, under the bounded migration timeouts.
    with concurrent_index_ddl(op.get_context()):
        target = _definition(schema, TARGET)
        spare = _definition(schema, SPARE)
        if spare and spare != expected:
            raise RuntimeError(f"Incompatible rebuild index: {SPARE}")
        if spare == "":
            bind.exec_driver_sql(f"DROP INDEX CONCURRENTLY {schema}.{SPARE}")
            spare = None
        if target != expected:
            if target == "":
                bind.exec_driver_sql(f"DROP INDEX CONCURRENTLY {schema}.{TARGET}")
            # A valid but incorrect definition may be the only coverage left.
            # Keep it through the build and resume an interrupted swap.
            name = SPARE if target or spare else TARGET
            if not spare:
                bind.exec_driver_sql(
                    f"CREATE INDEX CONCURRENTLY {name} "
                    f"ON {schema}.api_usage {DEFINITION}"
                )
            if _definition(schema, name) != expected:
                raise RuntimeError(f"Invalid zero-price replacement: {name}")
            if name == SPARE:
                if target:
                    bind.exec_driver_sql(f"DROP INDEX CONCURRENTLY {schema}.{TARGET}")
                bind.exec_driver_sql(f"ALTER INDEX {schema}.{SPARE} RENAME TO {TARGET}")
        if _definition(schema, TARGET) != expected:
            raise RuntimeError(f"Invalid zero-price index: {TARGET}")
        for old in (SPARE, published.OLD):
            if _definition(schema, old) is not None:
                bind.exec_driver_sql(f"DROP INDEX CONCURRENTLY {schema}.{old}")


def downgrade() -> None:
    """Leave coverage intact until the published revision restores its index."""
