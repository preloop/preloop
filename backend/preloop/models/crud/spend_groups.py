"""Grouped gateway spend for the Spend page.

One aggregate per dimension (person, agent, flow, model) over the selected
window and the equal prior window. Each usage id counts once however many
groups or retries reference the same piece of work. Unassigned work and
withheld identities share the ``None`` group so totals still reconcile. A run
of a flow is not an agent: under ``agent`` all of them share one group, and
``flow`` splits them by flow.
"""

from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from sqlalchemy import String, and_, case, cast, func, or_
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_directory
from preloop.models import models
from preloop.models.crud.console_read import report_memory
from preloop.models.crud.api_usage import (
    ModelSessionScope,
    exclude_customer_overhead_condition,
    gateway_action_condition,
    own_failure_condition,
    unpriced_execution_condition,
)
from preloop.models.crud.fleet_work import ASSIGNED_LINKS
from preloop.models.crud.model_alias import usage_alias, usage_alias_is
from preloop.models.crud.spend_visibility import ordinary_usage, report_usage

SpendDimension = Literal["person", "agent", "flow", "model"]

#: Cost sources that carry a provider's own charge rather than our estimate.
ACTUAL_COST_SOURCES = ("provider", "reconciled", "imported")

#: The one group of every flow run when spend is grouped by agent. No agent
#: can have this id: agent principals are UUIDs.
FLOW_RUNS_KEY = "flow_runs"


def _flow_run_condition() -> Any:
    """Match a request a flow run made, not an agent working in one."""
    usage = models.ApiUsage
    return or_(
        usage.runtime_principal_type == "flow_execution",
        and_(
            usage.runtime_principal_id.is_(None),
            usage.flow_execution_id.is_not(None),
        ),
    )


def _naive(value: datetime) -> datetime:
    """Return ``value`` as naive UTC, the storage form of usage timestamps."""
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _key_and_label(
    db: Session,
    dimension: SpendDimension,
    account_id: str,
    identifiable: Any,
    session_scope: ModelSessionScope | None,
) -> tuple[Any, Any, list[Any]]:
    """Return the group key, its label expression and outer joins."""
    usage = models.ApiUsage
    if dimension == "person":
        user = member_directory([account_id])
        return (
            cast(usage.user_id, String),
            func.max(user.c.display_name),
            [
                (
                    user,
                    and_(
                        user.c.id == usage.user_id,
                        user.c.account_id == usage.account_id,
                    ),
                )
            ],
        )
    if dimension == "agent":
        # An execution principal is one run, so grouping by it listed every run
        # of a flow as an agent.
        run = and_(_flow_run_condition(), identifiable)
        if session_scope is not None:
            # Keep spend of a run this person may not see in the unassigned
            # group, and normal agents intact.
            run = and_(run, session_scope.condition(account_id))
        visible = and_(
            usage.runtime_principal_id.is_not(None),
            usage.runtime_principal_type.is_distinct_from("flow_execution"),
            identifiable,
        )
        return (
            case((run, FLOW_RUNS_KEY), (visible, usage.runtime_principal_id)),
            func.max(case((run, "Flow runs"), (visible, usage.runtime_principal_name))),
            [],
        )
    if dimension == "flow":
        flow = models.Flow
        visible = identifiable
        return (
            case((visible, cast(usage.flow_id, String))),
            func.max(case((visible, flow.name))),
            [
                (
                    flow,
                    and_(flow.id == usage.flow_id, flow.account_id == usage.account_id),
                )
            ],
        )
    alias = func.coalesce(usage_alias(db, account_id), "unknown")
    return alias, func.max(alias), []


def _source(
    db: Session,
    account_id: str,
    dimension: SpendDimension,
    selection: Any,
    session_scope: ModelSessionScope | None,
) -> tuple[Any, Any, Any, list[Any]]:
    """Resolve session ancestry once for both the group key and its label."""
    receipts, visible = (
        report_usage(account_id, selection)
        if dimension in ("flow", "agent")
        else (models.ApiUsage, None)
    )
    key, label, joins = _key_and_label(
        db, dimension, account_id, visible, session_scope
    )
    return receipts, key, label, joins


