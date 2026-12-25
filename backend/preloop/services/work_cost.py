"""Spend over time, grouped costs and their work, for the Spend page.

The page asks for the series, the groups, their count and the notices as
independent reads over the same window, so each can paint (and fail) on its
own. All of them resolve the window here, so they agree on its bounds.
"""

from __future__ import annotations

import calendar
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import quote, urlsplit
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import spend_groups as crud
from preloop.models.crud.api_usage import ModelSessionScope
from preloop.models.crud.budget import (
    crud_budget_spend,
    get_period_end,
    get_period_start,
)
from preloop.schemas.spend import (
    GroupState,
    SpendAttentionResponse,
    SpendBudgetNotice,
    SpendDimension,
    SpendGroup,
    SpendGroupCount,
    SpendGroupsResponse,
    SpendLimit,
    SpendPoint,
    SpendPriceGap,
    SpendRange,
    SpendSeriesResponse,
    SpendVolume,
    SpendWindow,
    SpendWorkResponse,
    SpendWorkUnit,
    TrafficCoverageResponse,
)
from preloop.services.work_item_cost import pull_request_key


def _pull_request(url: str | None) -> str | None:
    """Identify a linked review without exposing credentials or query values."""
    if not url or "\\" in url or any(char.isspace() for char in url):
        return None
    try:
        parts = urlsplit(url)
        if (
            parts.scheme not in {"https", "http"}
            or not parts.hostname
            or parts.username is not None
            or parts.query
            or parts.fragment
        ):
            return None
        return pull_request_key(url)
    except ValueError:
        return None


#: Budget periods a window can match, longest first.
_PERIOD_ORDER = ("monthly", "weekly", "yearly", "daily")
_RANGE_DAYS = {"24h": 1, "7d": 7, "30d": 30, "1y": 365}
_RANGE_LABELS = {
    "24h": "Last 24 hours",
    "7d": "Last 7 days",
    "30d": "Last 30 days",
    "1y": "Last year",
}
_UNASSIGNED = {
    "person": "No person",
    "agent": "No agent",
    "flow": "No flow",
    "model": "Unknown model",
}
_COUNT_WORDS = ("No", "One", "Two", "Three", "Four", "Five", "Six", "Seven")


