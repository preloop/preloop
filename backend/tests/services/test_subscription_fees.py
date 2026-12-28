"""Calendar and assignment boundaries for plan-price estimates."""

from datetime import date, datetime, UTC, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from preloop.models import models
from preloop.services.subscription_fees import buckets, fee_lines, summarize


def plan(amount: int = 200) -> models.ProviderSubscription:
    """Return one monthly USD subscription."""
    return models.ProviderSubscription(
        id=uuid4(),
        provider="other",
        currency="USD",
        price_source="manual",
        price_basis="flat",
        price_amount=Decimal(amount),
        billing_period="monthly",
    )


@pytest.mark.parametrize(
    ("amount", "first", "last", "expected"),
    [
        (200, "2026-11-01", "2026-12-01", 200),
        (200, "2026-11-24", "2026-12-01", 46.67),
        (31, "2026-01-15", "2026-02-15", 32.5),
        (29, "2024-02-29", "2024-03-01", 1),
        (31, "2026-12-31", "2027-01-02", 2),
    ],
)
def test_accrual(amount: int, first: str, last: str, expected: float) -> None:
    """protects=weighted calendar fees / fails_when=30-day denominator / no_claim=invoices."""
    lines = fee_lines(
        plan(amount), [], {}, date.fromisoformat(first), date.fromisoformat(last)
    )
    assert summarize(lines).total == expected


def test_lifetime() -> None:
    """protects=inclusive cancellation / fails_when=charges after cancellation / no_claim=changes of plan."""
    sub = plan()
    start, end = date(2026, 11, 1), date(2026, 12, 1)
    sub.started_on = date(2026, 11, 16)
    assert summarize(fee_lines(sub, [], {}, start, end)).total == 100
    sub.ended_on = date(2026, 11, 18)
    assert summarize(fee_lines(sub, [], {}, start, end)).total == 20
    assert not fee_lines(sub, [], {}, date(2026, 11, 19), end)


@pytest.mark.parametrize("month", range(1, 13))
def test_annual(month: int) -> None:
    """protects=equal annual twelfths / fails_when=February cheaper / no_claim=tax."""
    sub = plan(240)
    sub.billing_period = "annual"
    first = date(2024, month, 1)
    end = (first + timedelta(days=32)).replace(day=1)
    assert summarize(fee_lines(sub, [], {}, first, end)).total == 20


@pytest.mark.parametrize("period", ["day", "week", "month"])
def test_periods(period: str) -> None:
    """protects=cent conservation / fails_when=rounding drift / no_claim=hourly allocation."""
    start, end = datetime(2026, 10, 16, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC)
    lines = fee_lines(plan(19), [], {}, start.date(), end.date())
    values = buckets(lines, start, end, period)
    assert sum(values.values()) == pytest.approx(summarize(lines).total)


def test_seats_and_currency() -> None:
    """protects=whole-seat attribution / fails_when=vacancies pooled or EUR added / no_claim=FX."""
    sub = plan(25)
    sub.price_basis = "per_seat"
    sub.seats_purchased = 2
    user = uuid4()
    seat = models.ProviderSubscriptionSeat(assigned_user_id=user)
    start, end = date(2026, 11, 1), date(2026, 12, 1)
    lines = fee_lines(sub, [seat], {user: "Jane Doe"}, start, end)
    other = plan(31)
    other.currency = "EUR"
    unknown = plan()
    unknown.price_source = "none"
    unknown.plan_label = "Unknown tier"
    result = summarize(
        lines
        + fee_lines(other, [], {}, start, end)
        + fee_lines(unknown, [], {}, start, end)
    )
    assert result.total == 50 and result.unassigned == 25
    assert result.by_user[0].user_id == user and result.by_user[0].amount == 25
    assert result.other_currencies[0].amount == 31
    assert result.unpriced[0].reason == "needs_price"
