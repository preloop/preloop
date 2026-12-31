"""Authorized model, tool and budget facts shared by Usage and Gateway."""

from datetime import datetime
from itertools import pairwise
from typing import Any

from sqlalchemy import (
    ColumnElement,
    DateTime,
    String,
    and_,
    case,
    column,
    func,
    literal_column,
    not_,
    or_,
    select,
    true,
    union_all,
    values,
)
from sqlalchemy.exc import SQLAlchemyError

from preloop.models.crud.model_alias import usage_alias
from preloop.models import models
from preloop.models.crud import budget
from preloop.models.crud import overview_pulse as pulse
from preloop.models.crud.api_usage import (
    crud_api_usage,
    exclude_customer_overhead_condition,
    failed_request_condition,
    gateway_action_condition,
)
from preloop.models.crud.console_briefing import Read, Result

USAGE = models.ApiUsage
AUDIT = models.AuditLog
ERRORS = (*pulse.ERROR_STATUSES, "failure", "error", "denied", "blocked")


def model_scope(read: Read, window: pulse.Window) -> ColumnElement[bool]:
    """Limit model traffic to the authorized account and reporting window."""
    return _model_range(read, window.since, window.until)


def _model_range(
    read: Read,
    since: datetime | ColumnElement[datetime],
    until: datetime | ColumnElement[datetime],
) -> ColumnElement[bool]:
    """Match the customer gateway's reporting scope, excluding internal usage."""
    return and_(
        USAGE.account_id == read.account,
        gateway_action_condition(),
        exclude_customer_overhead_condition(),
        USAGE.timestamp >= since,
        USAGE.timestamp < until,
    )


def priced() -> Any:
    """A measured zero is priced. Never mix currencies or stale estimates."""
    return and_(
        USAGE.estimated_cost.is_not(None),
        USAGE.cost_source.is_distinct_from("unpriced"),
        or_(USAGE.currency.is_(None), USAGE.currency == "USD"),
    )


def needs_price() -> Any:
    """No usable price, and entering one could change what Spend adds up.

    A request that failed before it used a token, or that a subscription
    covers, costs nothing whatever the model's price is.
    """
    return and_(
        not_(priced()),
        or_(
            USAGE.estimated_cost.is_not(None),
            and_(
                USAGE.cost_source.is_distinct_from("subscription"),
                or_(
                    func.coalesce(USAGE.status_code, 0) < 400,
                    func.coalesce(USAGE.total_tokens, 0) > 0,
                ),
            ),
        ),
    )


def tokens() -> Any:
    """Preserve unknown counts and the gateway's input plus output floor."""
    parts = case(
        (
            or_(USAGE.prompt_tokens.is_not(None), USAGE.completion_tokens.is_not(None)),
            func.coalesce(USAGE.prompt_tokens, 0)
            + func.coalesce(USAGE.completion_tokens, 0),
        )
    )
    return func.greatest(USAGE.total_tokens, parts)


def bucket_ranges(w: pulse.Window) -> Any:
    """List each bucket with its bounds, for one range count per bucket.

    Args:
        w: Reporting window.

    Returns:
        ``bucket``, ``lo`` and ``hi`` rows. The first bucket keeps its display
        label even when its lower bound is clipped, and the exclusive end of
        the last one is the exact request cutoff.
    """
    return values(
        column("bucket", DateTime()),
        column("lo", DateTime()),
        column("hi", DateTime()),
        name="buckets",
    ).data(
        [
            (start, max(start, w.since), stop)
            for start, stop in pairwise((*w.starts, w.until))
        ]
    )


