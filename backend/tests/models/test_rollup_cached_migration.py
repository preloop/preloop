"""Migration 20270322_rollup_cached adds one nullable counter."""

import importlib.util
from pathlib import Path
from types import ModuleType

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect
from sqlalchemy.orm import Session

PATH = (
    Path(__file__).resolve().parents[2]
    / "preloop/models/alembic/versions/20270322_rollup_cached.py"
)


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("rollup_cached_migration", PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns(db: Session) -> dict[str, dict]:
    found = inspect(db.connection()).get_columns("activity_rollup")
    return {column["name"]: dict(column) for column in found}


def test_migration_down_and_up(db_session: Session) -> None:
    """Existing buckets stay NULL, which readers take as unknown."""
    migration = _load()
    with Operations.context(MigrationContext.configure(db_session.connection())):
        migration.downgrade()
        assert "cached_tokens" not in _columns(db_session)
        migration.upgrade()
    column = _columns(db_session)["cached_tokens"]
    assert column["nullable"] is True
    assert column["default"] is None