def _utc(value: datetime) -> datetime:
    """Return ``value`` as aware UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _period_value(policy: models.BudgetPolicy) -> str:
    """Return the policy period as its plain string value."""
    period: Any = policy.period
    return str(getattr(period, "value", period))


def _budget_period(db: Session, account_id: str) -> Optional[models.BudgetPolicy]:
    """Return the account-wide limit whose period defines the budget period."""
    policies = [
        p
        for p in crud.account_limits(db, account_id=account_id)
        if _period_value(p) in _PERIOD_ORDER
        and (p.hard_limit_usd is not None or p.soft_limit_usd is not None)
    ]
    policies.sort(key=lambda p: (_PERIOD_ORDER.index(_period_value(p)), str(p.id)))
    return policies[0] if policies else None


def resolve_window(
    db: Session,
    *,
    account_id: str,
    range_: Optional[SpendRange],
    month: Optional[str] = None,
    dates: Optional[tuple[datetime, datetime]] = None,
    now: Optional[datetime] = None,
) -> SpendWindow:
    """Resolve the selected window and its equal prior window.

    The default is the current budget period when the account has an
    account-wide limit, otherwise the last 30 days.

    Args:
        db: Database session.
        account_id: Account whose budget period applies.
        range_: ``period``, ``24h``, ``7d``, ``30d`` or ``1y``; None picks the
            default.
        month: ``YYYY-MM`` for one calendar month, closed or current. Wins
            over ``range_``.
        dates: Exact start and exclusive end, already validated. Wins over
            ``month`` and ``range_``.
        now: Clock override for tests.

    Returns:
        The window.

    Raises:
        ValueError: If ``month`` is not ``YYYY-MM``.
    """
    now = _utc(now or datetime.now(timezone.utc))
    if dates:
        start, end = _utc(dates[0]), _utc(dates[1])
        # The end is exclusive, so a midnight end names the day before it.
        last = end - timedelta(microseconds=1)
        return SpendWindow(
            range="custom",
            start=start,
            end=end,
            prior_start=start - (end - start),
            label=_dates_label(start, last),
            closed=end <= now,
        )
    if month:
        try:
            year, number = (int(part) for part in month.split("-", 1))
            start = datetime(year, number, 1, tzinfo=timezone.utc)
        except (TypeError, ValueError) as exc:
            raise ValueError("month must be YYYY-MM") from exc
        days = calendar.monthrange(year, number)[1]
        end = start + timedelta(days=days)
        prior_start = (start - timedelta(days=1)).replace(day=1)
        label = start.strftime("%B")
        if year != now.year:
            label += f" {year}"
        return SpendWindow(
            range="period",
            start=start,
            end=end,
            prior_start=prior_start,
            label=label,
            closed=end <= now,
        )
    if range_ in (None, "period"):
        policy = _budget_period(db, account_id)
        if policy is not None:
            from preloop.models.models.budget import BudgetPeriod

            period = BudgetPeriod(_period_value(policy))
            start_naive = get_period_start(now.replace(tzinfo=None), period)
            end_naive = get_period_end(now.replace(tzinfo=None), period)
            if start_naive is not None and end_naive is not None:
                start = start_naive.replace(tzinfo=timezone.utc)
                end = end_naive.replace(tzinfo=timezone.utc)
                prior_naive = get_period_start(
                    start_naive - timedelta(seconds=1), period
                )
                assert prior_naive is not None
                label = (
                    start.strftime("%B")
                    if period == BudgetPeriod.monthly
                    else f"This {_period_noun(period.value)}"
                )
                return SpendWindow(
                    range="period",
                    start=start,
                    end=end,
                    prior_start=prior_naive.replace(tzinfo=timezone.utc),
                    label=label,
                    closed=False,
                )
        range_ = "30d"
    days = _RANGE_DAYS[range_]
    if range_ == "24h":
        end = now
    else:
        # Whole UTC days, so the daily series has no partial first bucket.
        end = (now + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
    start = end - timedelta(days=days)
    return SpendWindow(
        range=range_,
        start=start,
        end=end,
        prior_start=start - timedelta(days=days),
        label=_RANGE_LABELS[range_],
        closed=False,
    )


def _dates_label(start: datetime, last: datetime) -> str:
    """Name the first and last day, for example ``2 Mar 2026 to 8 Mar 2026``."""
    names = [f"{day.day} {day:%b %Y}" for day in (start, last)]
    return names[0] if names[0] == names[1] else " to ".join(names)


def _period_noun(period: str) -> str:
    """Return the noun of a budget period, for example ``week``."""
    return {"daily": "day", "weekly": "week", "monthly": "month"}.get(period, "year")


def _money(value: float) -> str:
    """Format USD with cents and thousands separators."""
    return f"${value:,.2f}"


def matching_limit(
    db: Session, *, account_id: str, window: SpendWindow
) -> Optional[models.BudgetPolicy]:
    """Return the account-wide limit whose period equals the window exactly.

    Unlike limits are never added: a monthly limit does not match a 30-day
    window, and two policies over the same period are not summed.
    """
    from preloop.models.models.budget import BudgetPeriod

    start = window.start.replace(tzinfo=None)
    end = window.end.replace(tzinfo=None)
    candidates = []
    for policy in crud.account_limits(db, account_id=account_id):
        value = _period_value(policy)
        if value not in _PERIOD_ORDER or policy.hard_limit_usd is None:
            continue
        period = BudgetPeriod(value)
        if (
            get_period_start(start, period) == start
            and get_period_end(start, period) == end
        ):
            candidates.append(policy)
    candidates.sort(key=lambda p: (float(p.hard_limit_usd or 0), str(p.id)))
    return candidates[0] if candidates else None


def _counted_spend(
    db: Session,
    account_id: str,
    starts: dict[models.BudgetPeriod, Optional[datetime]],
) -> dict[models.BudgetPeriod, float]:
    """Read what the gateway counted against account-wide limits.

    Budgets and the gateway read the same counter. A period without one has
    counted nothing, exactly as the gateway treats it.

    Args:
        db: Database session.
        account_id: Account whose counters are read.
        starts: Start of each period to read.

    Returns:
        US dollars by period.
    """
    buckets = {
        period: ("account", None, None, period, start)
        for period, start in starts.items()
    }
    amounts = crud_budget_spend.get_spend_multi(
        db, account_id=UUID(str(account_id)), buckets=list(buckets.values())
    )
    return {period: amounts.get(key, 0.0) for period, key in buckets.items()}


def build_series(
    db: Session,
    *,
    account_id: str,
    window: SpendWindow,
    now: Optional[datetime] = None,
) -> SpendSeriesResponse:
    """Build the cumulative daily series and its matching limit.

    Args:
        db: Database session.
        account_id: Account whose usage is read.
        window: Resolved window.
        now: Clock override for tests.

    Returns:
        The series. Days after ``now`` have no value, so the line stops at
        the last observation instead of running flat into the future.
    """
    now = _utc(now or datetime.now(timezone.utc))
    days = crud.daily_spend(
        db, account_id=account_id, start=window.start, end=window.end
    )
    points: list[SpendPoint] = []
    running = 0.0
    unpriced = 0
    last_observed: Optional[str] = None
    day = window.start.replace(hour=0, minute=0, second=0, microsecond=0)
    while day < window.end:
        key = day.date().isoformat()
        row = days.get(key)
        if day > now:
            points.append(SpendPoint(date=key))
        else:
            amount = row["amount"] if row else 0.0
            running += amount
            unpriced += row["unpriced"] if row else 0
            points.append(
                SpendPoint(
                    date=key,
                    amount=round(amount, 6),
                    cumulative=round(running, 6),
                    requests=row["requests"] if row else 0,
                    unpriced=row["unpriced"] if row else 0,
                )
            )
            last_observed = key
        day += timedelta(days=1)
    policy = matching_limit(db, account_id=account_id, window=window)
    limit: Optional[SpendLimit] = None
    remaining: Optional[float] = None
    note: Optional[str] = None
    if policy is not None:
        noun = _period_noun(_period_value(policy))
        limit = SpendLimit(
            policy_id=str(policy.id),
            period=_period_value(policy),
            limit_usd=float(policy.hard_limit_usd or 0),
            threshold_usd=(
                float(policy.soft_limit_usd)
                if policy.soft_limit_usd is not None
                else None
            ),
            label=f"{noun.capitalize()}ly limit" if noun != "day" else "Daily limit",
        )
        # What is left is what the gateway would still allow, so it comes from
        # the counter that enforces the limit, not from the estimates above.
        period = models.BudgetPeriod(_period_value(policy))
        counted = _counted_spend(db, account_id, {period: window.start})[period]
        remaining = round(limit.limit_usd - counted, 6)
        if abs(counted - running) >= 0.01:
            note = (
                f"The limit has counted {_money(counted)}: it uses the price "
                "known when each request ran."
            )
    else:
        note = "No account limit covers this period."
    return SpendSeriesResponse(
        window=window,
        points=points,
        total=round(running, 6),
        unpriced_requests=unpriced,
        volume=SpendVolume(
            **{
                name: sum(row[name] for row in days.values())
                for name in SpendVolume.model_fields
            }
        ),
        last_observed=last_observed,
        limit=limit,
        remaining_usd=remaining,
        limit_note=note,
    )


def _state(row: dict[str, Any]) -> GroupState:
    """Return the state chip of a group from its rate coverage."""
    requests = row["requests"]
    if row["unpriced"] and row["unpriced"] >= requests:
        return "Unpriced"
    if row["unpriced"]:
        return "Partial"
    if not row["amount"] and row["covered"] >= requests:
        return "Covered"
    if row["amount"] == 0 and row["free"]:
        return "Free"
    if row["actual"] and row["actual"] >= requests:
        return "Actual"
    return "Estimated"


def _groups(
    db: Session,
    *,
    account_id: str,
    dimension: SpendDimension,
    session_scope: ModelSessionScope | None = None,
    window: SpendWindow,
    search: Optional[str],
) -> tuple[list[SpendGroup], float, int]:
    """Return every matching group in page order, the known total and gaps."""
    rows = crud.spend_groups(
        db,
        account_id=account_id,
        dimension=dimension,
        session_scope=session_scope,
        start=window.start,
        end=window.end,
        prior_start=window.prior_start,
    )
    known_total = sum(r["amount"] or 0.0 for r in rows)
    unpriced_total = sum(r["unpriced"] for r in rows)
    groups: list[SpendGroup] = []
    for row in rows:
        label = row["label"] or (
            _UNASSIGNED[dimension] if row["key"] is None else str(row["key"])
        )
        amount = row["amount"]
        state = _state(row)
        ranked = amount is not None
        share = amount / known_total if ranked and known_total > 0 and amount else None
        if ranked and known_total > 0 and amount == 0:
            share = 0.0
        prior = row["prior_amount"]
        trend: Optional[float] = None
        trend_note: Optional[str] = None
        if not row["prior_requests"]:
            trend_note = "No usage in the prior period."
        elif not prior:
            trend_note = "No priced usage in the prior period."
        elif amount is None:
            trend_note = "No rate in this period."
        else:
            trend = (amount - prior) / prior
        note: Optional[str] = None
        if row["key"] is None:
            note = "Usage with no owner in this grouping. It stays in the total."
        elif dimension == "agent" and row["key"] == crud.FLOW_RUNS_KEY:
            note = "Runs of your flows, not an agent. They stay in the total."
        if state == "Unpriced":
            note = "No rate for these requests, so they are not ranked."
        elif state == "Partial":
            note = f"{row['unpriced']:,} of {row['requests']:,} requests had no price."
        elif state == "Covered":
            note = "A subscription covers this use, so nothing is billed per request."
        elif row["covered"]:
            note = (
                f"A subscription covers {row['covered']:,} of "
                f"{row['requests']:,} requests."
            )
        groups.append(
            SpendGroup(
                key=row["key"],
                label=label,
                amount=round(amount, 6) if amount is not None else None,
                share=share,
                trend=trend,
                trend_note=trend_note,
                state=state,
                requests=row["requests"],
                unpriced=row["unpriced"],
                free=row["free"],
                covered=row["covered"],
                ranked=ranked,
                note=note,
            )
        )
    if search:
        needle = search.casefold()
        groups = [
            g
            for g in groups
            if needle in g.label.casefold() or needle in (g.key or "").casefold()
        ]
    groups.sort(
        key=lambda g: (
            not g.ranked,
            -(g.amount or 0.0),
            g.key is None,
            g.key or "",
        )
    )
    return groups, known_total, unpriced_total


def list_groups(
    db: Session,
    *,
    account_id: str,
    dimension: SpendDimension,
    session_scope: ModelSessionScope | None = None,
    window: SpendWindow,
    search: Optional[str],
    sort: str,
    limit: int,
    offset: int,
) -> SpendGroupsResponse:
    """Return one page of groups.

    Args:
        db: Database session.
        account_id: Account whose usage is read.
        dimension: Grouping.
        session_scope: Current access to legacy run identities.
        window: Resolved window.
        search: Case-insensitive match on the group name or id.
        sort: ``amount`` (largest first) or ``name``. Unknown amounts stay
            last under ``amount``; ties break on the group id.
        limit: Page size.
        offset: Groups skipped.

    Returns:
        The page.
    """
    groups, known_total, unpriced_total = _groups(
        db,
        account_id=account_id,
        dimension=dimension,
        window=window,
        search=search,
        session_scope=session_scope,
    )
    if sort == "name":
        groups.sort(key=lambda g: (g.label.casefold(), g.key or ""))
    page = groups[offset : offset + limit]
    return SpendGroupsResponse(
        window=window,
        dimension=dimension,
        total_usd=round(known_total, 6),
        unpriced_requests=unpriced_total,
        groups=page,
        offset=offset,
        limit=limit,
        has_more=offset + len(page) < len(groups),
    )


def count_groups(
    db: Session,
    *,
    account_id: str,
    dimension: SpendDimension,
    session_scope: ModelSessionScope | None = None,
    window: SpendWindow,
    search: Optional[str],
) -> SpendGroupCount:
    """Count the groups of the same selection, as its own read."""
    labels = crud.group_labels(
        db,
        account_id=account_id,
        dimension=dimension,
        start=window.start,
        prior_start=window.prior_start if dimension == "agent" and search else None,
        end=window.end,
        session_scope=session_scope,
    )
    needle = (search or "").casefold()
    found = [
        key
        for key, label in labels
        if needle
        in (label or (_UNASSIGNED[dimension] if key is None else str(key))).casefold()
        or needle in (key or "").casefold()
    ]
    others = (None, crud.FLOW_RUNS_KEY) if dimension == "agent" else (None,)
    return SpendGroupCount(
        dimension=dimension,
        count=len(found),
        named=sum(key not in others for key in found),
    )


def list_work(
    db: Session,
    *,
    account_id: str,
    dimension: SpendDimension,
    key: Optional[str],
    window: SpendWindow,
    limit: int,
    offset: int,
    session_scope: ModelSessionScope | None = None,
) -> SpendWorkResponse:
    """Return the runs, sessions and lone requests behind one group."""
    rows, total = crud.group_work(
        db,
        session_scope=session_scope,
        account_id=account_id,
        dimension=dimension,
        key=key,
        start=window.start,
        end=window.end,
        limit=limit,
        offset=offset,
    )
    units: list[SpendWorkUnit] = []
    for row in rows:
        kind, _, ident = str(row["unit"]).partition(":")
        if kind == "run":
            label = row["flow_name"] or "Run"
            href = f"/console/runs/{ident}"
            cost_href: Optional[str] = f"/console/runs/{ident}#cost"
        elif kind == "session":
            label = "Session"
            href = f"/console/sessions/{ident}"
            cost_href = f"/console/sessions/{ident}#cost"
        else:
            label = "Request"
            href = None
            cost_href = None
        review = _pull_request(row.get("pr_url")) if kind == "run" else None
        units.append(
            SpendWorkUnit(
                pull_request=review,
                pull_request_url=row["pr_url"] if review else None,
                kind=kind,  # type: ignore[arg-type]
                id=ident,
                label=label,
                href=href,
                cost_href=cost_href,
                flow_id=row["flow_id"],
                flow_name=row["flow_name"],
                amount=row["amount"],
                requests=row["requests"],
                unpriced=row["unpriced"],
                retries=row["retries"],
                last_at=row["last_at"],
            )
        )
    return SpendWorkResponse(
        dimension=dimension,
        key=key if total else None,
        units=units,
        total=total,
        offset=offset,
        limit=limit,
    )


def price_gaps(
    db: Session, *, account_id: str, start: datetime, end: datetime
) -> list[SpendPriceGap]:
    """Return models with unpriced usage in a window and where to fix them."""
    gaps = []
    for row in crud.unpriced_models(db, account_id=account_id, start=start, end=end):
        if row["ai_model_id"]:
            fix = f"/console/models/{row['ai_model_id']}?pricing=edit"
        else:
            fix = "/console/models?search=" + quote(row["model_alias"])
        gaps.append(SpendPriceGap(fix_href=fix, **row))
    return gaps


def _count_phrase(count: int, singular: str, plural: str) -> str:
    """Return ``One model needs`` style phrasing."""
    word = _COUNT_WORDS[count] if count < len(_COUNT_WORDS) else f"{count:,}"
    return f"{word} {singular if count == 1 else plural}"


def build_attention(
    db: Session, *, account_id: str, window: SpendWindow
) -> SpendAttentionResponse:
    """Combine crossed budget thresholds and price gaps into one notice.

    Args:
        db: Database session.
        account_id: Account whose usage is read.
        window: Resolved window; price gaps are read over it.

    Returns:
        The notice; ``message`` is None when nothing needs attention.
    """
    now = datetime.now(timezone.utc)
    budgets: list[SpendBudgetNotice] = []
    policies = crud.account_limits(db, account_id=account_id)
    amounts = (
        _counted_spend(
            db,
            account_id,
            {p: get_period_start(now, p) for p in models.BudgetPeriod},
        )
        if policies
        else {}
    )
    for policy in policies:
        value = _period_value(policy)
        spent = amounts[models.BudgetPeriod(value)]
        hard = policy.hard_limit_usd
        soft = policy.soft_limit_usd
        level: Optional[str] = None
        if hard is not None and spent >= hard:
            level = "limit"
        elif soft is not None and spent >= soft:
            level = "warning"
        if level is None:
            continue
        budgets.append(
            SpendBudgetNotice(
                policy_id=str(policy.id),
                label="Account, " + value.replace("_", " "),
                spent_usd=round(spent, 6),
                threshold_usd=float(soft) if soft is not None else None,
                limit_usd=float(hard) if hard is not None else None,
                level=level,  # type: ignore[arg-type]
                href=f"/console/spend/budgets?policy={policy.id}",
            )
        )
    gaps = price_gaps(db, account_id=account_id, start=window.start, end=window.end)
    parts: list[str] = []
    if budgets:
        first = budgets[0]
        if first.level == "limit" and first.limit_usd is not None:
            parts.append(f"Budget limit reached at {_money(first.limit_usd)}.")
        elif first.threshold_usd is not None:
            parts.append(f"Budget warning at {_money(first.threshold_usd)}.")
        if len(budgets) > 1:
            parts.append(
                f"{_count_phrase(len(budgets) - 1, 'more budget', 'more budgets')}"
                " crossed."
            )
    if gaps:
        verb = "needs a price" if len(gaps) == 1 else "need prices"
        parts.append(f"{_count_phrase(len(gaps), 'model', 'models')} {verb}.")
    return SpendAttentionResponse(
        message=" ".join(parts) if parts else None,
        budgets=budgets,
        price_gaps=gaps,
    )


def traffic_coverage(
    db: Session, *, account_id: str, start: datetime, end: datetime
) -> TrafficCoverageResponse:
    """Return request, failure, rate-limit and price coverage for a window."""
    counts = crud.traffic_coverage(db, account_id=account_id, start=start, end=end)
    gaps = (
        price_gaps(db, account_id=account_id, start=start, end=end)
        if counts["unpriced"]
        else []
    )
    if counts["unpriced_models"]:
        noun = _count_phrase(counts["unpriced_models"], "model", "models").lower()
        headline = f"Traffic includes {noun} with no price."
    elif counts["requests"]:
        headline = "Every request in this range has a price."
    else:
        headline = "No model requests in this range."
    return TrafficCoverageResponse(
        period_start=start,
        period_end=end,
        price_gaps=gaps,
        headline=headline,
        **counts,
    )


def reprice_preview_token(
    db: Session,
    *,
    account_id: str,
    start: datetime,
    end: datetime,
    only_unpriced: bool,
) -> str:
    """Bind a reprice preview to the rates, the cost revision and the dates.

    A preview's totals hold only while nothing it read has changed. Applying
    with a token that no longer matches means the person must review again.

    Args:
        db: Database session.
        account_id: Account being repriced.
        start: Window start.
        end: Window end.
        only_unpriced: Whether only unpriced rows are repriced.

    Returns:
        A short opaque token.
    """
    import hashlib
    import json

    payload = json.dumps(
        [
            account_id,
            _utc(start).isoformat(),
            _utc(end).isoformat(),
            only_unpriced,
            list(crud.price_revision(db, account_id=account_id)),
        ],
        default=str,
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:32]
