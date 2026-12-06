"""The Fleet activity index: migration, model declaration and query plan.

``ix_audit_log_tool_call_account_ts`` is what keeps the Overview's Fleet
activity read bounded by the window rather than by the account's history.
Three ways to lose it silently are pinned: an invalid leftover from an
interrupted CONCURRENTLY build, a model that does not declare it (the next
autogenerate would drop it), and a query whose shape no longer matches the
index's WHERE clause.
"""

import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from random import Random

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.orm import Session

from preloop.models.models.base import Base

INDEX = "ix_audit_log_tool_call_account_ts"
MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "preloop"
    / "models"
    / "alembic"
    / "versions"
    / "20270110_audit_tool_call_ts_idx.py"
)


def _load_migration():  # type: ignore[no-untyped-def]
    """Import the migration module by path (its name starts with digits)."""
    spec = importlib.util.spec_from_file_location(
        "audit_tool_call_ts_idx_migration", MIGRATION_PATH
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _index_valid(connection, name: str):  # type: ignore[no-untyped-def]
    return connection.execute(
        text(
            "SELECT i.indisvalid FROM pg_index i "
            "JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = :name"
        ),
        {"name": name},
    ).scalar()


def test_upgrade_rebuilds_an_invalid_leftover_index(db_engine) -> None:  # type: ignore[no-untyped-def]
    """A retried upgrade must not keep a half-built index."""
    migration = _load_migration()
    with db_engine.connect().execution_options(
        isolation_level="AUTOCOMMIT"
    ) as connection:
        assert _index_valid(connection, INDEX) is True, "run alembic upgrade head"
        connection.execute(
            text(
                "UPDATE pg_index SET indisvalid = false "
                "WHERE indexrelid = CAST(:name AS regclass)"
            ),
            {"name": INDEX},
        )
        try:
            assert _index_valid(connection, INDEX) is False
            connection.commit()
            context = MigrationContext.configure(connection)
            with context.begin_transaction(), Operations.context(context):
                migration.upgrade()
            assert _index_valid(connection, INDEX) is True
        finally:
            with db_engine.connect().execution_options(
                isolation_level="AUTOCOMMIT"
            ) as repair:
                if _index_valid(repair, INDEX) is not True:
                    repair.execute(text(f"REINDEX INDEX {INDEX}"))


def test_model_metadata_declares_the_index(db_session: Session) -> None:
    """Autogenerate must not see the migrated index as one to drop."""
    context = MigrationContext.configure(db_session.connection())
    diffs = compare_metadata(context, Base.metadata)

    def mentions_index(diff) -> bool:  # type: ignore[no-untyped-def]
        items = diff if isinstance(diff, list) else [diff]
        return any(
            getattr(item[1], "name", None) == INDEX
            for item in items
            if isinstance(item, tuple) and len(item) > 1
        )

    assert [diff for diff in diffs if mentions_index(diff)] == []


def test_fleet_activity_reads_the_window_from_the_index(db_session: Session) -> None:
    """The activity count is a range scan of the partial index."""
    from sqlalchemy import func, insert, select

    from preloop.models import models
    from preloop.models.crud import crud_account
    from preloop.models.crud import overview_pulse as pulse

    window = pulse.resolve_window(
        datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC), "day"
    )
    a = models.AuditLog
    target = crud_account.create(db_session, obj_in={"organization_name": "Example A"})
    other = crud_account.create(db_session, obj_in={"organization_name": "Example B"})
    # Account, action and time alone each match many rows. Give the planner
    # stable statistics for a case where only the combined range is selective.
    history, recent = datetime(2026, 10, 1), datetime(2026, 11, 15)
    rows = (
        [(other.id, history)] * 6000
        + [(target.id, history)] * 750
        + [(other.id, recent)] * 750
        + [(target.id, recent)]
    )
    Random(0).shuffle(rows)
    db_session.execute(
        insert(a),
        [
            {
                "account_id": account_id,
                "timestamp": timestamp,
                "action": pulse.TOOL_CALL_ACTION,
                "status": "success",
            }
            for account_id, timestamp in rows
        ],
    )
    db_session.execute(text("ANALYZE audit_log"))
    statement = (
        select(
            func.date_trunc(window.granularity, a.timestamp),
            func.count(),
            func.count().filter(a.status.in_(pulse.ERROR_STATUSES)),
        )
        .where(
            a.account_id == target.id,
            a.action == pulse.TOOL_CALL_ACTION,
            a.timestamp >= window.since,
            a.timestamp < window.until,
        )
        .group_by(func.date_trunc(window.granularity, a.timestamp))
    )
    compiled = statement.compile(
        dialect=db_session.get_bind().dialect,
        compile_kwargs={"literal_binds": True},
    )
    db_session.execute(text("SET LOCAL enable_seqscan = off"))
    db_session.execute(text("SET LOCAL enable_bitmapscan = off"))
    plan = "\n".join(row[0] for row in db_session.execute(text(f"EXPLAIN {compiled}")))
    assert INDEX in plan, plan