def _models(read: Read, w: pulse.Window) -> dict[str, Any]:
    """Aggregate disjoint UTC ranges without sorting all receipts in the window."""
    buckets = bucket_ranges(w)
    totals = (
        select(
            func.count().label("requests"),
            func.sum(tokens()).label("tokens"),
            func.sum(USAGE.prompt_tokens).label("input"),
            func.sum(USAGE.completion_tokens).label("output"),
            func.sum(USAGE.cache_read_tokens).label("cache_read"),
            func.sum(USAGE.cache_creation_tokens).label("cache_creation"),
            func.sum(USAGE.reasoning_tokens).label("reasoning"),
            func.sum(USAGE.estimated_cost).filter(priced()).label("dollars"),
            func.count().filter(needs_price()).label("unpriced"),
            func.count().filter(tokens().is_(None)).label("missing_tokens"),
            func.count()
            .filter(priced() & (USAGE.estimated_cost == 0))
            .label("zero_priced"),
        )
        .where(_model_range(read, buckets.c.lo, buckets.c.hi))
        .correlate(buckets)
        .lateral()
    )
    # A scalar aggregate returns a row even for an empty range. Preserve gaps.
    rows = (
        read.db.execute(
            select(buckets.c.bucket, totals)
            .select_from(buckets.join(totals, true()))
            .where(totals.c.requests > 0)
        )
        .mappings()
        .all()
    )
    facts: dict[str, Any] = {}
    for key in (
        "requests",
        "unpriced",
        "zero_priced",
        "missing_tokens",
    ):
        facts[key] = sum(row[key] for row in rows)
    for key in (
        "input",
        "output",
        "cache_read",
        "cache_creation",
        "reasoning",
        "tokens",
        "dollars",
    ):
        known = [row[key] for row in rows if row[key] is not None]
        facts[key] = sum(known) if known else None
    # Apart, so the totals stay index-only: only the failed rows are read for
    # whose call it was.
    bucket = func.date_trunc(w.granularity, USAGE.timestamp)
    failures = read.db.execute(
        select(
            bucket.label("at"),
            func.count().label("failed"),
            func.count().filter(USAGE.status_code == 429).label("rate_limited"),
        )
        .where(model_scope(read, w), failed_request_condition())
        .group_by(bucket)
    ).all()
    failed = {row.at: row.failed for row in failures}
    facts["failed"] = sum(failed.values())
    facts["rate_limited"] = sum(row.rate_limited for row in failures)
    by_time = {row["bucket"]: row for row in rows}
    facts["failed_series"] = [
        failed.get(t, 0) if t in by_time else None for t in w.starts
    ]
    for key, gap in (
        ("requests", None),
        ("dollars", "unpriced"),
        ("tokens", "missing_tokens"),
    ):
        facts[key + "_series"] = [
            by_time[t][key]
            if t in by_time and (not gap or not by_time[t][gap])
            else None
            for t in w.starts
        ]
    # Match the known-price headline without presenting a mixed bucket as
    # a complete measurement. Empty and entirely unpriced buckets stay gaps.
    partial = {
        row["bucket"]: row["dollars"]
        for row in rows
        if row["unpriced"] and row["dollars"] is not None
    }
    if partial:
        facts["partial_dollars_series"] = [partial.get(t) for t in w.starts]
    return facts


def _held_outcomes(read: Read, window: pulse.Window) -> tuple[Any, Any]:
    """Resolve held calls in batches, preserving the latest timestamp/id tie-break.

    Join the three matching paths separately so a held call never needs
    to scan every later outcome and re-scan creation history per outcome.
    A creation link may predate the selected window.
    """
    within = (
        AUDIT.account_id == read.account,
        AUDIT.timestamp >= window.since,
        AUDIT.timestamp < window.until,
    )
    keys = (
        func.nullif(AUDIT.details["correlation_id"].astext, "").label("cid"),
        func.nullif(AUDIT.details["approval_id"].astext, "").label("aid"),
    )
    held = (
        select(AUDIT.id, AUDIT.timestamp, AUDIT.resource_id, *keys)
        .where(*within, AUDIT.action == "tool_call", AUDIT.status == pulse.HELD_STATUS)
        .cte()
    )
    status = case(
        (AUDIT.action == "approval_denied", "declined"),
        (AUDIT.action == "approval_expired", "expired"),
        else_=AUDIT.status,
    )
    outcomes = (
        select(AUDIT.id, AUDIT.timestamp, status.label("status"), *keys)
        .where(
            *within,
            AUDIT.action.in_(
                ("approval_tool_executed", "approval_denied", "approval_expired")
            ),
        )
        .cte()
    )
    # Resolve only the outcome ids in this window. A creation may be
    # arbitrarily old, so probe the account/approval expression index without
    # a lower time bound. Keep the key literal even on generic plans.
    approval_id = AUDIT.details.op("->>", return_type=String())(
        literal_column("'approval_id'")
    )
    # Keep action and timestamp outside the keyed lookup. Flattening it
    # lets PostgreSQL bitmap-scan the entire approval_created action index
    # again for each outcome. OFFSET 0 retains all rows, including ties.
    found = (
        select(keys[0], AUDIT.action, AUDIT.timestamp)
        .where(AUDIT.account_id == read.account, approval_id == outcomes.c.aid)
        .correlate(outcomes)
        .offset(0)
        .subquery()
    )
    created = (
        select(found.c.cid)
        .where(found.c.action == "approval_created", found.c.timestamp < window.until)
        .distinct()
        .lateral()
    )
    linked = (
        select(created.c.cid, outcomes.c.id, outcomes.c.timestamp, outcomes.c.status)
        .select_from(outcomes.join(created, true()))
        .where(outcomes.c.aid.is_not(None))
        .cte("held_outcome_links")
        .prefix_with("MATERIALIZED")
    )
    match = select(
        held.c.id.label("call_id"),
        outcomes.c.id,
        outcomes.c.timestamp,
        outcomes.c.status,
    ).where(outcomes.c.timestamp >= held.c.timestamp)
    matches = union_all(
        match.where(held.c.cid == outcomes.c.cid),
        match.where(held.c.aid == outcomes.c.aid),
        select(held.c.id, linked.c.id, linked.c.timestamp, linked.c.status).where(
            held.c.cid == linked.c.cid, linked.c.timestamp >= held.c.timestamp
        ),
    ).subquery()
    m = matches.c
    resolved = (
        select(m.call_id, m.status)
        .distinct(m.call_id)
        .order_by(m.call_id, m.timestamp.desc(), m.id.desc())
        .subquery()
    )
    return held, resolved


