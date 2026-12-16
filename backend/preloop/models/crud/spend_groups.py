"""Grouped gateway spend for the Spend page.

One aggregate per dimension (person, agent, flow, model) over the selected
window and the equal prior window, read in a single pass. Every usage row is
one ``api_usage`` id, so a row counts once however many groups or retries
reference the same piece of work. Rows with no owner in a dimension form the
``None`` group, which keeps unassigned work in the total.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Optional

from sqlalchemy import String, and_, case, cast, func, or_
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.api_usage import (
    exclude_customer_overhead_condition,
    gateway_action_condition,
)

SpendDimension = Literal["person", "agent", "flow", "model"]

#: Cost sources that carry a provider's own charge rather than our estimate.
ACTUAL_COST_SOURCES = ("provider", "reconciled", "imported")


def _naive(value: datetime) -> datetime:
    """Return ``value`` as naive UTC, the storage form of usage timestamps."""
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _key_and_label(dimension: SpendDimension) -> tuple[Any, Any, list[Any]]:
    """Return the group key, its label expression and outer joins."""
    usage = models.ApiUsage
    if dimension == "person":
        user = models.User
        return (
            cast(usage.user_id, String),
            func.max(func.coalesce(user.full_name, user.username)),
            [(user, user.id == usage.user_id)],
        )
    if dimension == "agent":
        return (
            usage.runtime_principal_id,
            func.max(usage.runtime_principal_name),
            [],
        )
    if dimension == "flow":
        flow = models.Flow
        return (
            cast(usage.flow_id, String),
            func.max(flow.name),
            [(flow, flow.id == usage.flow_id)],
        )
    alias = func.coalesce(usage.model_alias, "unknown")
    return alias, func.max(alias), []


def spend_groups(
    db: Session,
    *,
    account_id: str,
    dimension: SpendDimension,
    start: datetime,
    end: datetime,
    prior_start: datetime,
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

    Returns:
        One dict per group with usage in the selected window: ``key`` (None
        for unassigned), ``label``, ``amount`` (priced sum), ``requests``,
        ``unpriced``, ``free``, ``actual``, ``prior_amount``,
        ``prior_requests`` and ``prior_unpriced``.
    """
    usage = models.ApiUsage
    start, end, prior_start = _naive(start), _naive(end), _naive(prior_start)
    key, label, joins = _key_and_label(dimension)
    current = and_(usage.timestamp >= start, usage.timestamp < end)
    prior = and_(usage.timestamp >= prior_start, usage.timestamp < start)
    unpriced = and_(usage.estimated_cost.is_(None), usage.total_tokens > 0)
    query = db.query(
        key.label("key"),
        label.label("label"),
        func.sum(usage.estimated_cost).filter(current).label("amount"),
        func.count(usage.id).filter(current).label("requests"),
        func.count(usage.id).filter(and_(current, unpriced)).label("unpriced"),
        func.count(usage.id)
        .filter(and_(current, usage.estimated_cost == 0))
        .label("free"),
        func.count(usage.id)
        .filter(and_(current, usage.cost_source.in_(ACTUAL_COST_SOURCES)))
        .label("actual"),
        func.sum(usage.estimated_cost).filter(prior).label("prior_amount"),
        func.count(usage.id).filter(prior).label("prior_requests"),
        func.count(usage.id).filter(and_(prior, unpriced)).label("prior_unpriced"),
    )
    for target, condition in joins:
        query = query.outerjoin(target, condition)
    rows = (
        query.filter(
            gateway_action_condition(),
            usage.account_id == account_id,
            exclude_customer_overhead_condition(),
            usage.timestamp >= prior_start,
            usage.timestamp < end,
        )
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
            "actual": int(row.actual or 0),
            "prior_amount": (
                float(row.prior_amount) if row.prior_amount is not None else None
            ),
            "prior_requests": int(row.prior_requests or 0),
            "prior_unpriced": int(row.prior_unpriced or 0),
        }
        for row in rows
    ]


