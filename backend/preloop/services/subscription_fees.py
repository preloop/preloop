"""Calendar-based plan fees independent of traffic, estimates and budget counters."""

from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from preloop.models import models
from preloop.services.provider_plans import billed_prices

DAY = timedelta(days=1)
MICROSECOND = timedelta(microseconds=1)
DAY_MICROS = DAY // MICROSECOND
ZERO = Decimal(0)


def money(amount: Decimal) -> float:
    """Round once, at the response boundary."""
    return float(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _instant(value: date) -> datetime:
    """Treat dates and naive datetimes as UTC."""
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    return datetime.combine(value, time.min, UTC)


def dates(start: datetime, end: datetime) -> tuple[date, date]:
    """Outer date bounds for SQL filtering only. Fees use the actual instants."""
    first, last = _instant(start), _instant(end)
    return first.date(), last.date() + (DAY if last.time() != time.min else timedelta())


@dataclass(frozen=True)
class FeeLine:
    """One charge, or equally priced vacant seats with no assignee."""

    subscription_id: UUID
    provider: str
    plan_label: str | None
    currency: str
    source: str
    reason: str | None
    monthly: Decimal | None
    start: datetime
    end: datetime
    user_id: UUID | None
    name: str | None
    count: int

    def accrued(self, start: datetime, end: datetime) -> Decimal:
        """Charge exact UTC time in each month, including fractional boundary days."""
        if self.monthly is None:
            return ZERO
        current = max(self.start, start)
        stop = min(self.end, end)
        total = ZERO
        while current < stop:
            days = monthrange(current.year, current.month)[1]
            boundary = min(
                stop, _instant(current.date() + timedelta(days=days - current.day + 1))
            )
            micros = (boundary - current) // MICROSECOND
            total += self.monthly * micros / (days * DAY_MICROS)
            current = boundary
        return total

    @property
    def amount(self) -> Decimal | None:
        """Unrounded amount in the original currency."""
        return self.accrued(self.start, self.end) if self.monthly is not None else None


def fee_lines(
    sub: models.ProviderSubscription,
    seats: list[models.ProviderSubscriptionSeat],
    names: dict[UUID, str],
    start: date,
    end: date,
) -> list[FeeLine]:
    """Clip the billing relationship and apply the exact Settings price rules."""
    first, stop = _instant(start), _instant(end)
    if sub.started_on:
        first = max(first, _instant(sub.started_on))
    if sub.ended_on and sub.ended_on < stop.date():
        stop = _instant(sub.ended_on + DAY)
    if first >= stop:
        return []
    lines = []
    for seat, price, count in billed_prices(sub, seats):
        user = seat.assigned_user_id if seat else None
        monthly = (
            price.amount * count / (12 if price.billing_period == "annual" else 1)
            if price.amount is not None
            else None
        )
        lines.append(
            FeeLine(
                sub.id,
                sub.provider,
                sub.plan_label,
                sub.currency,
                price.source,
                price.reason,
                monthly,
                first,
                stop,
                user,
                names.get(user) if user else None,
                count,
            )
        )
    return lines


class PlanFee(BaseModel):
    """Subtotal for one priced subscription in its original currency."""

    subscription_id: UUID
    provider: str
    plan_label: str | None
    amount: float
    currency: str
    price_source: str
    seats: int


class MemberFee(BaseModel):
    """Fees assigned to an account member, even without gateway traffic."""

    user_id: UUID
    name: str | None
    amount: float


class Unpriced(BaseModel):
    """One affected subscription, irrespective of how many seats lack prices."""

    subscription_id: UUID
    reason: str


class CurrencyFee(BaseModel):
    """A subtotal kept outside the USD headline."""

    currency: str
    amount: float


class SubscriptionFees(BaseModel):
    """Daily plan fees. Imported charges and token estimates are excluded."""

    total: float
    currency: Literal["USD"] = "USD"
    basis: Literal["plan_price_accrued_daily"] = "plan_price_accrued_daily"
    other_currencies: list[CurrencyFee]
    by_subscription: list[PlanFee]
    by_user: list[MemberFee]
    unassigned: float
    unpriced: list[Unpriced]


def summarize(lines: list[FeeLine]) -> SubscriptionFees:
    """Group unrounded charges and surface missing prices separately."""
    amounts: dict[str, Decimal] = defaultdict(Decimal)
    users: dict[UUID, Decimal] = defaultdict(Decimal)
    names: dict[UUID, str | None] = {}
    plans: dict[UUID, list[FeeLine]] = defaultdict(list)
    unpriced: dict[UUID, str] = {}
    unassigned = ZERO
    for line in lines:
        amount = line.amount
        if amount is None:
            unpriced[line.subscription_id] = line.reason or "needs_price"
            continue
        plans[line.subscription_id].append(line)
        amounts[line.currency] += amount
        if line.currency != "USD":
            continue
        if line.user_id:
            users[line.user_id] += amount
            names[line.user_id] = line.name
        else:
            unassigned += amount
    by_subscription = []
    for key, group in plans.items():
        first = group[0]
        sources = {line.source for line in group}
        by_subscription.append(
            PlanFee(
                subscription_id=key,
                provider=first.provider,
                plan_label=first.plan_label,
                amount=money(sum((line.amount or ZERO for line in group), ZERO)),
                currency=first.currency,
                price_source=first.source if len(sources) == 1 else "mixed",
                seats=sum(line.count for line in group),
            )
        )
    return SubscriptionFees(
        total=money(amounts["USD"]),
        other_currencies=[
            CurrencyFee(currency=currency, amount=money(amount))
            for currency, amount in sorted(amounts.items())
            if currency != "USD"
        ],
        by_subscription=by_subscription,
        by_user=[
            MemberFee(user_id=user, name=names[user], amount=money(amount))
            for user, amount in users.items()
        ],
        unassigned=money(unassigned),
        unpriced=[
            Unpriced(subscription_id=key, reason=value)
            for key, value in unpriced.items()
        ],
    )


def buckets(
    lines: list[FeeLine], start: datetime, end: datetime, granularity: str
) -> dict[str, float]:
    """Difference rounded cumulative sums to reconcile even a 31-day daily series."""
    first, stop = _instant(start), _instant(end)
    amounts: dict[str, Decimal] = defaultdict(Decimal)
    for line in lines:
        if line.currency != "USD" or line.monthly is None:
            continue
        day = max(first, line.start)
        while day < min(stop, line.end):
            key = day.date()
            if granularity == "week":
                key -= timedelta(days=key.weekday())
            elif granularity == "month":
                key = key.replace(day=1)
            next_day = min(_instant(day.date() + DAY), stop)
            amounts[key.isoformat()] += line.accrued(day, next_day)
            day = next_day
    result = {}
    running = ZERO
    previous = ZERO
    for key, value in sorted(amounts.items()):
        running += value
        current = running.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        result[key] = float(current - previous)
        previous = current
    return result