#: A held call is recorded with one of these when its caller stops waiting.
#: What became of it is on the request.
UNDECIDED_CALL = ("declined", "denied", "expired", "cancelled")


def _decided_since(read: Read, window: pulse.Window) -> tuple[Any, Any]:
    """Read what became of the request behind each refused or abandoned call.

    A call names its request by id, or by a correlation that only one request
    has. Every other refusal keeps its recorded status.

    Args:
        read: The scoped reader.
        window: Reporting window of the calls.

    Returns:
        The calls, once each, and the status of a call's request or NULL.
    """
    request = models.ApprovalRequest
    calls = (
        select(
            AUDIT.id,
            AUDIT.timestamp,
            AUDIT.resource_id,
            AUDIT.status,
            func.nullif(AUDIT.details["correlation_id"].astext, "").label("cid"),
            func.nullif(AUDIT.details["approval_id"].astext, "").label("aid"),
        )
        .where(
            AUDIT.account_id == read.account,
            AUDIT.timestamp >= window.since,
            AUDIT.timestamp < window.until,
            AUDIT.action == literal_column("'tool_call'"),
            AUDIT.status.in_(UNDECIDED_CALL),
        )
        .cte()
    )

    def by_key(key: Any, wanted: Any) -> Any:
        """Map each wanted key that one request has to that request's status."""
        # Look the calls up in two maps, each built once. PostgreSQL expects
        # hardly any of these calls, so given a join it may compare every call
        # with every request: refused calls times requests in a busy month.
        only = (
            select(
                key.label("key"),
                func.min(request.status.cast(String)).label("status"),
            )
            .where(
                request.account_id == read.account,
                request.requested_at < window.until,
                key
                == func.any(
                    func.array(select(wanted).correlate(None).scalar_subquery())
                ),
            )
            .group_by(key)
            .having(func.count() == 1)
            .subquery()
        )
        found = select(func.jsonb_object_agg(only.c.key, only.c.status))
        return found.scalar_subquery().op("->>", return_type=String())(wanted)

    c = calls.c
    status = case(
        (c.aid.is_not(None), by_key(request.id.cast(String), c.aid)),
        else_=by_key(request.correlation_id, c.cid),
    )
    return calls, status


def decided_status(read: Read, window: pulse.Window, recorded: Any) -> Any:
    """Give a refused call the state of its request, else what was recorded."""
    calls, status = _decided_since(read, window)
    states = select(func.jsonb_object_agg(calls.c.id, status)).scalar_subquery()
    return case(
        (
            and_(AUDIT.action == "tool_call", AUDIT.status.in_(UNDECIDED_CALL)),
            func.coalesce(states.op("->>")(AUDIT.id.cast(String)), AUDIT.status),
        ),
        else_=recorded,
    )


def tool_status(read: Read, window: pulse.Window) -> Any:
    """Resolve held calls for event lists without multiplying rows."""
    _, resolved = _held_outcomes(read, window)
    # This uncorrelated scalar is computed once, even if PostgreSQL estimates
    # a single match and would otherwise rescan every result per audit row.
    statuses = select(
        func.jsonb_object_agg(resolved.c.call_id, resolved.c.status)
    ).scalar_subquery()
    return case(
        (
            and_(AUDIT.action == "tool_call", AUDIT.status == pulse.HELD_STATUS),
            func.coalesce(statuses.op("->>")(AUDIT.id.cast(String)), AUDIT.status),
        ),
        else_=AUDIT.status,
    )


