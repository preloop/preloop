"""The gateway_call_body tables as migrated, and the models that mirror them."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import text
from sqlalchemy.orm import Session

from preloop.models.crud.gateway_call_body import (
    MONTHS_AHEAD,
    add_months,
    crud_gateway_call_body,
    month_of,
)
from preloop.models.migration_runtime import include_name
from preloop.models.models.base import Base

TABLES = {"gateway_call_body", "gateway_request_context"}


def test_models_match_the_migration(db_session: Session) -> None:
    """Autogenerate finds nothing to change, and leaves the partitions alone."""
    context = MigrationContext.configure(
        db_session.connection(),
        opts={"include_name": include_name},
    )

    def mentions(value: Any) -> bool:
        if isinstance(value, (list, tuple)):
            return any(mentions(item) for item in value)
        table = getattr(value, "table", value)
        name = value if isinstance(value, str) else getattr(table, "name", None)
        return isinstance(name, str) and name.startswith(tuple(TABLES))

    diffs = compare_metadata(context, Base.metadata)
    assert [diff for diff in diffs if mentions(diff)] == []


def test_partitions_cover_the_coming_months(db_session: Session) -> None:
    months = crud_gateway_call_body.partition_months(db_session)
    first = month_of(datetime.now(UTC))
    missing = {add_months(first, step) for step in range(MONTHS_AHEAD - 1)} - set(
        months
    )
    # A database migrated some months ago has older ones as well.
    assert not missing


def test_large_columns_use_lz4_where_the_server_has_it(db_session: Session) -> None:
    supported = db_session.execute(
        text(
            "SELECT 'lz4' = ANY(enumvals) FROM pg_settings "
            "WHERE name = 'default_toast_compression'"
        )
    ).scalar()
    methods = db_session.execute(
        text(
            "SELECT DISTINCT a.attcompression::text FROM pg_attribute a "
            "WHERE a.attname IN ('body', 'preview') AND (a.attrelid = "
            "'gateway_request_context'::regclass OR a.attrelid IN (SELECT inhrelid "
            "FROM pg_inherits WHERE inhparent = 'gateway_call_body'::regclass))"
        )
    ).scalars()
    assert set(methods) == ({"l"} if supported else {""})
