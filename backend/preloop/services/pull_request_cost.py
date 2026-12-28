"""A single accounting rule for runs, confirmed reviews and delivered work."""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from statistics import mean, median
from typing import Any, Callable
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models.crud import pull_request_cost as crud
from preloop.schemas.pull_request_cost import Window
from preloop.services import work_item_cost
from preloop.services.review_publication import (
    REASON_LOOKUP_FAILED,
    STATUS_PUBLISHED,
    STATUS_UNVERIFIED,
)

logger = logging.getLogger(__name__)


@dataclass
class Part:
    """Known USD and the evidence needed to distinguish zero from missing."""

    amount: float | None = None
    count: int = 0
    requests: int = 0
    missing: int = 0
    subscriptions: int = 0
    equivalent: float = 0
    incomplete: bool = False
    unmetered: bool = False

    def add(self, other: Part) -> None:
        """Accumulate a contributor without inventing a zero price."""
        if other.amount is not None:
            self.amount = (self.amount or 0) + other.amount
        self.count += other.count
        self.requests += other.requests
        self.missing += other.missing
        self.subscriptions += other.subscriptions
        self.equivalent += other.equivalent
        self.incomplete |= other.incomplete or other.amount is None
        self.unmetered |= other.unmetered

    @property
    def status(self) -> str:
        """Classify the unit before it enters any denominator."""
        if self.amount is None:
            return "Unpriced"
        if self.incomplete or self.missing or self.unmetered:
            return "Partial"
        if self.requests and self.subscriptions == self.requests:
            return "Covered by subscription"
        return "Estimated" if self.amount else "Free"

    def data(self) -> dict[str, Any]:
        """Render a breakdown with explicit empty counts."""
        return dict(count=self.count, amount=self.amount, status=self.status)


