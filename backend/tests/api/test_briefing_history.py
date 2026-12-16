"""Sparse operational counts never project backwards across missing coverage."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import briefing_snapshot, overview_pulse
from preloop.models.crud.console_briefing import Read, Result
from preloop.models.crud.console_inbox import InboxAccess


def test_observations(
    db_session: Session, test_user: models.User, test_viewer_user: models.User
) -> None:
    """Boundaries, missing buckets, delayed writes and account isolation."""
    start = datetime(2026, 1, 1, 0, 30, tzinfo=UTC)
    w = overview_pulse.resolve_window(start, start + timedelta(days=4), "day")

    def record(
        hours: float, count: int, user: models.User = test_user
    ) -> list[int | None] | None:
        return briefing_snapshot.observe(
            db_session,
            user.account_id,
            "a" * 64,
            "inventory.agents",
            start + timedelta(hours=hours),
            w,
            count,
        )

    assert record(-1, 15) is None
    assert record(0, 0) is None
    assert record(96, 10) is None
    assert record(24, 7, test_viewer_user) is None
    assert record(48, 4) == [0, None, 4, None, None]
    assert record(48, 5) == [0, None, 4, None, None]
    assert record(49, 6) == [0, None, 6, None, None]
    record(48.5, 20)
    assert record(72, 10) == [0, None, 6, 10, None]


def test_scope_and_measure(db_session: Session, test_user: models.User) -> None:
    """No trend across a scope, coverage, metric or period change."""

    def sample(
        day: int,
        access: str = "flows",
        metric: str = "flows",
        period: str = "7d",
        coverage: str = "complete",
    ) -> Result:
        r = Read(
            db_session,
            test_user,
            "scope",
            None,
            {access},
            InboxAccess(),
            period,
            datetime(2026, 1, day, 12, tzinfo=UTC),
        )
        result = Result("objects")
        r.history(result, {metric: day}, metric, coverage)
        return result

    assert sample(1).series is None
    assert sample(2, access="agents").series is None
    assert sample(2, metric="agents").series is None
    assert sample(2, period="30d").series is None
    assert sample(2, coverage="partial").series is None
    assert sample(3).series == [None] * 5 + [1, None, 3]


def test_history_failure_keeps_live_count(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failing snapshot table is independent of the current inventory count."""
    from sqlalchemy.exc import SQLAlchemyError

    def fail(*args: object) -> None:
        raise SQLAlchemyError("history unavailable")

    monkeypatch.setattr(briefing_snapshot, "observe", fail)
    read = Read(
        db_session,
        test_user,
        "scope",
        None,
        {"agents"},
        InboxAccess(),
        "7d",
        datetime.now(UTC),
    )
    result = Result("objects", 12, visible=True)
    read.history(result, {"inventory.agents": 12}, "inventory.agents")
    assert result.headline == 12 and result.visible and result.series is None
    assert result.coverage["history"] == "unavailable"
