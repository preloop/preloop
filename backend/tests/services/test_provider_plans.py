"""Contracts for the dated catalog and shared price arithmetic."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from preloop.models import models
from preloop.services import provider_plans as plans


def subscription(key: str | None, **kwargs: object) -> models.ProviderSubscription:
    """Build a billing relationship without relying on database defaults."""
    plan = plans.PLANS.get(key or "")
    return models.ProviderSubscription(
        provider=plan.provider if plan else "other",
        plan_key=key,
        price_basis=plan.price_basis if plan else "flat",
        currency="USD",
        billing_period="monthly",
        **kwargs,
    )


@pytest.mark.parametrize("duplicate", [True, False])
def test_bad_catalog(tmp_path: Path, duplicate: bool) -> None:
    """protects=unique plans and prices / fails_when=ambiguous data loads / no_claim=vendor changes."""
    row = """  - key: a
    label: Plan
    provider: cursor
    price_basis: flat
    source: https://example.com
    prices: {monthly: 10}
"""
    extra = row if duplicate else "    price_options: {monthly: [10, 20]}\n"
    path = tmp_path / "catalog.yaml"
    path.write_text("as_of: 2026-12-08\nplans:\n" + row + extra)
    with pytest.raises(ValueError, match="Duplicate|overlap"):
        plans.load_catalog(path)


@pytest.mark.parametrize(
    ("key", "amount", "reason"),
    [
        ("claude_ultra", 200, None),
        ("chatgpt_pro", None, "needs_price"),
        ("claude_team", None, "needs_price"),
        (None, None, "needs_plan"),
        ("copilot_pro", 10, None),
        ("custom", None, "needs_price"),
    ],
)
def test_catalog(key: str | None, amount: int | None, reason: str | None) -> None:
    """protects=dated prefill / fails_when=ambiguous price guessed / no_claim=tax."""
    assert plans.CATALOG.as_of == date(2026, 12, 8)
    price = plans.resolve_price(subscription(key))
    assert (price.amount, price.reason) == (amount, reason)
    assert price.source == ("none" if amount is None else "list")


def test_seats() -> None:
    """protects=missing and mixed tiers / fails_when=seat override ignored / no_claim=utilization."""
    sub = subscription("claude_team", seats_purchased=2)
    seats = [models.ProviderSubscriptionSeat(seat_tier="standard")]
    assert plans.monthly_cost(sub, seats) == 50
    seats.append(models.ProviderSubscriptionSeat(seat_tier="premium"))
    assert plans.monthly_cost(sub, seats) == 150
    seats[1].price_amount = Decimal("54.32")
    assert plans.monthly_cost(sub, seats) == Decimal("79.32")
    seats[0].seat_tier = None
    assert plans.monthly_cost(sub, seats) is None


def test_manual() -> None:
    """protects=manual annual amount / fails_when=list replaces it / no_claim=exchange rates."""
    sub = subscription("claude_ultra", price_source="manual", price_amount=Decimal(240))
    sub.billing_period = "annual"
    assert plans.monthly_cost(sub, []) == 20
    sub.price_amount = None
    sub.price_source = "none"
    sub.billing_period = "monthly"
    sub.currency = "EUR"
    assert plans.resolve_price(sub).reason == "needs_price"


@pytest.mark.parametrize("manual", [False, True])
def test_unknown_seat_count(manual: bool) -> None:
    """protects=unknown quantity / fails_when=zero total shown / no_claim=usage."""
    sub = subscription("claude_team")
    if manual:
        sub.price_source = "manual"
        sub.price_amount = Decimal(19)
    assert plans.monthly_cost(sub, []) is None
    (line,) = plans.billed_prices(sub, [])
    seat, price, count = line
    assert seat is None and count == 0
    assert price.amount is None and price.reason == "needs_price"
    if manual:
        assert plans.resolve_price(sub).amount == 19
        sub.seats_purchased = 2
        assert plans.monthly_cost(sub, []) == 38
