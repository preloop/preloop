"""Table size sampling: the catalog read, the growth figure and the gauges."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from opentelemetry import metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from sqlalchemy.orm import Session

from preloop.models import models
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
    sampler.restore([(NOW, _size(1_000, calls=100))])
    assert sampler.growth_per_day() == (None, {})
    sampler.restore(
        [
            (NOW, _size(1_000, calls=100)),
            (NOW + timedelta(hours=12), _size(1_600, calls=400, new=50)),
        ]
    )
    assert sampler.growth_per_day() == (1_200.0, {"calls": 600.0})


def test_growth_spans_a_gap_but_daily_ratio_requires_adjacent_dates(
    db_session: Session,
) -> None:
    """Use elapsed time for growth even after a day without a sample."""
    from preloop.models.crud.database_size import read_history, take_snapshot

    sampler = DatabaseSizeSampler()
    first = take_snapshot(db_session, NOW)
    assert first
    second = take_snapshot(db_session, NOW + timedelta(days=2))
    assert second is not None
    second.total_bytes = first.total_bytes + 800
    second.gateway_calls = 2
    db_session.flush()
    sampler.restore(read_history(db_session))
    assert sampler.growth_per_day()[0] == 400
    latest = sampler.latest()
    assert latest and latest.bytes_per_call is None
    third = take_snapshot(db_session, NOW + timedelta(days=3))
    assert third is not None
    third.total_bytes = second.total_bytes + 500
    third.budget_bytes = second.budget_bytes + 80
    third.gateway_calls = 2
    db_session.flush()
    sampler.restore(read_history(db_session))
    assert sampler.growth_per_day()[0] == 500
    latest = sampler.latest()
    assert latest and latest.bytes_per_call == 40


def test_gauges_export_size_and_growth(monkeypatch: pytest.MonkeyPatch) -> None:
    """The exported points carry the table, the part and the figures."""
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    monkeypatch.setattr(metrics, "get_meter", provider.get_meter)
    sampler = DatabaseSizeSampler()
    sampler_module.register_gauges(sampler)
    sampler.restore([(NOW, _size(1_000, calls=100))])
    sampler.restore(
        [
            (NOW, _size(1_000, calls=100)),
            (
                NOW + timedelta(days=1),
                replace(_size(1_500, calls=300), gateway_calls=10, bytes_per_call=20),
            ),
        ]
    )

    data = reader.get_metrics_data()
    assert data is not None
    points: dict[str, list[tuple[dict[str, Any], float]]] = {
        metric.name: [(dict(p.attributes), p.value) for p in metric.data.data_points]
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
    }
    assert points == {
        "preloop.database.sample_time": [({}, (NOW + timedelta(days=1)).timestamp())],
        "preloop.database.gateway.calls": [({}, 10)],
        "preloop.database.gateway.bytes_per_call": [({}, 20)],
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
    read = MagicMock(return_value=[(NOW, _size(1_000, calls=100))])
    monkeypatch.setattr(sampler_module, "read_history", read)
    monkeypatch.setattr(sampler_module.logger, "propagate", True)
    with caplog.at_level(logging.INFO, logger=sampler_module.__name__):
        sampler_module.refresh_database_gauges()
        read.side_effect = RuntimeError("postgresql://user:hunter2@db")
        sampler_module.refresh_database_gauges()

    assert "total_bytes=1000" in caplog.text
    assert "'table': 'calls'" in caplog.text
    assert "Database size sample failed: RuntimeError" in caplog.text
    assert "hunter2" not in caplog.text
    assert db.close.call_count == 2


def test_daily_snapshot(db_session: Session) -> None:
    """Persist once, include small budget tables and expire the 401st day."""
    from preloop.models.crud import database_size as sizes

    first = sizes.take_snapshot(db_session, NOW)
    assert first is not None
    assert len(first.relations) == 30
    assert first.budget_bytes == read_database_size(db_session, limit=1).budget_bytes
    assert first.budget_bytes > 0
    assert sizes.take_snapshot(db_session, NOW + timedelta(hours=1)) is None
    assert sizes.take_snapshot(db_session, NOW + timedelta(days=399))
    assert len(sizes.latest_snapshots(db_session)) == 2
    assert sizes.take_snapshot(db_session, NOW + timedelta(days=400))
    assert db_session.get(type(first), first.id) is None


def test_daily_ratio() -> None:
    """Report signed net growth only for adjacent samples with calls."""
    from preloop.models.crud.database_size import daily_ratio

    assert daily_ratio(100, 160, 3) == 20
    assert daily_ratio(160, 100, 3) == -20
    assert daily_ratio(100, 160, 0) is None
    assert daily_ratio(None, 160, 3) is None


def test_gateway_day(db_session: Session, test_user: models.User) -> None:
    """Include failures and unowned calls, excluding imports and the next day."""
    from preloop.models.crud.database_size import gateway_calls_for_day

    for offset, action, account in (
        (-86400, "model_gateway", test_user.account_id),
        (-1, "model_gateway", None),
        (0, "model_gateway", test_user.account_id),
        (-86401, "model_gateway", None),
        (-1, "imported_usage", test_user.account_id),
        (-1, None, None),
    ):
        db_session.add(
            models.ApiUsage(
                account_id=account,
                action_type=action,
                timestamp=NOW.replace(tzinfo=None) + timedelta(seconds=offset),
                duration=0,
                endpoint="/example",
                method="POST",
                status_code=500,
            )
        )
    db_session.flush()
    assert gateway_calls_for_day(db_session, NOW) == 2


def test_retry_enriches_existing_snapshot(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A redelivery can finish a failed count without resampling the catalog."""
    from preloop.models.crud import database_size as sizes

    count = MagicMock(side_effect=[TimeoutError(), 3])
    monkeypatch.setattr(sizes, "gateway_calls_for_day", count)
    with pytest.raises(TimeoutError):
        sizes.record_daily_storage(db_session)
    original = sizes.latest_snapshots(db_session)[0]
    assert original.gateway_calls is None
    read = MagicMock(side_effect=AssertionError("duplicate catalog read"))
    monkeypatch.setattr(sizes, "read_database_size", read)
    sizes.record_daily_storage(db_session)
    sizes.record_daily_storage(db_session)
    assert original.gateway_calls == 3
    assert count.call_count == 2