def group_labels(
    db: Session,
    *,
    account_id: str,
    dimension: SpendDimension,
    start: datetime,
    end: datetime,
    prior_start: datetime | None = None,
    session_scope: ModelSessionScope | None = None,
) -> list[tuple[str | None, str | None]]:
    """Read current groups with the same searchable labels as the page.

    Agent names are stored per receipt. Include older names in the maximum
    when searching, but never count a key with only prior-period receipts.
    """
    usage = models.ApiUsage
    selection = and_(
        gateway_action_condition(),
        usage.account_id == account_id,
        exclude_customer_overhead_condition(),
        usage.timestamp >= _naive(prior_start or start),
        usage.timestamp < _naive(end),
    )
    receipts, key, label, joins = _source(
        db, account_id, dimension, selection, session_scope
    )
    query = db.query(key, label).select_from(receipts)
    for target, condition in joins:
        query = query.outerjoin(target, condition)
    if prior_start is not None:
        query = query.having(func.bool_or(usage.timestamp >= _naive(start)))
    with report_memory(db) if dimension in ("flow", "agent") else nullcontext():
        return [(k, v) for k, v in query.filter(selection).group_by(key)]


def spend_groups(
    db: Session,
    *,
    account_id: str,
    dimension: SpendDimension,
    start: datetime,
    end: datetime,
    prior_start: datetime,
    session_scope: ModelSessionScope | None = None,
) -> list[dict[str, Any]]:
    """Aggregate gateway spend per group for a window and its prior window.

    Args:
        db: Database session.
        account_id: Account whose usage is read.
        dimension: Grouping.
        start: Inclusive start of the selected window.
        end: Exclusive end of the selected window.
        prior_start: Inclusive start of the prior window, which ends at
            ``start``.
        session_scope: Current access to legacy run identities.

    Returns:
        One dict per group with usage in the selected window: ``key`` (None
        for unassigned), ``label``, ``amount`` (priced sum), ``requests``,
        ``unpriced``, ``free``, ``covered``, ``actual``, ``prior_amount``,
        ``prior_requests`` and ``prior_unpriced``.
    """
    usage = models.ApiUsage
    start, end, prior_start = _naive(start), _naive(end), _naive(prior_start)
    selection = and_(
        gateway_action_condition(),
        usage.account_id == account_id,
        exclude_customer_overhead_condition(),
        usage.timestamp >= prior_start,
        usage.timestamp < end,
    )
    receipts, key, label, joins = _source(
        db, account_id, dimension, selection, session_scope
    )
    current = and_(usage.timestamp >= start, usage.timestamp < end)
    prior = and_(usage.timestamp >= prior_start, usage.timestamp < start)
    unpriced = unpriced_execution_condition()
    query = db.query(
        key.label("key"),
        label.label("label"),
        func.sum(usage.estimated_cost).filter(current).label("amount"),
        func.count(usage.id).filter(current).label("requests"),
        func.count(usage.id).filter(and_(current, unpriced)).label("unpriced"),
        func.count(usage.id)
        .filter(
            and_(
                current,
                usage.estimated_cost == 0,
                usage.cost_source.is_distinct_from("subscription"),
            )
        )
        .label("free"),
        func.count(usage.id)
        .filter(and_(current, usage.cost_source == "subscription"))
        .label("covered"),
        func.count(usage.id)
        .filter(and_(current, usage.cost_source.in_(ACTUAL_COST_SOURCES)))
        .label("actual"),
        func.sum(usage.estimated_cost).filter(prior).label("prior_amount"),
        func.count(usage.id).filter(prior).label("prior_requests"),
        func.count(usage.id).filter(and_(prior, unpriced)).label("prior_unpriced"),
    ).select_from(receipts)
    for target, condition in joins:
        query = query.outerjoin(target, condition)
    with report_memory(db) if dimension in ("flow", "agent") else nullcontext():
        rows = (
            query.filter(selection)
            .group_by(key)
            .having(func.count(usage.id).filter(current) > 0)
            .all()
        )
    return [
        {
            "key": row.key,
            "label": row.label,
            "amount": float(row.amount) if row.amount is not None else None,
            "requests": int(row.requests or 0),
            "unpriced": int(row.unpriced or 0),
            "free": int(row.free or 0),
            "covered": int(row.covered or 0),
            "actual": int(row.actual or 0),
            "prior_amount": (
                float(row.prior_amount) if row.prior_amount is not None else None
            ),
            "prior_requests": int(row.prior_requests or 0),
            "prior_unpriced": int(row.prior_unpriced or 0),
        }
        for row in rows
    ]


