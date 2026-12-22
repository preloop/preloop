"""Untrusted costs are found once and then read by primary key."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_api_usage, untrusted_prices


@pytest.fixture(autouse=True)
def fresh() -> Iterator[None]:
    """Start and end without anything remembered."""
    untrusted_prices.forget()
    yield
    untrusted_prices.forget()


def _usage(
    db: Session, user: models.User, *, days_ago: int = 0, **values: Any
) -> models.ApiUsage:
    row = crud_api_usage.log_gateway_request(
        db,
        endpoint="/v1/messages",
        method="POST",
        status_code=200,
        duration=0.1,
        user_id=str(user.id),
        account_id=str(user.account_id),
        model_alias="example/model",
        provider_name="example",
        total_tokens=10,
        runtime_principal_type="codex",
        runtime_principal_id="sample",
        **{"estimated_cost": 1.0, **values},
    )
    row.timestamp = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=days_ago)
    db.flush()
    return row


def _read(db: Session, user: models.User, **window: Any) -> tuple[float, int]:
    rows = list(untrusted_prices.untrusted_costs(db, str(user.account_id), **window))
    return sum(row.cost for row in rows), sum(row.unpriced for row in rows)


@contextmanager
def _statements(db: Session) -> Iterator[list[str]]:
    seen: list[str] = []

    def record(conn: Any, cursor: Any, sql: str, *args: Any) -> None:
        if "FROM api_usage" in sql:
            seen.append(" ".join(sql.split()))

    bind = db.get_bind()
    event.listen(bind, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(bind, "before_cursor_execute", record)


def test_history_is_passed_once(db_session: Session, test_user: models.User) -> None:
    """Later reads look at recent traffic and at the rows already found."""
    old = _usage(db_session, test_user, days_ago=400, currency="EUR")
    _usage(db_session, test_user, days_ago=300)
    with _statements(db_session) as first:
        assert _read(db_session, test_user) == (1.0, 1)
    assert len(first) == 2 and "api_usage.timestamp >=" not in first[0]
    with _statements(db_session) as second:
        assert _read(db_session, test_user) == (1.0, 1)
    assert len(second) == 2
    assert second[0].count("api_usage.timestamp >=") == 2
    assert "api_usage.id = ANY" in second[1]
    # A new such row is found, and a repriced or deleted one is let go at once.
    _usage(db_session, test_user, cost_source="unpriced", estimated_cost=0.5)
    assert _read(db_session, test_user) == (1.5, 2)
    old.currency = "USD"
    db_session.flush()
    assert _read(db_session, test_user) == (0.5, 1)


def test_an_account_without_such_rows_costs_one_statement(
    db_session: Session, test_user: models.User, test_viewer_user: models.User
) -> None:
    """Nothing found means nothing more to read, and accounts stay apart."""
    _usage(db_session, test_user, days_ago=5)
    if test_viewer_user.account_id != test_user.account_id:
        _usage(db_session, test_viewer_user, days_ago=5, currency="EUR")
    for _ in range(2):
        with _statements(db_session) as seen:
            assert _read(db_session, test_user) == (0, 0)
        assert len(seen) == 1


def test_a_full_pass_repeats_after_its_interval(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old row that lost its trusted price in place is found by then."""
    old = _usage(db_session, test_user, days_ago=30)
    assert _read(db_session, test_user) == (0, 0)
    old.cost_source = "unpriced"
    db_session.flush()
    assert _read(db_session, test_user) == (0, 0)
    monkeypatch.setattr(untrusted_prices, "FULL_PASS_EVERY", timedelta(0))
    assert _read(db_session, test_user) == (1.0, 1)


def test_many_such_rows_are_read_and_not_remembered(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Past the limit nothing is dropped; the account is read in full."""
    monkeypatch.setattr(untrusted_prices, "MAX_KEPT_IDS", 2)
    for day in range(4):
        _usage(db_session, test_user, days_ago=day, currency="EUR")
    for _ in range(2):
        assert _read(db_session, test_user) == (4.0, 4)
    assert not untrusted_prices._known


def test_a_window_limits_the_sum(db_session: Session, test_user: models.User) -> None:
    """A page with dates corrects only what it shows."""
    for day in (1, 10, 100):
        _usage(db_session, test_user, days_ago=day, currency="EUR")
    now = datetime.now(UTC).replace(tzinfo=None)
    assert _read(db_session, test_user, start_date=now - timedelta(days=30)) == (2.0, 2)
    assert _read(
        db_session,
        test_user,
        start_date=now - timedelta(days=30),
        end_date=now - timedelta(days=5),
    ) == (1.0, 1)