@pytest.mark.parametrize(
    ("first_delay", "second_delay", "ratio"),
    [(1800, 1800, 40), (1801, 0, None), (0, 43200, None)],
)
def test_late_samples_keep_growth(
    db_session: Session, first_delay: int, second_delay: int, ratio: int | None
) -> None:
    """Only near-midnight snapshots represent a full UTC day of calls."""
    from preloop.models.crud import database_size as sizes

    first = NOW + timedelta(seconds=first_delay)
    second = NOW + timedelta(days=1, seconds=second_delay)
    before = sizes.take_snapshot(db_session, first)
    after = sizes.take_snapshot(db_session, second)
    assert before and after
    after.total_bytes = before.total_bytes + 500
    after.budget_bytes = before.budget_bytes + 80
    after.gateway_calls = 2
    db_session.flush()
    sampler = DatabaseSizeSampler()
    sampler.restore(sizes.read_history(db_session))
    assert sampler.timestamp() == second.timestamp()
    assert sampler.growth_per_day()[0] == pytest.approx(
        500 * timedelta(days=1).total_seconds() / (second - first).total_seconds()
    )
    latest = sampler.latest()
    assert latest and latest.bytes_per_call == ratio


def test_retry_missing_counts_across_rollover(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retry seven observation dates, preserving completed counts and gaps."""
    from preloop.models.crud import database_size as sizes

    today = datetime.now(UTC)
    rows = {
        age: sizes.take_snapshot(db_session, today - timedelta(days=age))
        for age in (7, 6, 3, 1)
    }
    completed = rows[3]
    assert completed
    completed.gateway_calls = 0
    count = MagicMock(side_effect=lambda db, when: (today.date() - when.date()).days)
    monkeypatch.setattr(sizes, "gateway_calls_for_day", count)
    sizes.record_daily_storage(db_session)
    sizes.record_daily_storage(db_session)
    assert {age: row.gateway_calls for age, row in rows.items() if row} == {
        7: None,
        6: 6,
        3: 0,
        1: 1,
    }
    assert sizes.latest_snapshots(db_session)[0].gateway_calls == 0
    assert count.call_count == 3
