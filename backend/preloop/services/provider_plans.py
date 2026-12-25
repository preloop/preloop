"""One dated USD catalog and the pricing rules shared by Settings and Cost."""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from preloop.models import models

Period = Literal["monthly", "annual"]
Basis = Literal["flat", "per_seat"]
Provider = Literal["anthropic", "openai", "github_copilot", "cursor", "other"]
Amount = Annotated[Decimal, Field(ge=0, decimal_places=2, max_digits=12)]
Seat = models.ProviderSubscriptionSeat
Subscription = models.ProviderSubscription


class Allowance(BaseModel):
    """Monthly units included with a personal subscription."""

    monthly: int = Field(gt=0)
    unit: Literal["ai_credits", "premium_requests"]
    resets: Literal["calendar_month_utc"]


class Plan(BaseModel):
    """Public list prices and explicit aliases for one provider plan."""

    model_config = ConfigDict(extra="forbid")
    key: str
    provider: Provider
    label: str
    source: str = Field(pattern=r"^https://")
    price_basis: Basis
    device_labels: list[str] = Field(default_factory=list)
    prices: dict[Period, Amount] = Field(default_factory=dict)
    price_options: dict[Period, list[Amount]] = Field(default_factory=dict)
    tiers: dict[str, dict[Period, Amount]] = Field(default_factory=dict)
    allowance: Allowance | None = None


class Catalog(BaseModel):
    """Versioned list of supported plan choices."""

    as_of: date
    plans: list[Plan]


def load_catalog(path: Path) -> Catalog:
    """Load a trusted YAML catalog, rejecting ambiguous identifiers and prices."""
    catalog = Catalog.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    keys: set[str] = set()
    aliases: set[tuple[str, str]] = set()
    for plan in catalog.plans:
        labels = {(plan.provider, name.casefold()) for name in plan.device_labels}
        if plan.key in keys or aliases & labels:
            raise ValueError(f"Duplicate key or label for {plan.key}")
        keys.add(plan.key)
        aliases.update(labels)
        if plan.prices.keys() & plan.price_options.keys() or (
            plan.tiers
            and (plan.prices or plan.price_options or plan.price_basis != "per_seat")
        ):
            raise ValueError(f"Prices overlap for {plan.key}")
    return catalog


CATALOG = load_catalog(Path(__file__).parents[1] / "catalog/provider_plans.yaml")
PLANS = {plan.key: plan for plan in CATALOG.plans}
_LABELS = {
    (plan.provider, name.casefold()): plan.key
    for plan in CATALOG.plans
    for name in plan.device_labels
}


def match_label(provider: str, label: str) -> str | None:
    """Return a key only for a documented provider-specific alias."""
    return _LABELS.get((provider, label.strip().casefold()))


class Price(BaseModel):
    """Amount per billing period, with evidence or a reason for its absence."""

    amount: Amount | None
    basis: Basis
    source: Literal["manual", "list", "none"]
    currency: str
    billing_period: Period
    reason: Literal["needs_price", "needs_plan"] | None = None


def resolve_price(subscription: Subscription, seat: Seat | None = None) -> Price:
    """Prefer entered prices. Never guess a tier, convert money or infer from usage."""
    sub = subscription
    plan = PLANS.get(sub.plan_key or "")
    price = Price(
        amount=None,
        basis=sub.price_basis,
        currency=sub.currency,
        billing_period=sub.billing_period,
        source="none",
    )
    if seat and sub.price_basis == "per_seat" and seat.price_amount is not None:
        price.amount, price.source = seat.price_amount, "manual"
    elif sub.price_source == "manual" and sub.price_amount is not None:
        price.amount, price.source = sub.price_amount, "manual"
    elif not plan:
        price.reason = "needs_plan" if not sub.plan_label else "needs_price"
    elif (
        sub.currency == "USD"
        and plan.provider == sub.provider
        and plan.price_basis == sub.price_basis
    ):
        prices = (
            plan.tiers.get(seat.seat_tier or "", {})
            if plan.tiers and seat
            else plan.prices
        )
        options = plan.price_options.get(price.billing_period, [])
        price.amount = prices.get(
            price.billing_period, options[0] if len(options) == 1 else None
        )
        if price.amount is not None:
            price.source = "list"
    if price.amount is None and not price.reason:
        price.reason = "needs_price"
    return price


def billed_prices(
    sub: Subscription, seats: Sequence[Seat]
) -> list[tuple[Seat | None, Price, int]]:
    """Return the charged rows, grouping unseen purchases to bound memory use."""
    return _billed_groups(sub, [(seat, 1) for seat in seats])


def _billed_groups(
    sub: Subscription, groups: Sequence[tuple[Seat, int]]
) -> list[tuple[Seat | None, Price, int]]:
    """Apply identical vacancy, tier and flat-plan rules to counted seats."""
    default = resolve_price(sub)
    seen = sum(count for _, count in groups)
    if sub.price_basis == "flat":
        return [(groups[0][0] if seen == 1 else None, default, 1)]
    rows: list[tuple[Seat | None, Price, int]] = [
        (seat, resolve_price(sub, seat), count) for seat, count in groups
    ]
    missing = (sub.seats_purchased or seen) - seen
    if missing > 0:
        # A standard seat fills a vacant tiered purchase, never an unknown real seat.
        if default.amount is None and any(s.seat_tier == "standard" for s, _ in groups):
            default = resolve_price(sub, Seat(seat_tier="standard"))
        rows.append((None, default, missing))
    if not rows:
        # Without a quantity even a known unit price cannot give a total.
        # Keep one unresolved line for Cost without inventing a billed seat.
        default.amount = None
        default.source = "none"
        default.reason = default.reason or "needs_price"
        rows.append((None, default, 0))
    return rows


def monthly_cost(sub: Subscription, seats: Sequence[Seat]) -> Decimal | None:
    """Monthly equivalent, leaving partial estimates out of the Settings total."""
    return grouped_monthly_cost(sub, [(seat, 1) for seat in seats])


def grouped_monthly_cost(
    sub: Subscription, groups: Sequence[tuple[Seat, int]]
) -> Decimal | None:
    """Price a directory row without expanding a group into individual seats."""
    total = Decimal(0)
    for _, price, count in _billed_groups(sub, groups):
        if price.amount is None:
            return None
        total += price.amount * count
    return total / (12 if sub.billing_period == "annual" else 1)
