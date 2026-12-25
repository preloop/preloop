"""Daily size figures from the PostgreSQL catalog."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime, time, timedelta

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from preloop.models import models

#: Tables a gateway call may write. Adding one is a decision about storage:
#: say in the PR what it holds that the others do not.
CALL_TABLES = frozenset(
    {
        "api_usage",
        "audit_log",
        "audit_outbox",
        "budget_spend_activities",
        "gateway_call_body",
        "gateway_request_context",
        "gateway_usage_search_document",
        "runtime_session",
        "runtime_session_activity",
        "session_search_document",
    }
)


@dataclass(frozen=True)
class RelationSize:
    """Bytes on disk of one table, split by where they are."""

    name: str
    heap_bytes: int
    toast_bytes: int
    index_bytes: int
    total_bytes: int
    estimated_rows: int


@dataclass(frozen=True)
class DatabaseSize:
    """Size of the current database and of its largest tables."""

    total_bytes: int
    relations: tuple[RelationSize, ...]
    budget_bytes: int = 0
    gateway_calls: int | None = None
    bytes_per_call: float | None = None


# File sizes and planner estimates only; no user table is read. The size
# functions briefly take the weakest table lock, so a waiting DDL statement
# could queue behind them: both timeouts are short for that reason.
_RELATIONS = text(
    """
    WITH sizes AS MATERIALIZED (
    SELECT
        COALESCE(pg_partition_root(c.oid), c.oid) AS root_oid,
        CASE WHEN n.nspname = 'public' THEN c.relname
             ELSE n.nspname || '.' || c.relname END AS name,
        COALESCE(pg_relation_size(c.oid), 0) AS heap_bytes,
        COALESCE(pg_total_relation_size(NULLIF(c.reltoastrelid, 0)), 0)
            AS toast_bytes,
        COALESCE(pg_indexes_size(c.oid), 0) AS index_bytes,
        COALESCE(pg_total_relation_size(c.oid), 0) AS total_bytes,
        GREATEST(c.reltuples, 0)::bigint AS estimated_rows
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind IN ('r', 'm')
      AND c.relpersistence <> 't'
      AND n.nspname NOT IN ('pg_catalog', 'information_schema')
    )
    SELECT sizes.*,
        SUM(CASE WHEN root_oid IN (
            SELECT to_regclass(t) FROM unnest(CAST(:tables AS text[])) AS t
        ) THEN total_bytes ELSE 0 END) OVER () AS budget_bytes
    FROM sizes
    ORDER BY total_bytes DESC, name
    LIMIT :limit
    """
)


def read_database_size(db: Session, *, limit: int = 30) -> DatabaseSize:
    """Return the database size and its largest tables.

    Args:
        db: Session to read with. The statement limits apply to its current
            transaction only.
        limit: How many tables to return, largest first.
    """
    db.execute(text("SET LOCAL lock_timeout = '2s'"))
    db.execute(text("SET LOCAL statement_timeout = '15s'"))
    total = db.execute(text("SELECT pg_database_size(current_database())")).scalar_one()
    rows = (
        db.execute(_RELATIONS, {"limit": limit, "tables": sorted(CALL_TABLES)})
        .mappings()
        .all()
    )
    return DatabaseSize(
        total_bytes=int(total),
        budget_bytes=int(rows[0].budget_bytes) if rows else 0,
        relations=tuple(
            RelationSize(
                row.name,
                row.heap_bytes,
                row.toast_bytes,
                row.index_bytes,
                row.total_bytes,
                row.estimated_rows,
            )
            for row in rows
        ),
    )


def daily_ratio(before: int | None, after: int, calls: int | None) -> float | None:
    """Return signed disk growth per call when both inputs are available."""
    return (after - before) / calls if before is not None and calls else None


def take_snapshot(db: Session, now: datetime) -> models.DatabaseSizeSample | None:
    """Take a catalog snapshot once per UTC day under a transaction lock.

    Args:
        db: Worker transaction. The caller commits and releases the lock.
        now: A timezone-aware observation time.
    """
    now = now.astimezone(UTC)
    day = now.date()
    sample = models.DatabaseSizeSample
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(20270308, 1)")):
        return None
    if db.scalar(select(sample.id).where(sample.day == day)):
        return None
    size = read_database_size(db)
    row = sample(
        day=day,
        taken_at=now,
        total_bytes=size.total_bytes,
        budget_bytes=size.budget_bytes,
        relations=[asdict(item) for item in size.relations],
    )
    db.add(row)
    db.execute(delete(sample).where(sample.day <= day - timedelta(days=400)))
    db.flush()
    return row


def latest_snapshots(db: Session) -> list[models.DatabaseSizeSample]:
    """Return the two most recent observations, newest first."""
    sample = models.DatabaseSizeSample
    return list(db.scalars(select(sample).order_by(sample.day.desc()).limit(2)))


def gateway_calls_for_day(db: Session, midnight: datetime) -> int:
    """Count the preceding UTC day's gateway records, including unowned rows.

    Each subquery uses ix_api_usage_account_action_ts. Keep this accounting
    query separate from the catalog snapshot so a timeout cannot lose sizes.
    """
    end = midnight.astimezone(UTC).replace(
        hour=0, minute=0, second=0, microsecond=0, tzinfo=None
    )
    db.execute(text("SET LOCAL statement_timeout = '15s'"))
    return int(
        db.execute(
            text("""
        SELECT COALESCE(sum((
            SELECT count(*) FROM api_usage u
            WHERE u.account_id = a.id AND u.action_type = 'model_gateway'
              AND u.timestamp >= :start AND u.timestamp < :end
        )), 0) + (
            SELECT count(*) FROM api_usage u
            WHERE u.account_id IS NULL AND u.action_type = 'model_gateway'
              AND u.timestamp >= :start AND u.timestamp < :end
        ) FROM account a
    """),
            {"start": end - timedelta(days=1), "end": end},
        ).scalar_one()
    )


def record_daily_storage(db: Session) -> None:
    """Commit physical sizes before enriching the sample with usage counts."""
    now = datetime.now(UTC)
    take_snapshot(db, now)
    db.commit()

    # Commit each count independently so an older timeout cannot undo today's.
    sample = models.DatabaseSizeSample
    missing = (
        select(sample)
        .where(
            sample.day.between(now.date() - timedelta(days=6), now.date()),
            sample.gateway_calls.is_(None),
        )
        .order_by(sample.day.desc())
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    while (row := db.scalar(missing)) is not None:
        row.gateway_calls = gateway_calls_for_day(db, row.taken_at)
        db.commit()


def _near_midnight(row: models.DatabaseSizeSample) -> bool:
    """Check the delay from the start of the sample's UTC date."""
    midnight = datetime.combine(row.day, time.min, tzinfo=UTC)
    return timedelta(0) <= row.taken_at - midnight <= timedelta(minutes=30)


def read_history(db: Session) -> list[tuple[datetime, DatabaseSize]]:
    """Load consecutive observations in chronological order for the gauges."""
    history: list[tuple[datetime, DatabaseSize]] = []
    previous = None
    for row in reversed(latest_snapshots(db)):
        baseline = None
        if (
            previous is not None
            and row.day - previous.day == timedelta(days=1)
            and _near_midnight(previous)
            and _near_midnight(row)
        ):
            baseline = previous.budget_bytes
        size = DatabaseSize(
            total_bytes=row.total_bytes,
            relations=tuple(RelationSize(**item) for item in row.relations),
            budget_bytes=row.budget_bytes,
            gateway_calls=row.gateway_calls,
            bytes_per_call=daily_ratio(
                baseline,
                row.budget_bytes,
                row.gateway_calls,
            ),
        )
        history.append((row.taken_at, size))
        previous = row
    return history