def _group_condition(dimension: SpendDimension, key: Optional[str]) -> Any:
    """Return the WHERE clause selecting one group, or its unassigned rows."""
    usage = models.ApiUsage
    if dimension == "person":
        column: Any = usage.user_id
    elif dimension == "agent":
        column = usage.runtime_principal_id
    elif dimension == "flow":
        column = usage.flow_id
    else:
        # The model key is ``coalesce(model_alias, 'unknown')``.
        if key is None or key == "unknown":
            return or_(usage.model_alias.is_(None), usage.model_alias == "unknown")
        return usage.model_alias == key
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

    Returns:
        The page of units and the number of units in the group.
    """
    usage = models.ApiUsage
    flow = models.Flow
    run = cast(usage.flow_execution_id, String)
    session = cast(usage.runtime_session_id, String)
    unit = case(
        (usage.flow_execution_id.isnot(None), func.concat("run:", run)),
        (usage.runtime_session_id.isnot(None), func.concat("session:", session)),
        else_=func.concat("request:", cast(usage.id, String)),
    )
    unpriced = and_(usage.estimated_cost.is_(None), usage.total_tokens > 0)
    base = (
        db.query(
            unit.label("unit"),
            func.max(run).label("run_id"),
            func.max(session).label("session_id"),
            func.max(cast(usage.flow_id, String)).label("flow_id"),
            func.max(flow.name).label("flow_name"),
            func.sum(usage.estimated_cost).label("amount"),
            func.count(usage.id).label("requests"),
            func.count(usage.id).filter(unpriced).label("unpriced"),
            func.count(usage.id).filter(usage.is_retry.is_(True)).label("retries"),
            func.max(usage.timestamp).label("last_at"),
        )
        .outerjoin(flow, flow.id == usage.flow_id)
        .filter(
            gateway_action_condition(),
            usage.account_id == account_id,
            exclude_customer_overhead_condition(),
            usage.timestamp >= _naive(start),
            usage.timestamp < _naive(end),
            _group_condition(dimension, key),
        )
        .group_by(unit)
    )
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
        ``{"YYYY-MM-DD": {"amount": float, "requests": int, "unpriced": int}}``
        for days with usage.
    """
    usage = models.ApiUsage
    day = func.date_trunc("day", usage.timestamp)
    unpriced = and_(usage.estimated_cost.is_(None), usage.total_tokens > 0)
    rows = (
        db.query(
            day.label("day"),
            func.coalesce(func.sum(usage.estimated_cost), 0.0).label("amount"),
            func.count(usage.id).label("requests"),
            func.count(usage.id).filter(unpriced).label("unpriced"),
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
        }
        for row in rows
    }


def unpriced_models(
    db: Session, *, account_id: str, start: datetime, end: datetime, limit: int = 20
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
    alias = func.coalesce(usage.model_alias, "unknown")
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
            usage.estimated_cost.is_(None),
            usage.total_tokens > 0,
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
    unpriced = and_(usage.estimated_cost.is_(None), usage.total_tokens > 0)
    row = (
        db.query(
            func.count(usage.id).label("requests"),
            func.count(usage.id).filter(usage.status_code >= 400).label("failed"),
            func.count(usage.id).filter(usage.status_code == 429).label("limited"),
            func.count(usage.id).filter(unpriced).label("unpriced"),
            func.count(func.distinct(func.coalesce(usage.model_alias, "unknown")))
            .filter(unpriced)
            .label("unpriced_models"),
            func.count(usage.id).filter(usage.estimated_cost > 0).label("priced"),
            func.count(usage.id)
            .filter(usage.cost_source.in_(ACTUAL_COST_SOURCES))
            .label("actual"),
            func.count(usage.id).filter(usage.estimated_cost == 0).label("free"),
        )
        .filter(
            gateway_action_condition(),
            usage.account_id == account_id,
            exclude_customer_overhead_condition(),
            usage.timestamp >= _naive(start),
            usage.timestamp < _naive(end),
        )
        .one()
    )
    return {
        "requests": int(row.requests or 0),
        "failed": int(row.failed or 0),
        "rate_limited": int(row.limited or 0),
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
