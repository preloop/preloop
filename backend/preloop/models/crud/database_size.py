"""Read-only size figures from the PostgreSQL catalog."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session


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


# File sizes and planner estimates only; no user table is read. The size
# functions briefly take the weakest table lock, so a waiting DDL statement
# could queue behind them: both timeouts are short for that reason.
_RELATIONS = text(
    """
    SELECT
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
    rows = db.execute(_RELATIONS, {"limit": limit}).mappings()
    return DatabaseSize(
        total_bytes=int(total),
        relations=tuple(RelationSize(**row) for row in rows),
    )
