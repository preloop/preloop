"""Export the worker's persisted daily storage observations through OTLP."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

from preloop.models.crud.database_size import DatabaseSize, read_history
from preloop.models.db.session import get_db_session

logger = logging.getLogger(__name__)

REFRESH_INTERVAL = timedelta(minutes=5)
_LOGGED_RELATIONS = 5


@dataclass(frozen=True)
class _Sample:
    taken_at: datetime
    size: DatabaseSize


class DatabaseSizeSampler:
    """Hold the recent samples of one database and derive growth from them."""

    def __init__(self) -> None:
        self._samples: list[_Sample] = []
        self._lock = threading.Lock()

    def restore(self, history: list[tuple[datetime, DatabaseSize]]) -> None:
        """Atomically refresh both days, allowing small scheduling delays."""
        with self._lock:
            self._samples = [_Sample(*item) for item in history]

    def timestamp(self) -> float | None:
        """Return the latest observation time for freshness checks."""
        with self._lock:
            return self._samples[-1].taken_at.timestamp() if self._samples else None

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

    def per_call(_options: CallbackOptions) -> Iterable[Observation]:
        latest = sampler.latest()
        if latest is None or latest.bytes_per_call is None:
            return []
        return [Observation(latest.bytes_per_call)]

    def calls(_options: CallbackOptions) -> Iterable[Observation]:
        latest = sampler.latest()
        if latest is None or latest.gateway_calls is None:
            return []
        return [Observation(latest.gateway_calls)]

    def timestamp(_options: CallbackOptions) -> Iterable[Observation]:
        value = sampler.timestamp()
        return [] if value is None else [Observation(value)]

    meter = metrics.get_meter("preloop.database")
    gauges: tuple[tuple[str, Callable[..., Any], str, str], ...] = (
        (
            "gateway.bytes_per_call",
            per_call,
            "By/{call}",
            "Net storage change per gateway call",
        ),
        ("gateway.calls", calls, "{call}", "Gateway calls on the preceding UTC day"),
        ("sample_time", timestamp, "s", "UTC sample time since Unix epoch"),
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


def refresh_database_gauges() -> None:
    """Read the latest observations. Never raises: this is monitoring."""
    global _gauges_registered
    try:
        db = next(get_db_session())
        try:
            history = read_history(db)
        finally:
            db.close()
        previous = _sampler.timestamp()
        _sampler.restore(history)
        if not history:
            return
        taken_at, size = history[-1]
        if not _gauges_registered:
            from preloop.services.otel_export import start_export

            start_export()
            register_gauges(_sampler)
            _gauges_registered = True
        if previous == taken_at.timestamp():
            return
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
