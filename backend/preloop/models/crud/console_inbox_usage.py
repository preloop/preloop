"""Usage facts behind two Inbox questions: $0 models and failed requests.

Both reads start from a covering partial index over one week. Anything that
needs the full receipt (who called, a recorded refusal) reads a bounded
number of the newest receipts by id, and says how many it read.
"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Iterable
from uuid import UUID

from sqlalchemy import Text, cast, func, select, tuple_
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.orm import Session, lazyload, load_only

from preloop.models.crud.model_alias import usage_alias
from preloop.models import models

if TYPE_CHECKING:
    from preloop.models.crud.console_inbox import InboxAccess, InboxEntry
    from preloop.models.crud.console_inbox_notices import InboxCoverage

WINDOW = timedelta(days=7)
SOURCE_LIMIT = 500
#: Classic asks once for the whole set; the console asks once per model.
ZERO_PRICE_ID = "pricing:zero-priced"
#: ``attention_dismissal.item_id`` length.
ITEM_ID_LIMIT = 255
#: Different errors listed per model, newest first.
GROUPS_PER_MODEL = 5
#: Newest receipts read per group to name callers and recorded refusals.
GROUP_SAMPLE = 50
CALLERS_PER_GROUP = 3
#: An outage with nothing newer is over, and nobody can act on it.
OUTAGE_WINDOW = timedelta(hours=24)
PASSING_CAUSES = ("provider_down", "rate_limited", "sign_in_renewing")

_CAUSES = {
    "budget_exceeded": "budget",
    "hosted_credit_reserved": "rate_limited",
    "kill_switch": "stopped",
    "network": "provider_down",
    "upstream_overloaded": "provider_down",
    "upstream_disconnect": "provider_down",
    "upstream_rate_limited": "rate_limited",
    "upstream_quota_exhausted": "quota",
    "upstream_auth": "credential",
    "claude_subscription_reconnect_required": "sign_in",
    "subscription_reconnect_required": "sign_in",
    "subscription_login_renewing": "sign_in_renewing",
    "upstream_policy_refusal": "content",
}


def _iso(value: datetime) -> str:
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _bounded(rows: Any, coverage: InboxCoverage | None) -> Any:
    if coverage is not None and len(rows) > SOURCE_LIMIT:
        coverage.partial = True
    return rows[:SOURCE_LIMIT]


# -- $0 requests -----------------------------------------------------------


def zero_price_item_id(alias: str) -> str:
    """Return the id one model's $0 answer is stored under."""
    item_id = f"{ZERO_PRICE_ID}:{alias}"
    if len(item_id) <= ITEM_ID_LIMIT:
        return item_id
    return f"{ZERO_PRICE_ID}:sha256-{hashlib.sha256(alias.encode()).hexdigest()}"


def zero_price_fingerprint(alias: str) -> str:
    """The answer is about the model, so more $0 requests do not reopen it."""
    return f"zero:{alias}"


def accepted_in_classic(fingerprint: str) -> set[str]:
    """Models named by one Classic answer, which covers a set at once."""
    return set(fingerprint.removeprefix("zero:").split(","))


def answered_models(item_id: str, fingerprint: str) -> list[str]:
    """Models one Classic answer covers. Empty for every other dismissal."""
    if item_id != ZERO_PRICE_ID or not fingerprint.startswith("zero:"):
        return []
    return sorted(accepted_in_classic(fingerprint) - {""})


