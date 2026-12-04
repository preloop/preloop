"""Tests for the SQLAlchemy connection pool monitor."""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from preloop.services.db_pool_monitor import (
    DEFAULT_INTERVAL_SECONDS,
    DEFAULT_WARN_RATIO,
    DbPoolMonitor,
    collect_pool_stats,
    db_monitoring_enabled,
    register_otel_pool_gauges,
)


@pytest.fixture(autouse=True)
def capture_monitor_logs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Isolate process-wide pool state and capture monitor warnings."""
    # Other suites may initialize the process-wide credential pool first.
    # Each monitor test controls which engines exist, including the auth pool.
    for factory in (
        "_auth_session_factory",
        "_permission_sync_factory",
    ):
        monkeypatch.setattr(f"preloop.models.db.session.{factory}", None)
    logger = logging.getLogger("preloop.services.db_pool_monitor")
    monkeypatch.setattr(logger, "handlers", [*logger.handlers, caplog.handler])
    # The handler is attached directly; propagation would capture it again at root.
    monkeypatch.setattr(logger, "propagate", False)


def make_pool(size=8, checked_out=0, checked_in=None, overflow=0):
    pool = MagicMock()
    pool.size.return_value = size
    pool.checkedout.return_value = checked_out
    pool.checkedin.return_value = (
        checked_in if checked_in is not None else max(size - checked_out, 0)
    )
    pool.overflow.return_value = overflow
    pool.status.return_value = (
        f"Pool size: {size} Connections in pool: {max(size - checked_out, 0)}"
    )
    return pool


def make_engine(pool):
    engine = MagicMock()
    engine.pool = pool
    engine.sync_engine.pool = pool
    return engine


def patch_engines(sync_engine=None, async_engine=None):
    return (
        patch(
            "preloop.models.db.session.get_engine_if_initialized",
            return_value=sync_engine,
        ),
        patch(
            "preloop.models.db.session.get_async_engine_if_initialized",
            return_value=async_engine,
        ),
        patch(
            "preloop.models.db.session._env_int",
            side_effect=lambda name, default: (
                12 if name == "DATABASE_MAX_OVERFLOW" else default
            ),
        ),
    )


class TestCollectPoolStats:
    def test_skips_uninitialized_engines(self):
        p1, p2, p3 = patch_engines(sync_engine=None, async_engine=None)
        with p1, p2, p3:
            assert collect_pool_stats() == []

    def test_reports_both_engines(self):
        sync_engine = make_engine(make_pool(size=8, checked_out=2))
        async_engine = make_engine(make_pool(size=8, checked_out=5, overflow=1))
        p1, p2, p3 = patch_engines(sync_engine, async_engine)
        with p1, p2, p3:
            stats = collect_pool_stats()

        assert [s["engine"] for s in stats] == ["sync", "async"]
        async_stats = stats[1]
        assert async_stats["checked_out"] == 5
        assert async_stats["overflow_in_use"] == 1
        # Ceiling is pool_size + max_overflow (12 from the patched env).
        assert async_stats["ceiling"] == 20

    def test_negative_overflow_clamped_to_zero(self):
        engine = make_engine(make_pool(size=8, checked_out=1, overflow=-7))
        p1, p2, p3 = patch_engines(sync_engine=engine)
        with p1, p2, p3:
            stats = collect_pool_stats()
        assert stats[0]["overflow_in_use"] == 0


class TestWarnThreshold:
    def test_warns_at_80_percent_of_ceiling(self, caplog):
        # Ceiling is 8 + 12 = 20; 16 checked out is exactly 80%.
        engine = make_engine(make_pool(size=8, checked_out=16, overflow=8))
        monitor = DbPoolMonitor(interval_seconds=30, warn_ratio=0.8)
        p1, p2, p3 = patch_engines(async_engine=engine)
        with p1, p2, p3, caplog.at_level(logging.WARNING):
            monitor.check_once()

        warnings = [
            r for r in caplog.records if "pool nearing exhaustion" in r.getMessage()
        ]
        assert len(warnings) == 1
        message = warnings[0].getMessage()
        assert "engine=async" in message
        assert "16/20" in message

    def test_quiet_below_threshold(self, caplog):
        engine = make_engine(make_pool(size=8, checked_out=10, overflow=2))
        monitor = DbPoolMonitor(interval_seconds=30, warn_ratio=0.8)
        p1, p2, p3 = patch_engines(async_engine=engine)
        with p1, p2, p3, caplog.at_level(logging.WARNING):
            monitor.check_once()

        assert not [
            r for r in caplog.records if "pool nearing exhaustion" in r.getMessage()
        ]


class TestEnvParsing:
    def test_invalid_env_falls_back_to_defaults(self, monkeypatch):
        monkeypatch.setenv("DB_MONITORING_INTERVAL", "30s")
        monkeypatch.setenv("DB_POOL_WARN_RATIO", "not-a-float")
        monitor = DbPoolMonitor()
        assert monitor.interval_seconds == DEFAULT_INTERVAL_SECONDS
        assert monitor.warn_ratio == DEFAULT_WARN_RATIO


class TestEnableFlag:
    def test_enabled_by_default(self, monkeypatch):
        monkeypatch.delenv("DB_MONITORING_ENABLED", raising=False)
        assert db_monitoring_enabled() is True

    @pytest.mark.parametrize("value", ["false", "0", "no", "OFF"])
    def test_disabled_values(self, monkeypatch, value):
        monkeypatch.setenv("DB_MONITORING_ENABLED", value)
        assert db_monitoring_enabled() is False

    def test_enabled_values(self, monkeypatch):
        monkeypatch.setenv("DB_MONITORING_ENABLED", "true")
        assert db_monitoring_enabled() is True


class TestOtelGauges:
    def test_registers_against_noop_meter(self):
        # With no meter provider configured the default no-op meter must
        # absorb the registration without errors.
        assert register_otel_pool_gauges() is True


def test_auth_pool_is_monitored_with_its_own_ceiling(monkeypatch, caplog):
    from preloop.models.db import session

    engine = make_engine(make_pool(size=2, checked_out=4, overflow=2))
    factory = MagicMock()
    factory.kw = {"bind": engine}
    monkeypatch.setattr(session, "_auth_session_factory", factory)
    monkeypatch.setenv("DATABASE_AUTH_MAX_OVERFLOW", "3")
    p1, p2, p3 = patch_engines()
    with p1, p2, p3, caplog.at_level(logging.WARNING):
        stats = DbPoolMonitor().check_once()
    assert len(stats) == 1
    assert stats[0]["engine"] == "auth"
    assert stats[0]["ceiling"] == 5
    assert "holds" in stats[0]
    assert "engine=auth checked_out=4/5" in caplog.text


def test_auth_pool_observation_does_not_initialize_engine(monkeypatch):
    from preloop.models.db import session

    monkeypatch.setattr(session, "_auth_session_factory", None)
    create = MagicMock()
    monkeypatch.setattr(session, "create_engine", create)
    assert session.get_auth_engine_if_initialized() is None
    create.assert_not_called()


@pytest.mark.asyncio
async def test_permission_pools_report_their_fixed_ceilings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The monitor includes initialized reserves without counting general overflow."""
    from preloop.models.db import session

    sync = make_engine(make_pool(size=2, checked_out=2))
    async_engine = MagicMock(
        sync_engine=make_engine(make_pool(size=3, checked_out=1)), dispose=AsyncMock()
    )
    monkeypatch.setattr(
        session, "_permission_sync_factory", MagicMock(kw={"bind": sync})
    )
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/test")
    monkeypatch.setattr(
        session, "create_async_engine", MagicMock(return_value=async_engine)
    )
    p1, p2, p3 = patch_engines()
    async with session.async_db_pool_scope():
        with session.permission_check_db_scope():
            session.get_async_session_factory()
        with p1, p2, p3:
            stats = collect_pool_stats()
    assert [(entry["engine"], entry["ceiling"]) for entry in stats] == [
        ("permission_sync", 2),
        ("permission_async", 3),
    ]