def tool_buckets(
    read: Read, w: pulse.Window, errors: tuple[str, ...], *, include_work: bool
) -> Any:
    """Read ordinary calls from the covering index and resolve only held calls."""
    within = (
        AUDIT.account_id == read.account,
        # Keep the partial index available to a generic plan.
        AUDIT.action == literal_column("'tool_call'"),
        AUDIT.timestamp >= w.since,
        AUDIT.timestamp < w.until,
    )
    ordinary = select(AUDIT.timestamp, AUDIT.resource_id, AUDIT.status).where(
        *within, AUDIT.status.not_in((pulse.HELD_STATUS, *UNDECIDED_CALL))
    )
    # Only a refused call needs its details: its request may be decided since.
    undecided, decided = _decided_since(read, w)
    refused = select(
        undecided.c.timestamp,
        undecided.c.resource_id,
        func.coalesce(decided, undecided.c.status),
    )
    held, resolved = _held_outcomes(read, w)
    outcomes = select(
        held.c.timestamp,
        held.c.resource_id,
        func.coalesce(resolved.c.status, pulse.HELD_STATUS),
    ).outerjoin(resolved, held.c.id == resolved.c.call_id)
    calls = union_all(ordinary, refused, outcomes).subquery()
    bucket = func.date_trunc(w.granularity, calls.c.timestamp)
    counts = select(
        bucket.label("at"),
        func.count().label("calls"),
        func.count().filter(calls.c.status.in_(errors)).label("errors"),
    ).group_by(bucket)
    if include_work:
        counts = counts.add_columns(
            func.count()
            .filter(
                calls.c.status.in_(("executed", "success", "succeeded")),
                calls.c.resource_id.in_(pulse.WORK_TOOLS),
            )
            .label("work")
        )
    return counts


def _tools(read: Read, w: pulse.Window) -> dict[str, Any]:
    rows = read.db.execute(tool_buckets(read, w, ERRORS, include_work=False)).all()
    found = {row.at: row.calls for row in rows}
    return {
        "requests": sum(row.calls for row in rows),
        "failed": sum(row.errors for row in rows),
        "requests_series": [found.get(t) for t in w.starts],
    }


def forecast(
    spend: float | None, start: datetime | None, end: datetime | None, now: datetime
) -> float | None:
    """Project only a positive observation at least a tenth into a finite period."""
    if not start or not end or not spend or spend <= 0 or not start <= now < end:
        return None
    fraction = (now - start) / (end - start)
    return spend / fraction if fraction >= 0.1 else None


_RANGE_PERIODS = {
    "today": models.BudgetPeriod.daily,
    "this-month": models.BudgetPeriod.monthly,
}


def _matches_range(
    read: Read, period: models.BudgetPeriod, start: datetime, end: datetime
) -> bool:
    """Say whether a budget is measured over the range being read.

    A calendar range matches a budget of its own period. Bounds alone would not
    do: on 1 January the day, the month and the year all start together.

    Args:
        read: The reading window and its range.
        period: The budget's period.
        start: Start of the budget's current period.
        end: End of the budget's current period.

    Returns:
        Whether the limit may stand beside the range's spend.
    """
    if start != read.window.since_utc:
        return False
    if read.period in _RANGE_PERIODS:
        return _RANGE_PERIODS[read.period] == period
    return end == read.window.until_utc


def balances(read: Read, agents_only: bool = False) -> list[dict[str, Any]]:
    """Read current rollups in batches. Global and account share one bucket."""
    policy = models.BudgetPolicy
    query = select(policy).where(policy.account_id == read.account)
    if agents_only:
        query = query.where(
            policy.subject_type.in_(("managed_agent", "managed_agents")),
            policy.subject_id.in_(select(models.ManagedAgent.id).where(read.agents())),
        )
    else:
        query = query.where(
            policy.subject_type.in_(("account", "global")),
            policy.subject_id.is_(None),
            or_(policy.model_alias.is_(None), policy.model_alias == ""),
        )
    rows = read.db.scalars(query.order_by(policy.period, policy.id)).all()
    facts = []
    for offset in range(0, len(rows), 100):
        batch = rows[offset : offset + 100]
        buckets = []
        for row in batch:
            kind, subject, alias = budget.spend_bucket_for_policy(row)
            start = budget.get_period_start(read.now, row.period)
            buckets.append(
                (
                    budget.normalize_budget_subject_type(kind),
                    subject,
                    alias or None,
                    row.period,
                    start,
                )
            )
        amounts = budget.crud_budget_spend.get_spend_multi(
            read.db, read.account, list(dict.fromkeys(buckets))
        )
        for row, key in zip(batch, buckets, strict=True):
            start = key[-1]
            end = budget.get_period_end(read.now, row.period)
            amount = amounts.get(key)
            facts.append(
                {
                    "id": row.id,
                    "subject_id": row.subject_id,
                    "period": models.BudgetPeriod(row.period).value,
                    "start": start,
                    "end": end,
                    "soft": row.soft_limit_usd,
                    "hard": row.hard_limit_usd,
                    "spend": amount,
                    "forecast": forecast(amount, start, end, read.now),
                    "matches_range": _matches_range(
                        read, models.BudgetPeriod(row.period), start, end
                    ),
                }
            )
    return facts


