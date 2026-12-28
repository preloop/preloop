"""The REST API tables match their models and can be removed again."""

import importlib.util
from pathlib import Path
from types import ModuleType

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from preloop.models import models

TABLES = {"rest_api_service", "rest_api_operation"}


def _migration(name: str) -> ModuleType:
    """Load one migration by its file name."""
    path = Path(__file__).resolve().parents[2] / "preloop/models/alembic/versions"
    spec = importlib.util.spec_from_file_location(name, path / f"{name}.py")
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_rest_api_migration_round_trip(db_session: Session) -> None:
    """Downgrade, upgrade again and compare the result with the models."""
    tables, base_urls = (
        _migration("rest_api_services"),
        _migration("20270315_rest_api_base_urls"),
    )
    connection = db_session.connection()
    context = MigrationContext.configure(
        connection,
        opts={
            "compare_type": True,
            "include_name": lambda name, kind, _: kind != "table" or name in TABLES,
        },
    )
    with Operations.context(context):
        base_urls.downgrade()
        tables.downgrade()
        assert not TABLES & set(inspect(connection).get_table_names())
        tables.upgrade()
        base_urls.upgrade()
    drift = [
        change
        for change in compare_metadata(context, models.Base.metadata)
        if any(table in repr(change) for table in TABLES)
        # The base model asks for a second index on every primary key.
        and not (change[0] == "add_index" and change[1].name.endswith("_id"))
    ]
    assert drift == []