def zero_price_entries(
    db: Session,
    user: models.User,
    access: InboxAccess,
    now: datetime,
    coverage: InboxCoverage | None = None,
) -> list[InboxEntry]:
    """Ask once per model whether requests recorded at $0 are really free.

    Args:
        db: Database session.
        user: The person asked.
        access: Their rights per source. The question is only for someone
            who can answer it: accept the zero, or set a price.
        now: Request clock.
        coverage: Marked partial when more models exist than are read.

    Returns:
        One ``limits`` row per model with $0 requests this week.
    """
    if not access.view_cost or not (access.manage_agents or access.manage_budgets):
        return []
    from preloop.models.crud.api_usage import (
        exclude_customer_overhead_condition,
        gateway_action_condition,
        zero_price_alert_condition,
    )
    from preloop.models.crud.console_inbox import PRIORITY, InboxEntry
    from preloop.services.price_gap_access import (
        model_access,
        price_overrides_available,
    )

    usage = models.ApiUsage
    alias: Any = func.coalesce(usage_alias(db, user.account_id), usage.provider_name)
    rows = _bounded(
        db.execute(
            select(
                alias,
                func.count(),
                func.min(usage.timestamp),
                func.max(usage.timestamp),
                func.array_agg(func.distinct(usage.provider_name)),
                func.array_agg(func.distinct(usage.ai_model_id)),
            )
            .where(
                gateway_action_condition(),
                exclude_customer_overhead_condition(),
                zero_price_alert_condition(),
                usage.account_id == user.account_id,
                usage.timestamp >= (now - WINDOW).replace(tzinfo=None),
                alias.is_not(None),
            )
            .group_by(alias)
            .order_by(func.count().desc(), alias)
            .limit(SOURCE_LIMIT + 1)
        ).all(),
        coverage,
    )
    if not rows:
        return []
    seen = model_access(db, user)
    wanted = {uid for row in rows for uid in row[5] if uid is not None}
    editable = {
        model.id: model
        for model in db.scalars(
            select(models.AIModel).where(
                models.AIModel.account_id == user.account_id,
                models.AIModel.id.in_(wanted),
            )
        )
        if seen.editable(model)
    }
    overrides = access.manage_budgets and price_overrides_available(db, user)
    entries = []
    for name, count, first, last, providers, model_ids in rows:
        named = sorted(p for p in providers if p)
        own = [editable[uid] for uid in model_ids if uid in editable]
        target = own[0] if len(own) == 1 and len(model_ids) == 1 else None
        times = "1 request" if count == 1 else f"{count:,} requests"
        entries.append(
            InboxEntry(
                id=zero_price_item_id(name),
                kind="limits",
                priority=PRIORITY["limits"],
                deadline=None,
                requested=_aware(first),
                latest=_aware(last),
                count=int(count),
                revision=f"{count}:{_iso(last)}",
                eligible=True,
                title=f"{name} is recorded at $0",
                detail=f"{times} in the last 7 days",
                evidence={
                    "source": "zero_price",
                    "model": name,
                    "requests": int(count),
                    "providers": named,
                    "ai_model_id": str(target.id) if target else None,
                    "first_at": _iso(first),
                    "newest_at": _iso(last),
                    "can_accept": access.manage_agents,
                    "can_set_price": overrides,
                },
                fingerprint=zero_price_fingerprint(name),
            )
        )
    return entries


# -- Failed requests -------------------------------------------------------


def _cause(status: int, error_class: str | None, receipts: list[Any]) -> str:
    """State a cause only when every receipt read records it."""
    from preloop.services.model_allowlist import is_model_not_allowed_detail
    from preloop.services.run_limits import (
        LIMIT_BUDGET,
        LIMIT_UNKNOWN,
        limit_of_message,
    )

    if error_class == "budget_exceeded" and receipts:
        # The same class covers a run's turns, tokens and dollars.
        limits = {limit_of_message(row.detail) for row in receipts}
        if len(limits) > 1:
            return LIMIT_UNKNOWN
        found = limits.pop()
        return "budget" if found == LIMIT_BUDGET else found
    if error_class in _CAUSES:
        return _CAUSES[error_class]
    if error_class == "upstream_error":
        return "provider_down" if status >= 500 else "refused"
    if error_class or not receipts:
        return "refused"
    if all(
        row.denial_reason or is_model_not_allowed_detail(row.detail) for row in receipts
    ):
        return "model_not_allowed"
    if all(row.budget_denied == "true" for row in receipts):
        return LIMIT_UNKNOWN
    return "refused"