def usage(read: Read, unit: str) -> Result:
    """Give each unit its own observed prior and sparse series."""
    result = Result(unit)
    if "cost" not in read.rights:
        return result
    from preloop.services.price_gap_access import may_set_prices

    current = _models(read, read.window)
    prior = _models(read, read.previous)
    result.details = {
        "source": "model_gateway",
        "scope": "account",
        "current": current,
        "prior": prior if prior["requests"] else None,
        "can_manage": read.inbox.manage_budgets,
        "can_set_prices": bool(current["unpriced"])
        and may_set_prices(read.db, read.user),
    }
    if "audit" in read.rights:
        result.details["tool_calls"] = read.db.scalar(
            # Count rows, not ids: the partial index alone answers this.
            select(func.count())
            .select_from(AUDIT)
            .where(
                AUDIT.account_id == read.account,
                AUDIT.action == literal_column("'tool_call'"),
                AUDIT.timestamp >= read.window.since,
                AUDIT.timestamp < read.window.until,
            )
        )
    result.coverage = {
        "unpriced": current["unpriced"],
        "missing_tokens": current["missing_tokens"],
    }
    result.visible = bool(current["requests"])
    gap = "unpriced" if unit == "dollars" else "missing_tokens"
    result.headline = current[unit]
    result.series = current[unit + "_series"]
    if not current[gap] and not prior[gap] and current[unit] is not None:
        result.prior = prior[unit]
    policy = models.BudgetPolicy
    try:
        with read.db.begin_nested():
            limits = balances(read)
            scoped = read.db.scalar(
                select(func.count())
                .select_from(policy)
                .where(
                    policy.account_id == read.account,
                    or_(
                        ~policy.subject_type.in_(("global", "account")),
                        policy.subject_id.is_not(None),
                        func.coalesce(policy.model_alias, "") != "",
                    ),
                )
            )
            result.details.update(budgets=limits[:50], scoped_budgets=scoped)
            result.visible |= bool(limits or scoped)
    except SQLAlchemyError:
        result.coverage["budgets"] = "unavailable"
    return result


def _rates(read: Read) -> list[dict[str, Any]]:
    """Last numeric headers per provider and model. Never return raw headers."""
    fields = (
        "requests_limit",
        "requests_remaining",
        "tokens_limit",
        "tokens_remaining",
    )
    rows = crud_api_usage.get_latest_rate_limit_snapshots(
        read.db, account_id=str(read.account), limit=50
    )
    limits = []
    for row in rows:
        at = pulse.naive_utc(row["observed_at"])
        snapshot = row["rate_limit"]
        if not read.window.since <= at < read.window.until or not isinstance(
            snapshot, dict
        ):
            continue
        numeric = {
            k: snapshot[k]
            for k in fields
            if type(snapshot.get(k)) is int and 0 <= snapshot[k] <= 2**53 - 1
        }
        if numeric:
            limits.append(
                {
                    "provider": row["provider_name"],
                    "model": row["model_alias"],
                    "at": pulse.aware(at),
                    **numeric,
                }
            )
    return limits


#: Different errors named on Home; the traffic page lists every request.
FAILURE_GROUPS = 3


