"""Sample table sizes and growth, so a storage regression is visible in a day.

Runs in the scheduler, which is a single process, and reads the PostgreSQL
catalog only. Samples stay in memory: the gauges go to the OTLP metrics
backend, which keeps the history, and one log line per sample serves
deployments without one. Growth restarts from the first sample after a
restart. Nothing here alerts.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from preloop.models.crud.database_size import DatabaseSize, read_database_size
from preloop.models.db.session import get_db_session

logger = logging.getLogger(__name__)

SAMPLE_INTERVAL = timedelta(hours=1)
#: Growth is measured against the oldest sample inside this window.
GROWTH_WINDOW = timedelta(hours=24)
MAX_RELATIONS = 30
_LOGGED_RELATIONS = 5


@dataclass(frozen=True)
class _Sample:
    taken_at: datetime
    size: DatabaseSize


class DatabaseSizeSampler:
    """Hold the recent samples of one database and derive growth from them."""

    def __init__(self) -> None:
        self._samples: deque[_Sample] = deque()
        self._lock = threading.Lock()

    def add(self, size: DatabaseSize, *, now: Optional[datetime] = None) -> None:
        """Record one sample and forget those older than the growth window."""
        taken_at = now or datetime.now(timezone.utc)
        with self._lock:
            self._samples.append(_Sample(taken_at, size))
            while taken_at - self._samples[0].taken_at > GROWTH_WINDOW:
                self._samples.popleft()

    def latest(self) -> Optional[DatabaseSize]:
        """Return the newest sample, or ``None`` before the first one."""
        with self._lock:
            return self._samples[-1].size if self._samples else None

    def growth_per_day(self) -> tuple[Optional[float], dict[str, float]]:
        """Return bytes per day for the database and for each table.

        A table missing from the older sample is left out: it was too small
        to be listed then, so its growth is unknown rather than its full size.
        """
        with self._lock:
            if len(self._samples) < 2:
                return None, {}
            first, last = self._samples[0], self._samples[-1]
        days = (last.taken_at - first.taken_at) / timedelta(days=1)
        if days <= 0:
            return None, {}
        before = {item.name: item.total_bytes for item in first.size.relations}
        return (last.size.total_bytes - first.size.total_bytes) / days, {
            item.name: (item.total_bytes - before[item.name]) / days
            for item in last.size.relations
            if item.name in before
        }


_sampler = DatabaseSizeSampler()
_gauges_registered = False


def register_gauges(sampler: DatabaseSizeSampler) -> None:
    """Expose the sampler on the process meter; free when OTLP is off."""
    from opentelemetry import metrics
    from opentelemetry.metrics import CallbackOptions, Observation

    def size(_options: CallbackOptions) -> Iterable[Observation]:
        latest = sampler.latest()
        return [Observation(latest.total_bytes)] if latest else []

    def table_size(_options: CallbackOptions) -> Iterable[Observation]:
        latest = sampler.latest()
        return [
            Observation(value, {"table": item.name, "part": part})
            for item in (latest.relations if latest else ())
            for part, value in (
                ("heap", item.heap_bytes),
                ("toast", item.toast_bytes),
                ("index", item.index_bytes),
            )
        ]

    def table_rows(_options: CallbackOptions) -> Iterable[Observation]:
        latest = sampler.latest()
        return [
            Observation(item.estimated_rows, {"table": item.name})
            for item in (latest.relations if latest else ())
        ]

    def growth(_options: CallbackOptions) -> Iterable[Observation]:
        total, _tables = sampler.growth_per_day()
        return [] if total is None else [Observation(total)]

    def table_growth(_options: CallbackOptions) -> Iterable[Observation]:
        _total, tables = sampler.growth_per_day()
        return [Observation(value, {"table": name}) for name, value in tables.items()]

    meter = metrics.get_meter("preloop.database")
    gauges: tuple[tuple[str, Callable[..., Any], str, str], ...] = (
        ("size", size, "By", "Size of the database"),
        ("table.size", table_size, "By", "Bytes per table and part"),
        ("table.rows", table_rows, "{row}", "Planner row estimate per table"),
        ("growth", growth, "By/d", "Database growth per day"),
        ("table.growth", table_growth, "By/d", "Table growth per day"),
    )
    for name, callback, unit, description in gauges:
        meter.create_observable_gauge(
            f"preloop.database.{name}",
            callbacks=[callback],
            unit=unit,
            description=description,
        )


def sample_database_size() -> None:
    """Take one sample. Never raises: this is monitoring."""
    global _gauges_registered
    try:
        db = next(get_db_session())
        try:
            size = read_database_size(db, limit=MAX_RELATIONS)
        finally:
            db.close()
        _sampler.add(size)
        if not _gauges_registered:
            from preloop.services.otel_export import start_export

            start_export()
            register_gauges(_sampler)
            _gauges_registered = True
        total_growth, table_growth = _sampler.growth_per_day()
        logger.info(
            "Database size: total_bytes=%d growth_bytes_per_day=%s largest=%s",
            size.total_bytes,
            None if total_growth is None else round(total_growth),
            [
                {
                    "table": item.name,
                    "bytes": item.total_bytes,
                    "growth_bytes_per_day": (
                        round(table_growth[item.name])
                        if item.name in table_growth
                        else None
                    ),
                }
                for item in size.relations[:_LOGGED_RELATIONS]
            ],
        )
    except Exception as exc:  # noqa: BLE001 - monitoring must not stop the scheduler
        logger.warning("Database size sample failed: %s", type(exc).__name__)