def visible_agents(
    db: Session, user: models.User, keys: set[tuple[str, str]]
) -> dict[tuple[str, str], tuple[str, str]]:
    """Resolve principals to agents this person may open."""
    from preloop.plugins import account_hooks
    from preloop.services.member_scope import own_work_user_id

    agent = models.ManagedAgent
    ids = []
    for kind, value in keys:
        if kind == "managed_agent":
            try:
                ids.append(UUID(value))
            except ValueError:
                continue
    query = (
        select(agent)
        .options(
            lazyload("*"),
            load_only(
                agent.id,
                agent.account_id,
                agent.owner_user_id,
                agent.display_name,
                agent.session_source_type,
                agent.session_source_id,
            ),
        )
        .where(
            agent.account_id == user.account_id,
            agent.id.in_(ids)
            | tuple_(agent.session_source_type, agent.session_source_id).in_(keys),
        )
    )
    owner = own_work_user_id(db, user)
    if owner is not None:
        query = query.where(agent.owner_user_id == owner)
    found = {}
    for row in account_hooks.filter_viewable(
        db, user, account_hooks.VISIBLE_MANAGED_AGENT, list(db.scalars(query))
    ):
        name = (str(row.id), row.display_name)
        found[("managed_agent", str(row.id))] = name
        found[(row.session_source_type, row.session_source_id)] = name
    return found


def visible_flows(db: Session, user: models.User, ids: set[UUID]) -> dict[UUID, str]:
    """Name the flows this person may open."""
    from preloop.plugins import account_hooks
    from preloop.services.member_scope import own_work_user_id

    flow = models.Flow
    query = (
        select(flow)
        .options(lazyload("*"))
        .where(flow.account_id == user.account_id, flow.id.in_(ids))
    )
    owner = own_work_user_id(db, user)
    if owner is not None:
        query = query.where(flow.created_by_user_id == owner)
    return {
        row.id: row.name
        for row in account_hooks.filter_viewable(
            db, user, account_hooks.VISIBLE_FLOW, list(db.scalars(query))
        )
    }


def failure_groups(
    db: Session, user: models.User, access: InboxAccess, now: datetime
) -> dict[str, list[dict[str, Any]]]:
    """Group a week of failed requests by model and identical error.

    A request its caller cancelled is not a failure and is left out.

    Args:
        db: Database session.
        user: The person asking.
        access: Their rights; callers are named only when visible to them.
        now: Request clock.

    Returns:
        Every group per model, newest first. ``count`` is complete, while
        ``callers`` and ``cause`` come from the newest ``sampled`` receipts.
    """
    from preloop.models.crud.api_usage import failed_request_condition

    usage = models.ApiUsage
    model: Any = func.coalesce(usage_alias(db, user.account_id), usage.provider_name)
    identity = (model, usage.status_code, usage.error_class, usage.provider_name)
    ranked = (
        select(
            model.label("model"),
            usage.status_code,
            usage.error_class,
            usage.provider_name,
            usage.ai_model_id,
            usage.timestamp,
            usage.id,
            func.row_number()
            .over(
                partition_by=identity,
                order_by=(usage.timestamp.desc(), usage.id.desc()),
            )
            .label("position"),
        )
        .where(
            usage.account_id == user.account_id,
            usage.timestamp >= (now - WINDOW).replace(tzinfo=None),
            failed_request_condition(),
            model.is_not(None),
        )
        .subquery()
    ).c
    # The filter keeps each array at the sample, however large its group is.
    rows = db.execute(
        select(
            ranked.model,
            ranked.status_code,
            ranked.error_class,
            ranked.provider_name,
            func.count().label("count"),
            func.min(ranked.timestamp).label("first"),
            func.max(ranked.timestamp).label("last"),
            func.max(cast(ranked.ai_model_id, Text)).label("ai_model_id"),
            func.array_agg(aggregate_order_by(ranked.id, ranked.position))
            .filter(ranked.position <= GROUP_SAMPLE)
            .label("sample"),
        )
        .group_by(
            ranked.model,
            ranked.status_code,
            ranked.error_class,
            ranked.provider_name,
        )
        .order_by(func.max(ranked.timestamp).desc(), ranked.model, ranked.status_code)
    ).all()
    per_model: dict[str, list[Any]] = defaultdict(list)
    for row in rows:
        per_model[row.model].append(row)
    shown = [row for group in per_model.values() for row in group[:GROUPS_PER_MODEL]]
    receipts = receipts_of(db, {uid for row in shown for uid in row.sample})
    named = callers_of(db, user, access, receipts.values())
    result: dict[str, list[dict[str, Any]]] = {}
    for key, group in per_model.items():
        result[key] = []
        for index, row in enumerate(group):
            read = (
                [receipts[uid] for uid in row.sample if uid in receipts]
                if index < GROUPS_PER_MODEL
                else []
            )
            result[key].append(
                {
                    "at": _iso(row.last),
                    "first_at": _iso(row.first),
                    "count": int(row.count),
                    "provider": row.provider_name,
                    "ai_model_id": row.ai_model_id,
                    **describe_group(row.status_code, row.error_class, read, named),
                }
            )
    return result