def _failures(read: Read) -> list[dict[str, Any]]:
    """Say what most failed requests have in common, largest group first.

    ``count`` covers the whole window. Callers, model and cause are read from
    the newest receipts of each group, as in the Inbox.

    Args:
        read: The scoped reader. Callers are named only when visible to them.

    Returns:
        At most ``FAILURE_GROUPS`` groups by HTTP status and error class.
    """
    from preloop.models.crud import console_inbox_usage as inbox

    scope = and_(model_scope(read, read.window), failed_request_condition())
    rows = read.db.execute(
        select(
            USAGE.status_code,
            USAGE.error_class,
            func.count().label("requests"),
            func.min(USAGE.timestamp).label("first"),
            func.max(USAGE.timestamp).label("last"),
        )
        .where(scope)
        .group_by(USAGE.status_code, USAGE.error_class)
        .order_by(func.count().desc(), USAGE.status_code)
        .limit(FAILURE_GROUPS)
    ).all()
    samples = [
        read.db.execute(
            select(
                USAGE.id,
                usage_alias(read.db, read.account).label("model_alias"),
                USAGE.provider_name,
            )
            .where(
                scope,
                USAGE.status_code == row.status_code,
                USAGE.error_class.is_not_distinct_from(row.error_class),
            )
            .order_by(USAGE.timestamp.desc(), USAGE.id.desc())
            .limit(inbox.GROUP_SAMPLE)
        ).all()
        for row in rows
    ]
    receipts = inbox.receipts_of(
        read.db, {item.id for sample in samples for item in sample}
    )
    named = inbox.callers_of(read.db, read.user, read.inbox, receipts.values())

    def only(values: set[str | None]) -> str | None:
        return values.pop() if len(values) == 1 else None

    groups = []
    for row, sample in zip(rows, samples, strict=True):
        group = inbox.describe_group(
            row.status_code,
            row.error_class,
            [receipts[item.id] for item in sample if item.id in receipts],
            named,
        )
        last = pulse.aware(row.last)
        groups.append(
            {
                **group,
                "count": int(row.requests),
                "first_at": pulse.aware(row.first),
                "at": last,
                # The Inbox drops these, so Home offers no repair for them.
                "over": inbox.has_ended(group["cause"], last, read.now),
                "model": only({item.model_alias for item in sample}),
                "provider": only({item.provider_name for item in sample}),
            }
        )
    return groups


def gateway(read: Read) -> Result:
    """Each plane needs its own permission, including an idle plane."""
    result = Result("requests")
    planes = {}
    if "cost" in read.rights:
        facts = _models(read, read.window)
        planes["model"] = {
            k: facts[k]
            for k in (
                "requests",
                "failed",
                "rate_limited",
                "requests_series",
                "failed_series",
            )
        }
        if facts["failed"]:
            planes["model"]["failures"] = _failures(read)
        planes["model"].update(
            endpoints=["/openai/v1", "/anthropic/v1", "/google/v1"],
            docs="/guide/ai-proxy",
        )
        try:
            with read.db.begin_nested():
                planes["model"]["limits"] = _rates(read)
        except SQLAlchemyError:
            result.coverage["limits"] = "unavailable"
    if "audit" in read.rights:
        planes["tool"] = {
            **_tools(read, read.window),
            "endpoints": ["/mcp"],
            "docs": "/guide/mcp-server",
        }
    if not planes:
        return result
    key = models.ApiKey
    active = read.db.scalar(
        select(func.count(key.id)).where(
            key.account_id == read.account,
            key.user_id == read.user.id,
            key.is_active.is_(True),
            key.credential_type == "legacy",
            key.credential_version.is_(None),
            key.ci_principal_id.is_(None),
            key.ci_actions.is_(None),
            or_(key.expires_at.is_(None), key.expires_at > read.window.until),
        )
    )
    token = models.OAuthMCPAccessToken
    connected = read.db.scalar(
        select(token.id)
        .where(
            token.account_id == read.account,
            token.user_id == read.user.id
            if "agents" not in read.rights or read.owner
            else true(),
            token.is_revoked.is_(False),
            or_(
                token.expires_at.is_(None),
                token.expires_at > int(read.now.timestamp()),
            ),
        )
        .limit(1)
    )
    primary = (
        "model"
        if "model" in planes
        and (planes["model"]["requests"] or not planes.get("tool", {}).get("requests"))
        else "tool"
    )
    for plane in planes.values():
        plane["served"] = bool(plane["requests"])
    result.unit = "requests" if primary == "model" else "calls"
    result.visible = bool(
        active or connected or any(p["served"] for p in planes.values())
    )
    result.headline = planes[primary]["requests"]
    result.series = planes[primary]["requests_series"]
    result.details = {
        "planes": planes,
        "scope": "account",
        "active_keys": active,
        "manage_keys": "/console/settings/api-keys",
    }
    return result