def average(parts: list[Part]) -> dict[str, Any]:
    """Summarize complete units with coverage and the known subtotal of all work."""
    omitted: Counter[str] = Counter()
    prices = []
    for part in parts:
        if part.status == "Covered by subscription":
            omitted["subscription_only"] += 1
        elif part.unmetered:
            omitted["unmetered"] += 1
        elif part.amount is None:
            omitted["unpriced"] += 1
        elif part.status == "Partial":
            omitted["partial"] += 1
        else:
            prices.append(part.amount)
    prices.sort()
    n, total = len(prices), len(parts)
    reason = (
        "none"
        if not total
        else "too_few"
        if n < 5
        else "low_coverage"
        if n * 5 < total * 4
        else None
    )
    known = [p.amount for p in parts if p.amount is not None]
    return dict(
        shown=not reason,
        reason=reason,
        counted=n,
        of=total,
        subtotal=sum(known) if known else None,
        left_out=dict(omitted),
        mean=mean(prices) if not reason else None,
        median=median(prices) if not reason else None,
        p90=prices[(9 * n - 1) // 10] if not reason else None,
    )


def attempt(row: Any) -> Part:
    """Read a stored attempt, treating an unfilled fact as partial."""
    return Part(
        float(row.estimated_cost) if row.estimated_cost is not None else None,
        getattr(row, "attempts", 1),
        row.request_count or 0,
        row.unpriced_requests or 0,
        row.subscription_requests or 0,
        float(row.api_equivalent_cost or 0),
        row.request_count is None
        or getattr(row, "pending", False)
        or getattr(row, "incomplete", False),
        row.request_count == 0 or bool(getattr(row, "unmetered", False)),
    )


@dataclass
class Unit:
    """One canonical pull request and its three disjoint parts."""

    key: str
    title: str | None = None
    state: str = "unknown"
    merged_at: datetime | None = None
    total: Part = field(default_factory=Part)
    parts: dict[str, Part] = field(
        default_factory=lambda: {k: Part() for k in ("review", "runs", "sessions")}
    )
    contributors: list[dict[str, Any]] = field(default_factory=list)
    first: datetime | None = None
    #: Subscription requests by session, which other units may name as well.
    shared: Counter[str] = field(default_factory=Counter)

    def add(self, kind: str, part: Part) -> None:
        """Include a contribution once."""
        self.parts[kind].add(part)
        self.total.add(part)

    @staticmethod
    def repository(key: str) -> str:
        """Strip the provider-specific suffix without dropping nested groups."""
        path = urlsplit(key).path.strip("/").split("/")
        return "/".join(path[:-2]).removesuffix("/-")

    def data(self) -> dict[str, Any]:
        """Return the public identity and priced coverage."""
        path = urlsplit(self.key).path.strip("/").split("/")
        return dict(
            key=self.key,
            url=self.key,
            repository=self.repository(self.key),
            number=path[-1],
            title=self.title,
            state=self.state,
            merged_at=self.merged_at,
            amount=self.total.amount,
            status=self.total.status,
            unpriced_requests=self.total.missing,
            covered=dict(
                requests=self.total.subscriptions, api_equivalent=self.total.equivalent
            ),
        )


def _wanted(
    db: Session,
    account_id: UUID,
    keys: list[str] | None,
    project_ids: list[UUID] | None,
) -> Callable[[str], bool] | None:
    """Test a session's pull request key against the requested keys and projects.

    Args:
        db: Request session.
        account_id: Authorized tenant.
        keys: Requested pull request keys, or None for every key.
        project_ids: Requested projects, or None for every project.

    Returns:
        None when every key is wanted, else a test of one key.
    """
    if keys is None and project_ids is None:
        return None
    named = set(keys) if keys is not None else None
    origins: set[tuple[str, str]] | None = None
    if project_ids is not None:
        from preloop.services.review_checks import repository_name

        origins = set()
        for project, url, kind in crud.project_repositories(
            db, account_id, project_ids
        ):
            host = urlsplit(url or "").netloc.lower()
            if host in ("", "api.github.com", "api.bitbucket.org"):
                host = {
                    "github": "github.com",
                    "gitlab": "gitlab.com",
                    "bitbucket": "bitbucket.org",
                }.get(getattr(kind, "value", kind), "")
            if host:
                origins.add((host, repository_name(project)))

    def wanted(key: str) -> bool:
        """Whether this pull request key is requested."""
        if named is not None and key not in named:
            return False
        return origins is None or (
            (urlsplit(key).netloc.lower(), Unit.repository(key)) in origins
        )

    return wanted


def _read(
    db: Session,
    account_id: UUID,
    window: Window,
    *,
    lifetime: bool = False,
    keys: list[str] | None = None,
    project_ids: list[UUID] | None = None,
    detail: bool = False,
) -> tuple[list[Unit], dict[str, Any], float]:
    rows = crud.facts(
        db,
        account_id,
        window.end,
        start=None if lifetime else window.start,
        keys=keys,
        aggregate=not detail,
        since=window.start,
        project_ids=project_ids,
    )
    units: dict[str, Unit] = {}
    unlinked = 0.0
    for r in rows:
        if not r.key:
            unlinked += float(r.estimated_cost or 0)
            continue
        unit = units.get(r.key)
        if unit is None:
            unit = units[r.key] = Unit(
                r.key,
                r.title,
                r.state or ("merged" if r.merged_at else "unknown"),
                r.merged_at,
            )
        unit.first = min(unit.first or r.start_time, r.start_time)
        part = attempt(r)
        unit.add("review" if r.review else "runs", part)
        if detail:
            unit.contributors.append(
                dict(
                    kind="run",
                    id=str(r.execution_id),
                    flow_id=str(r.flow_id),
                    flow=r.name,
                    status=r.status,
                    posted=r.posted,
                    at=r.start_time,
                    amount=part.amount,
                    href=f"/console/runs/{r.execution_id}",
                )
            )
    start = window.end - timedelta(days=90) if lifetime else window.start
    wanted = _wanted(db, account_id, keys, project_ids)
    try:
        with crud.optional_read(db):
            shares = work_item_cost.session_shares(
                db, account_id, start, window.end, wanted=wanted
            )
    except (SQLAlchemyError, ValueError, TimeoutError):
        logger.warning("Session shares unavailable")
        shares = None
    sessions = [s for s in shares or [] if wanted is None or wanted(s["key"])]
    missing = {s["key"] for s in sessions} - units.keys()
    for key, title, state, merged in crud.metadata(db, account_id, list(missing)):
        units[key] = Unit(
            key, title, state or ("merged" if merged else "unknown"), merged
        )
    for share in sessions:
        key = share["key"]
        unit = units.setdefault(key, Unit(key))
        part = Part(
            share["amount"],
            1,
            share["requests"],
            share["missing"],
            share["subscriptions"],
            share["equivalent"],
            share["partial"],
        )
        unit.add("sessions", part)
        unit.shared[share["id"]] += part.subscriptions
        if detail:
            unit.contributors.append(dict(kind="session", **share))
    pending = any(getattr(r, "pending", r.request_count is None) for r in rows)
    since = (
        min(
            (
                getattr(r, "filled", r.start_time)
                for r in rows
                if r.request_count is not None
            ),
            default=None,
        )
        if pending
        else None
    )
    return (
        list(units.values()),
        dict(
            sessions="counted" if shares is not None else "left_out",
            counted_since=since,
            backfilling=pending,
            per_review=reviews(
                [r for r in rows if r.review and getattr(r, "current", False)], window
            ),
        ),
        unlinked,
    )


def _covered(units: list[Unit]) -> int:
    """Count subscription requests once, however many units a session names."""
    sessions: dict[str, int] = {}
    own = 0
    for unit in units:
        own += unit.total.subscriptions - sum(unit.shared.values())
        sessions.update(unit.shared)
    return own + sum(sessions.values())


def _summary(units: list[Unit]) -> dict[str, Any]:
    totals = {k: Part() for k in ("review", "runs", "sessions")}
    for unit in units:
        for name, part in unit.parts.items():
            if part.count:
                totals[name].add(part)
    return dict(
        per_pull_request=average([u.total for u in units]),
        parts={k: v.amount for k, v in totals.items()},
        covered=dict(
            requests=_covered(units),
            api_equivalent=sum(u.total.equivalent for u in units),
        ),
    )


def reviews(
    rows: list[Any], window: Window, verified: set[UUID] | None = None
) -> dict[str, Any]:
    """Count every attempt on reviewed targets and separate the rest.

    An attempt whose own record shows no delivery posted no review. One that
    reported a delivery this count could not match may have posted: it goes to
    ``unknown``, never to ``no_review``.
    """
    posted = {
        r.key
        for r in rows
        if (r.posted if verified is None else r.execution_id in verified)
        and r.posted_at
        and r.key
        and window.start <= r.posted_at.replace(tzinfo=UTC) < window.end
    }
    groups: dict[str, Part] = defaultdict(Part)
    other, unknown, all_runs = Part(), Part(), Part()
    for r in rows:
        part = attempt(r)
        all_runs.add(part)
        if r.key in posted:
            groups[r.key].add(part)
        elif _may_have_posted(r):
            unknown.add(part)
        else:
            other.add(part)
    return dict(
        **average(list(groups.values())),
        attempts=all_runs.count,
        attempts_amount=all_runs.amount,
        no_review=dict(attempts=other.count, amount=other.amount),
        unknown=dict(attempts=unknown.count, amount=unknown.amount),
    )


def _may_have_posted(row: Any) -> bool:
    """Whether a missing match proves nothing about the attempt's review."""
    if getattr(row, "receipted", False) or getattr(row, "posted", False):
        return True
    outcome = getattr(row, "outcome", None)
    if outcome is None:
        # Runs from before the gate, or without it, record no outcome.
        return str(getattr(row, "status", None) or "").upper() in {
            "SUCCEEDED",
            "COMPLETED",
        }
    return (
        outcome in {STATUS_PUBLISHED, STATUS_UNVERIFIED}
        or getattr(row, "outcome_reason", None) == REASON_LOOKUP_FAILED
    )


def summary(
    db: Session,
    account_id: UUID,
    window: Window,
    *,
    basis: str = "merged",
    flow_id: UUID | None = None,
    project_ids: list[UUID] | None = None,
) -> dict[str, Any]:
    """Aggregate one period independently of the visible page."""
    if flow_id:
        rows = crud.facts(
            db,
            account_id,
            window.end,
            start=window.start,
            flow_id=flow_id,
            project_ids=project_ids,
        )
        return dict(
            window=window,
            per_review=reviews(rows, window),
            per_run=average([attempt(r) for r in rows]),
        )
    units, meta, _ = _read(
        db, account_id, window, lifetime=basis == "merged", project_ids=project_ids
    )
    selected = (
        units
        if basis == "spend"
        else [
            u
            for u in units
            if u.state == "merged"
            and u.merged_at
            and window.start <= u.merged_at < window.end
        ]
    )
    result = dict(window=window, **meta, **_summary(selected))
    for state in ("open", "closed"):
        items = [u.total for u in units if u.state == state]
        result[state] = dict(count=len(items), amount=average(items)["subtotal"])
    return result


def snapshot(
    db: Session, account_id: UUID, keys: list[str], end: datetime
) -> dict[str, Any]:
    """Freeze each shipped change once at the report boundary."""
    units, meta, _ = _read(
        db, account_id, Window(end - timedelta(days=90), end), lifetime=True, keys=keys
    )
    return dict(
        **meta,
        **_summary(units),
        rows=[
            dict(**u.data(), parts={k: p.data() for k, p in u.parts.items()})
            for u in units
        ],
    )


def one(
    db: Session,
    account_id: UUID,
    *,
    key: str | None = None,
    run_id: UUID | None = None,
    as_of: datetime | None = None,
    window: Window | None = None,
) -> dict[str, Any] | None:
    """Resolve the same total by run or opaque key without changing the case."""
    end = as_of or datetime.now(UTC)
    review = False
    if run_id:
        matches = crud.facts(db, account_id, end, run_id=run_id)
        if not matches:
            return None
        key, review = matches[0].key, matches[0].review
    if not key:
        return None
    units, meta, _ = _read(
        db,
        account_id,
        Window(end - timedelta(days=90), end),
        lifetime=True,
        keys=[key],
        detail=True,
    )
    if not units:
        return None
    u = units[0]
    contributors = sorted(
        u.contributors,
        key=lambda c: c["amount"] if c["amount"] is not None else -1,
        reverse=True,
    )
    result = dict(
        **u.data(),
        **meta,
        is_review=review,
        parts={k: p.data() for k, p in u.parts.items()},
        contributors=contributors[:50],
        contributors_more=max(0, len(contributors) - 50),
        older_sessions=bool(u.first and u.first < end - timedelta(days=90)),
    )
    if window:
        period, _, _ = _read(db, account_id, window, keys=[key])
        result["amount_in_window"] = period[0].total.amount if period else None
    return result


def rows(
    db: Session,
    account_id: UUID,
    window: Window,
    *,
    period_total: float,
    state: str | None = None,
    search: str = "",
    sort: str = "amount",
    limit: int = 50,
    offset: int = 0,
    project_ids: list[UUID] | None = None,
) -> dict[str, Any]:
    """Page and filter after accounting for every named contribution."""
    units, meta, unlinked = _read(db, account_id, window, project_ids=project_ids)
    linked = sum(u.total.amount or 0 for u in units)
    if project_ids is not None:
        # Project scope comes from terminal facts and repository session
        # shares. Account-wide ledger spend would include unrelated work.
        residual = unlinked
        period_total = linked + residual
    else:
        residual = max(0, period_total - linked)

    def share(value: float | None) -> float | None:
        """Fraction of the whole period."""
        return value / period_total if value is not None and period_total else None

    filtered = [
        u
        for u in units
        if (not state or state == u.state)
        and search.casefold() in f"{u.key} {u.title or ''}".casefold()
    ]
    filtered.sort(
        key=lambda u: (
            -(u.merged_at.timestamp() if u.merged_at else 0)
            if sort == "merged_at"
            else -(u.total.amount if u.total.amount is not None else -1),
            u.key,
        )
    )
    return dict(
        window=window,
        **meta,
        total=len(filtered),
        offset=offset,
        limit=limit,
        period_total=period_total,
        no_pull_request=dict(amount=residual, share=share(residual)),
        rows=[
            dict(**u.data(), share=share(u.total.amount))
            for u in filtered[offset : offset + limit]
        ],
    )


def flow_summary(
    db: Session,
    account_id: UUID,
    flow_id: UUID,
    window: Window,
    *,
    verified: set[UUID],
    reviewer: bool,
    timezone: str | None,
) -> dict[str, Any]:
    """Summarize attempts with validated delivery receipts and local day buckets.

    Args:
        db: Request session.
        account_id: Authorized tenant.
        flow_id: Authorized flow.
        window: Rolling period.
        verified: Attempts with matching tracker confirmation.
        reviewer: Whether publication is required.
        timezone: Optional local zone for the chart.

    Returns:
        Run and review distributions plus the original coverage fields.
    """
    from zoneinfo import ZoneInfo

    rows = crud.facts(db, account_id, window.end, start=window.start, flow_id=flow_id)
    runs = [attempt(r) for r in rows]
    metrics = {"per_run": average(runs)}
    if reviewer:
        # Keep the existing provider, head and project proof requirements.
        metrics["per_review"] = reviews(rows, window, verified)
    review = metrics.get("per_review", {})
    gaps = sum(
        bool(p.missing or p.incomplete or (p.amount is None and not p.unmetered))
        for p in runs
    )
    unmetered = sum(p.unmetered for p in runs)
    result = dict(
        summary=metrics,
        attempts=len(rows),
        cost=metrics["per_run"]["subtotal"],
        posted=review.get("of", 0),
        per_review=review.get("mean"),
        complete=not (gaps or unmetered),
        priced_cases=len(rows) - gaps - unmetered,
        unpriced_cases=gaps,
        unmetered_cases=unmetered,
        unpriced_requests=sum(p.missing for p in runs),
        priced_requests=sum(p.requests - p.missing for p in runs),
        backfilling=any(r.request_count is None for r in rows),
    )
    if timezone:
        zone = ZoneInfo(timezone)
        days: dict[str, list[Part]] = defaultdict(list)
        for row, part in zip(rows, runs, strict=True):
            days[row.start_time.astimezone(zone).date().isoformat()].append(part)
        result["daily"] = [
            dict(
                day=day,
                attempts=len(parts),
                cost=average(parts)["subtotal"],
                unpriced_cases=sum(bool(p.missing or p.incomplete) for p in parts),
                unmetered_cases=sum(p.unmetered for p in parts),
            )
            for day, parts in sorted(days.items())
        ]
    return result