def describe_group(
    status: int, error_class: str | None, read: list[Any], named: Any
) -> dict[str, Any]:
    """State the cause and the callers the receipts read for one error record.

    Args:
        status: HTTP status of the group.
        error_class: The gateway's own classification, when it made one.
        read: Newest receipts of the group, from ``receipts_of``.
        named: The lookup from ``callers_of``.

    Returns:
        Status, class, cause, the number of receipts read and the callers.
    """
    calls = Counter(caller for item in read if (caller := named(item)) is not None)
    return {
        "status_code": status,
        "error_class": error_class,
        "cause": _cause(status, error_class, read),
        "sampled": len(read),
        "callers": [
            {"type": kind, "id": uid, "name": name, "count": count}
            for (kind, uid, name), count in calls.most_common(CALLERS_PER_GROUP)
        ],
    }


def receipts_of(db: Session, ids: set[UUID]) -> dict[UUID, Any]:
    """Read the bounded samples by id, without prompts or answers."""
    if not ids:
        return {}
    usage = models.ApiUsage
    return {
        row.id: row
        for row in db.execute(
            select(
                usage.id,
                usage.flow_id,
                usage.runtime_principal_type,
                usage.runtime_principal_id,
                usage.meta_data["error_detail"].astext.label("detail"),
                usage.meta_data["budget_denied"].astext.label("budget_denied"),
                usage.meta_data["denial_reason"].astext.label("denial_reason"),
            ).where(usage.id.in_(ids))
        )
    }


def callers_of(
    db: Session, user: models.User, access: InboxAccess, receipts: Iterable[Any]
) -> Any:
    """Return a lookup from a receipt to the caller this person may see."""
    rows = list(receipts)
    flow_ids = {row.flow_id for row in rows if row.flow_id}
    keys = {
        (row.runtime_principal_type, row.runtime_principal_id)
        for row in rows
        if row.runtime_principal_type and row.runtime_principal_id
    }
    flows = visible_flows(db, user, flow_ids) if access.view_flows and flow_ids else {}
    agents = visible_agents(db, user, keys) if access.view_agents and keys else {}

    def caller(row: Any) -> tuple[str, str, str] | None:
        if row.flow_id:
            name = flows.get(row.flow_id)
            return ("flow", str(row.flow_id), name) if name else None
        found = agents.get((row.runtime_principal_type, row.runtime_principal_id))
        return ("agent", *found) if found else None

    return caller


def has_ended(cause: str, at: datetime, now: datetime) -> bool:
    """Whether this was a provider's own trouble and nothing newer followed."""
    return cause in PASSING_CAUSES and now - at > OUTAGE_WINDOW


def is_over(groups: list[dict[str, Any]], now: datetime) -> bool:
    """Whether every failure of a model has ended, so nobody can act on it."""
    return all(
        has_ended(group["cause"], datetime.fromisoformat(group["at"]), now)
        for group in groups
    )


__all__ = [
    "GROUPS_PER_MODEL",
    "ZERO_PRICE_ID",
    "accepted_in_classic",
    "answered_models",
    "callers_of",
    "describe_group",
    "failure_groups",
    "has_ended",
    "is_over",
    "receipts_of",
    "visible_agents",
    "visible_flows",
    "zero_price_entries",
    "zero_price_fingerprint",
    "zero_price_item_id",
]
