"""Table size sampling: the catalog read, the growth figure and the gauges."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from opentelemetry import metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from sqlalchemy.orm import Session

from preloop.models.crud.database_size import (
    DatabaseSize,
    RelationSize,
    read_database_size,
)
from preloop.services import database_size_sampler as sampler_module
from preloop.services.database_size_sampler import DatabaseSizeSampler

NOW = datetime(2026, 1, 2, tzinfo=UTC)


def _size(total: int, **tables: int) -> DatabaseSize:
    return DatabaseSize(
        total_bytes=total,
        relations=tuple(
            RelationSize(
                name=name,
                heap_bytes=size - 3,
                toast_bytes=2,
                index_bytes=1,
                total_bytes=size,
                estimated_rows=7,
            )
            for name, size in tables.items()
        ),
    )


def test_catalog_read_lists_the_largest_tables(db_session: Session) -> None:
    """Parts never exceed the total, and the limit keeps the largest tables."""
    every = read_database_size(db_session, limit=10_000)
    assert "api_usage" in {item.name for item in every.relations}
    assert every.total_bytes > 0
    for item in every.relations:
        parts = item.heap_bytes + item.toast_bytes + item.index_bytes
        assert 0 <= parts <= item.total_bytes
        assert item.estimated_rows >= 0
    totals = [item.total_bytes for item in every.relations]
    assert totals == sorted(totals, reverse=True)
    assert read_database_size(db_session, limit=3).relations == every.relations[:3]


def test_growth_is_per_day_and_leaves_out_unknown_tables() -> None:
    """A table that was not listed before has no growth figure."""
    sampler = DatabaseSizeSampler()
    assert sampler.latest() is None
    sampler.add(_size(1_000, calls=100), now=NOW)
    assert sampler.growth_per_day() == (None, {})
    sampler.add(_size(1_600, calls=400, new=50), now=NOW + timedelta(hours=12))
    assert sampler.growth_per_day() == (1_200.0, {"calls": 600.0})


def test_growth_uses_the_last_day_only() -> None:
    """Samples older than the window are dropped."""
    sampler = DatabaseSizeSampler()
    for hours, total in ((0, 0), (12, 10_000), (36, 10_500)):
        sampler.add(_size(total), now=NOW + timedelta(hours=hours))
    assert sampler.growth_per_day() == (500.0, {})


def test_gauges_export_size_and_growth(monkeypatch: pytest.MonkeyPatch) -> None:
    """The exported points carry the table, the part and the figures."""
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    monkeypatch.setattr(metrics, "get_meter", provider.get_meter)
    sampler = DatabaseSizeSampler()
    sampler_module.register_gauges(sampler)
    sampler.add(_size(1_000, calls=100), now=NOW)
    sampler.add(_size(1_500, calls=300), now=NOW + timedelta(days=1))

    data = reader.get_metrics_data()
    assert data is not None
    points: dict[str, list[tuple[dict[str, Any], float]]] = {
        metric.name: [(dict(p.attributes), p.value) for p in metric.data.data_points]
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
    }
    assert points == {
        "preloop.database.size": [({}, 1_500)],
        "preloop.database.table.size": [
            ({"table": "calls", "part": "heap"}, 297),
            ({"table": "calls", "part": "toast"}, 2),
            ({"table": "calls", "part": "index"}, 1),
        ],
        "preloop.database.table.rows": [({"table": "calls"}, 7)],
        "preloop.database.growth": [({}, 500.0)],
        "preloop.database.table.growth": [({"table": "calls"}, 200.0)],
    }
    provider.shutdown()


def test_a_sample_logs_sizes_and_a_failure_does_not_raise(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The scheduler job always closes its session and never raises."""
    db = MagicMock()
    monkeypatch.setattr(sampler_module, "get_db_session", lambda: iter([db]))
    monkeypatch.setattr(sampler_module, "_sampler", DatabaseSizeSampler())
    monkeypatch.setattr(sampler_module, "_gauges_registered", True)
    read = MagicMock(return_value=_size(1_000, calls=100))
    monkeypatch.setattr(sampler_module, "read_database_size", read)
    monkeypatch.setattr(sampler_module.logger, "propagate", True)
    with caplog.at_level(logging.INFO, logger=sampler_module.__name__):
        sampler_module.sample_database_size()
        read.side_effect = RuntimeError("postgresql://user:hunter2@db")
        sampler_module.sample_database_size()

    assert "total_bytes=1000" in caplog.text
    assert "'table': 'calls'" in caplog.text
    assert "Database size sample failed: RuntimeError" in caplog.text
    assert "hunter2" not in caplog.text
    assert db.close.call_count == 2