def _group_condition(
    db: Session, account_id: str, dimension: SpendDimension, key: Optional[str]
) -> Any:
    """Return the WHERE clause selecting one group, or its unassigned rows."""
    usage = models.ApiUsage
    if dimension == "person":
        column: Any = usage.user_id
    elif dimension == "agent":
        if key == FLOW_RUNS_KEY:
            return _flow_run_condition()
        if key is None:
            return and_(
                usage.runtime_principal_id.is_(None),
                usage.flow_execution_id.is_(None),
            )
        column = usage.runtime_principal_id
    elif dimension == "flow":
        column = usage.flow_id
    else:
        # The model key is ``coalesce(model_alias, 'unknown')``.
        if key is None or key == "unknown":
            return or_(usage.model_alias.is_(None), usage.model_alias == "unknown")
        return usage_alias_is(db, account_id, key)
    if key is None:
        return column.is_(None)
    if dimension in ("person", "flow"):
        return cast(column, String) == key
    return column == key


def group_work(
    db: Session,
    *,
    account_id: str,
    dimension: SpendDimension,
    key: Optional[str],
    start: datetime,
    end: datetime,
    limit: int,
    offset: int,
    session_scope: ModelSessionScope | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """List the runs and sessions behind one group, largest estimate first.

    A unit of work is a flow run when the usage has one, otherwise the
    session, otherwise the single request. Each usage id counts once.

    Args:
        db: Database session.
        account_id: Account whose usage is read.
        dimension: Grouping of the opened group.
        key: Group key, or None for the unassigned group.
        start: Inclusive window start.
        end: Exclusive window end.
        limit: Units returned.
        offset: Units skipped.
        session_scope: Current access to linked sessions and runs.

    Returns:
        The page of units and the number of units in the group.
    """
    usage = models.ApiUsage
    flow = models.Flow
    attribution = models.IssueCostExecution
    run = cast(usage.flow_execution_id, String)
    session = cast(usage.runtime_session_id, String)
    unit = case(
        (usage.flow_execution_id.isnot(None), func.concat("run:", run)),
        (usage.runtime_session_id.isnot(None), func.concat("session:", session)),
        else_=func.concat("request:", cast(usage.id, String)),
    )
    unpriced = unpriced_execution_condition()
    selection = and_(
        gateway_action_condition(),
        usage.account_id == account_id,
        exclude_customer_overhead_condition(),
        usage.timestamp >= _naive(start),
        usage.timestamp < _naive(end),
        _group_condition(db, account_id, dimension, key),
    )
    base = (
        db.query(
            unit.label("unit"),
            func.max(run).label("run_id"),
            func.max(attribution.pr_key).label("pr_url"),
            func.max(session).label("session_id"),
            func.max(cast(usage.flow_id, String)).label("flow_id"),
            func.max(flow.name).label("flow_name"),
            func.sum(usage.estimated_cost).label("amount"),
            func.count(usage.id).label("requests"),
            func.count(usage.id).filter(unpriced).label("unpriced"),
            func.count(usage.id).filter(usage.is_retry.is_(True)).label("retries"),
            func.max(usage.timestamp).label("last_at"),
        )
        .outerjoin(
            models.FlowExecution, models.FlowExecution.id == usage.flow_execution_id
        )
        .outerjoin(
            attribution,
            and_(
                attribution.account_id == usage.account_id,
                attribution.execution_id == usage.flow_execution_id,
                attribution.flow_id == models.FlowExecution.flow_id,
                attribution.link.in_(ASSIGNED_LINKS),
            ),
        )
        .outerjoin(
            flow, and_(flow.id == usage.flow_id, flow.account_id == usage.account_id)
        )
        .filter(selection, ordinary_usage(account_id, selection))
        .group_by(unit)
    )
    if session_scope is not None:
        base = base.filter(session_scope.condition(account_id))
    total = base.order_by(None).count()
    rows = (
        base.order_by(
            func.coalesce(func.sum(usage.estimated_cost), -1.0).desc(), unit.asc()
        )
        .limit(limit)
        .offset(offset)
        .all()
    )
    return (
        [
            {
                "unit": row.unit,
                "run_id": row.run_id,
                "pr_url": row.pr_url,
                "session_id": row.session_id,
                "flow_id": row.flow_id,
                "flow_name": row.flow_name,
                "amount": float(row.amount) if row.amount is not None else None,
                "requests": int(row.requests or 0),
                "unpriced": int(row.unpriced or 0),
                "retries": int(row.retries or 0),
                "last_at": row.last_at,
            }
            for row in rows
        ],
        int(total),
    )


def daily_spend(
    db: Session,
    *,
    account_id: str,
    start: datetime,
    end: datetime,
) -> dict[str, dict[str, Any]]:
    """Return priced spend and unpriced counts per UTC day in a window.

    Args:
        db: Database session.
        account_id: Account whose usage is read.
        start: Inclusive window start.
        end: Exclusive window end.

    Returns:
        ``{"YYYY-MM-DD": {...}}`` for days with usage: ``amount``,
        ``requests``, ``unpriced``, ``tokens``, and the requests and tokens a
        subscription covers.
    """
    usage = models.ApiUsage
    day = func.date_trunc("day", usage.timestamp)
    unpriced = unpriced_execution_condition()
    covered = usage.cost_source == "subscription"
    rows = (
        db.query(
            day.label("day"),
            func.coalesce(func.sum(usage.estimated_cost), 0.0).label("amount"),
            func.count(usage.id).label("requests"),
            func.count(usage.id).filter(unpriced).label("unpriced"),
            func.coalesce(func.sum(usage.total_tokens), 0).label("tokens"),
            func.count(usage.id).filter(covered).label("subscription_requests"),
            func.coalesce(func.sum(usage.total_tokens).filter(covered), 0).label(
                "subscription_tokens"
            ),
        )
        .filter(
            gateway_action_condition(),
            usage.account_id == account_id,
            exclude_customer_overhead_condition(),
            usage.timestamp >= _naive(start),
            usage.timestamp < _naive(end),
        )
        .group_by(day)
        .all()
    )
    return {
        row.day.date().isoformat(): {
            "amount": float(row.amount or 0.0),
            "requests": int(row.requests or 0),
            "unpriced": int(row.unpriced or 0),
            "tokens": int(row.tokens),
            "subscription_requests": int(row.subscription_requests),
            "subscription_tokens": int(row.subscription_tokens),
        }
        for row in rows
    }


def unpriced_models(
    db: Session,
    *,
    account_id: str,
    start: datetime,
    end: datetime,
    limit: int | None = 20,
) -> list[dict[str, Any]]:
    """Return models with unpriced usage in a window, with their model id.

    Args:
        db: Database session.
        account_id: Account whose usage is read.
        start: Inclusive window start.
        end: Exclusive window end.
        limit: Models returned, most unpriced requests first.

    Returns:
        ``model_alias``, ``ai_model_id`` (or None), ``requests`` and the first
        and last unpriced timestamps per model.
    """
    usage = models.ApiUsage
    alias = func.coalesce(usage_alias(db, account_id), "unknown")
    rows = (
        db.query(
            alias.label("alias"),
            func.max(cast(usage.ai_model_id, String)).label("ai_model_id"),
            func.count(usage.id).label("requests"),
            func.min(usage.timestamp).label("first_at"),
            func.max(usage.timestamp).label("last_at"),
        )
        .filter(
            gateway_action_condition(),
            usage.account_id == account_id,
            exclude_customer_overhead_condition(),
            usage.timestamp >= _naive(start),
            usage.timestamp < _naive(end),
            unpriced_execution_condition(),
        )
        .group_by(alias)
        .order_by(func.count(usage.id).desc(), alias.asc())
        .limit(limit)
        .all()
    )
    return [
        {
            "model_alias": str(row.alias),
            "ai_model_id": row.ai_model_id,
            "requests": int(row.requests or 0),
            "first_at": row.first_at,
            "last_at": row.last_at,
        }
        for row in rows
    ]


def account_limits(db: Session, *, account_id: str) -> list[models.BudgetPolicy]:
    """Return account-wide dollar limits that apply to every model.

    Args:
        db: Database session.
        account_id: Account whose policies are read.

    Returns:
        Account or global policies without a model filter.
    """
    policy = models.BudgetPolicy
    return list(
        db.query(policy)
        .filter(
            policy.account_id == account_id,
            policy.subject_type.in_(("account", "global")),
            policy.subject_id.is_(None),
            or_(policy.model_alias.is_(None), policy.model_alias == ""),
        )
        .all()
    )


def traffic_coverage(
    db: Session, *, account_id: str, start: datetime, end: datetime
) -> dict[str, int]:
    """Count requests, failures, rate limits and rate coverage in a window.

    Args:
        db: Database session.
        account_id: Account whose usage is read.
        start: Inclusive window start.
        end: Exclusive window end.

    Returns:
        ``requests``, ``failed``, ``rate_limited``, ``unpriced``,
        ``unpriced_models``, ``priced``, ``actual`` and ``free`` counts.
    """
    usage = models.ApiUsage
    unpriced = unpriced_execution_condition()
    window = (
        gateway_action_condition(),
        usage.account_id == account_id,
        exclude_customer_overhead_condition(),
        usage.timestamp >= _naive(start),
        usage.timestamp < _naive(end),
    )
    # Only the failed rows are read for whose call it was.
    failures = (
        db.query(
            func.count(usage.id).label("failed"),
            func.count(usage.id).filter(usage.status_code == 429).label("limited"),
        )
        .filter(*window, own_failure_condition())
        .one()
    )
    row = (
        db.query(
            func.count(usage.id).label("requests"),
            func.count(usage.id).filter(unpriced).label("unpriced"),
            func.count(
                func.distinct(func.coalesce(usage_alias(db, account_id), "unknown"))
            )
            .filter(unpriced)
            .label("unpriced_models"),
            func.count(usage.id).filter(usage.estimated_cost > 0).label("priced"),
            func.count(usage.id)
            .filter(usage.cost_source.in_(ACTUAL_COST_SOURCES))
            .label("actual"),
            func.count(usage.id).filter(usage.estimated_cost == 0).label("free"),
        )
        .filter(*window)
        .one()
    )
    return {
        "requests": int(row.requests or 0),
        "failed": int(failures.failed or 0),
        "rate_limited": int(failures.limited or 0),
        "unpriced": int(row.unpriced or 0),
        "unpriced_models": int(row.unpriced_models or 0),
        "priced": int(row.priced or 0),
        "actual": int(row.actual or 0),
        "free": int(row.free or 0),
    }


def price_revision(db: Session, *, account_id: str) -> tuple[Any, ...]:
    """Return what a reprice preview depends on, as a comparable tuple.

    The account's cost revision moves with every reprice, backfill or import;
    the newest update and the number of rate overrides and models move with
    every saved or removed rate.

    Args:
        db: Database session.
        account_id: Account whose rates are read.

    Returns:
        ``(cost_revision, overrides_count, overrides_updated, models_count,
        models_updated)``.
    """
    account = db.get(models.Account, account_id)
    meta = (account.meta_data or {}) if account is not None else {}
    revision = meta.get("cost_cache_revision") if isinstance(meta, dict) else None
    override = models.ModelPriceOverride
    model = models.AIModel
    overrides = (
        db.query(func.count(override.id), func.max(override.updated_at))
        .filter(override.account_id == account_id)
        .one()
    )
    ai_models = (
        db.query(func.count(model.id), func.max(model.updated_at))
        .filter(model.account_id == account_id)
        .one()
    )
    return (
        revision,
        int(overrides[0] or 0),
        overrides[1].isoformat() if overrides[1] else None,
        int(ai_models[0] or 0),
        ai_models[1].isoformat() if ai_models[1] else None,
    )


TrafficResult = Literal["allowed", "failed", "rate_limited", "unpriced"]


def _traffic_query(
    db: Session,
    *,
    account_id: str,
    start: datetime,
    end: datetime,
    search: Optional[str],
    result: Optional[TrafficResult],
    model_alias: Optional[str],
    provider_name: Optional[str],
    api_key_id: Optional[str],
    agent_id: Optional[str],
    flow_id: Optional[str],
    columns: list[Any],
    session_scope: ModelSessionScope | None,
) -> Any:
    """Build the filtered request query shared by the page and its count."""
    usage = models.ApiUsage
    flow = models.Flow
    key = models.ApiKey
    selection = and_(
        gateway_action_condition(),
        usage.account_id == account_id,
        exclude_customer_overhead_condition(),
        usage.timestamp >= _naive(start),
        usage.timestamp < _naive(end),
    )
    query = (
        db.query(*columns)
        .select_from(usage)
        .outerjoin(
            flow, and_(flow.id == usage.flow_id, flow.account_id == usage.account_id)
        )
        .outerjoin(
            key, and_(key.id == usage.api_key_id, key.account_id == usage.account_id)
        )
        .filter(selection)
    )
    if session_scope is not None:
        query = query.filter(session_scope.condition(account_id))
    if result == "rate_limited":
        query = query.filter(own_failure_condition(), usage.status_code == 429)
    elif result == "failed":
        query = query.filter(own_failure_condition(), usage.status_code != 429)
    elif result == "unpriced":
        query = query.filter(
            usage.status_code < 400,
            unpriced_execution_condition(),
        )
    elif result == "allowed":
        query = query.filter(usage.status_code < 400)
    if model_alias:
        query = query.filter(usage_alias_is(db, account_id, model_alias))
    if provider_name:
        query = query.filter(usage.provider_name == provider_name)
    if api_key_id:
        query = query.filter(cast(usage.api_key_id, String) == api_key_id)
    # The same rule Breakdowns groups by, so its count opens the same requests.
    if agent_id:
        query = query.filter(_group_condition(db, account_id, "agent", agent_id))
    if flow_id:
        query = query.filter(_group_condition(db, account_id, "flow", flow_id))
    if search:
        escaped = search.replace("\\", "\\\\").replace("%", "\\%")
        pattern = "%" + escaped.replace("_", "\\_") + "%"
        query = query.filter(
            or_(
                usage_alias(db, account_id).ilike(pattern),
                usage.provider_name.ilike(pattern),
                usage.runtime_principal_name.ilike(pattern),
                flow.name.ilike(pattern),
                key.name.ilike(pattern),
                cast(usage.id, String).ilike(pattern),
            )
        )
    candidates = (
        query.with_entities(usage.runtime_session_id)
        .filter(usage.runtime_session_id.is_not(None))
        .statement
    )
    return query.filter(ordinary_usage(account_id, selection, candidates=candidates))


def list_traffic(
    db: Session,
    *,
    account_id: str,
    start: datetime,
    end: datetime,
    search: Optional[str] = None,
    result: Optional[TrafficResult] = None,
    model_alias: Optional[str] = None,
    provider_name: Optional[str] = None,
    api_key_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    flow_id: Optional[str] = None,
    session_scope: ModelSessionScope | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], bool]:
    """List reportable gateway requests in a window, newest first.

    Unlike the interaction search this reads the usage rows themselves, so
    requests whose content was never captured are listed too.

    Args:
        db: Database session.
        account_id: Account whose requests are read.
        start: Inclusive window start.
        end: Exclusive window end.
        search: Case-insensitive match on model, provider, agent, flow, key
            name or request id.
        result: Only allowed, failed, rate-limited or unpriced requests.
        model_alias: Only this model.
        provider_name: Only this provider.
        api_key_id: Only this key.
        agent_id: Only this agent, or every flow run for ``flow_runs``.
        flow_id: Only this flow.
        session_scope: Current access to linked sessions and runs.
        limit: Page size.
        offset: Rows skipped.

    Returns:
        The page and whether another page follows.
    """
    usage = models.ApiUsage
    rows = (
        _traffic_query(
            db,
            account_id=account_id,
            start=start,
            end=end,
            search=search,
            result=result,
            model_alias=model_alias,
            provider_name=provider_name,
            api_key_id=api_key_id,
            agent_id=agent_id,
            flow_id=flow_id,
            session_scope=session_scope,
            columns=[
                usage.id,
                usage.ai_model_id,
                usage.timestamp,
                usage.status_code,
                usage.error_class,
                usage.provider_name,
                usage_alias(db, account_id).label("model_alias"),
                usage.flow_id,
                models.Flow.name.label("flow_name"),
                usage.flow_execution_id,
                usage.runtime_session_id,
                usage.runtime_principal_type,
                usage.runtime_principal_name,
                usage.api_key_id,
                models.ApiKey.name.label("api_key_name"),
                usage.estimated_cost,
                usage.cost_source,
                usage.total_tokens,
            ],
        )
        .order_by(usage.timestamp.desc(), usage.id.desc())
        .limit(limit + 1)
        .offset(offset)
        .all()
    )
    items = [
        {
            "api_usage_id": str(row.id),
            "ai_model_id": str(row.ai_model_id) if row.ai_model_id else None,
            "timestamp": row.timestamp,
            "status_code": row.status_code,
            "error_class": row.error_class,
            "provider_name": row.provider_name,
            "model_alias": row.model_alias,
            "flow_id": str(row.flow_id) if row.flow_id else None,
            "flow_name": row.flow_name,
            "flow_execution_id": (
                str(row.flow_execution_id) if row.flow_execution_id else None
            ),
            "runtime_session_id": (
                str(row.runtime_session_id) if row.runtime_session_id else None
            ),
            "runtime_principal_type": row.runtime_principal_type,
            "runtime_principal_name": row.runtime_principal_name,
            "api_key_id": str(row.api_key_id) if row.api_key_id else None,
            "api_key_name": row.api_key_name,
            "estimated_cost": row.estimated_cost,
            "rate_source": row.cost_source,
            "unpriced": row.estimated_cost is None
            and row.cost_source != "subscription"
            and int(row.total_tokens or 0) > 0
            and row.status_code < 400,
        }
        for row in rows[:limit]
    ]
    return items, len(rows) > limit


def count_traffic(
    db: Session,
    *,
    account_id: str,
    start: datetime,
    end: datetime,
    search: Optional[str] = None,
    result: Optional[TrafficResult] = None,
    model_alias: Optional[str] = None,
    provider_name: Optional[str] = None,
    api_key_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    flow_id: Optional[str] = None,
    session_scope: ModelSessionScope | None = None,
) -> int:
    """Count the requests of the same selection as :func:`list_traffic`."""
    return int(
        _traffic_query(
            db,
            account_id=account_id,
            start=start,
            end=end,
            search=search,
            result=result,
            model_alias=model_alias,
            provider_name=provider_name,
            api_key_id=api_key_id,
            agent_id=agent_id,
            flow_id=flow_id,
            session_scope=session_scope,
            columns=[func.count(models.ApiUsage.id)],
        ).scalar()
        or 0
    )
