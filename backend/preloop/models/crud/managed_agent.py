"""CRUD operations for durable managed-agent registry entries."""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple, Optional, Sequence
from uuid import UUID, uuid4

from sqlalchemy import (
    DateTime,
    Float,
    String,
    and_,
    any_,
    bindparam,
    case,
    cast,
    column,
    func,
    literal_column,
    or_,
    select,
    text,
    true,
    tuple_,
    values,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, JSONPATH
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models.crud.identifiers import parse_id
from preloop.models.crud.model_alias import usage_alias
from preloop.models.crud.member_display import member_label, members_called
from preloop.models import models
from preloop.models.gateway_usage import (
    AGENT_GATEWAY_INDEX_PREDICATE,
    GATEWAY_USAGE_PURPOSES,
)
from preloop.utils.agent_kind import normalize_agent_kind
from preloop.utils.agent_name import short_hostname

from .agent_usage_unpriced import unpriced_counter_available
from .api_usage import (
    EMPTY_CACHE_SPLIT,
    cache_split_columns,
    cache_split_from_row,
    exclude_customer_overhead_condition,
    gateway_action_condition,
    internal_purpose_condition,
    missing_price_condition,
    unpriced_execution_condition,
    untrusted_price_condition,
    zero_price_alert_condition,
)
from .base import CRUDBase
from .name_search import NameSearch
from .untrusted_prices import untrusted_costs

ApiUsage = models.ApiUsage
ManagedAgent = models.ManagedAgent
RuntimeSession = models.RuntimeSession
User = models.User

MANAGED_AGENT_ACTIVE_WINDOW = timedelta(minutes=10)
MANAGED_AGENT_RECENT_WINDOW = timedelta(hours=24)

# The only lifecycle states the system understands. ``get_by_source`` ranks
# these explicitly and the auth paths branch on them, so writing anything else
# would silently change how an agent resolves and authenticates.
MANAGED_AGENT_LIFECYCLE_STATES = frozenset({"active", "suspended", "decommissioned"})


def normalize_managed_agent_kind(
    session_source_type: Optional[str], *, agent_kind: Optional[str] = None
) -> str:
    """Normalize one durable agent kind for a managed agent.

    ``agent_kind`` records *which product* the agent is (``cursor``), while
    ``session_source_type`` records *how it connects* (``desktop_agent``). For
    most agents the two coincide, but several products (Cursor, Windsurf, VS
    Code, Antigravity, Devin) share the generic ``desktop_agent`` transport, so
    an explicit kind wins when supplied.

    The two are deliberately decoupled: the source type is part of the v2
    principal-id fingerprint, so changing it for existing agents would
    invalidate their identity. See ``#123``.

    Args:
        session_source_type: Transport-level source type for the agent.
        agent_kind: Optional explicit product kind supplied by the caller.

    Returns:
        The normalized durable agent kind.
    """
    explicit = normalize_agent_kind(agent_kind)
    if explicit:
        return explicit
    return normalize_agent_kind(session_source_type) or "external_agent"


def should_refine_agent_kind(
    stored_kind: Optional[str],
    *,
    session_source_type: Optional[str],
    agent_kind: Optional[str],
) -> bool:
    """Decide whether a re-enrollment may overwrite the stored agent kind.

    Refine the kind, never regress it. A client that supplies an explicit
    kind always wins: it knows which product it is. A client that supplies
    none (an older CLI, or one that cannot tell Cursor from Windsurf) may
    only fill in a kind that is still empty or still the generic transport
    value, because otherwise every re-enrollment from that client would
    reset a known ``cursor`` back to ``desktop_agent``.

    Args:
        stored_kind: Kind currently recorded on the agent row.
        session_source_type: Transport-level source type for this enrollment.
        agent_kind: Explicit product kind supplied by the client, if any.

    Returns:
        True when the caller should write the refined kind.
    """
    if agent_kind:
        return True
    transport_kind = normalize_managed_agent_kind(session_source_type)
    return (stored_kind or "") in ("", transport_kind)


def _utc_now() -> datetime:
    """Return the current UTC time as a timezone-aware timestamp."""
    return datetime.now(UTC)


def _coerce_utc(timestamp: Optional[datetime]) -> Optional[datetime]:
    """Normalize stored timestamps so freshness checks can compare safely."""
    if timestamp is None:
        return None
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(UTC)


def _later(*moments: Optional[datetime]) -> Optional[datetime]:
    """Return the latest of the given timestamps, ignoring missing ones."""
    present = [_coerce_utc(moment) for moment in moments if moment is not None]
    return max(present) if present else None


#: States more traffic cannot change: a lifecycle decision, an ended session,
#: or an agent already in the narrowest window.
_SETTLED_ACTIVITY = frozenset({"decommissioned", "suspended", "ended", "active_now"})


def agent_activity_status(
    *,
    lifecycle_state: str,
    ended_at: Optional[datetime],
    last_activity_at: Optional[datetime],
    last_request_at: Optional[datetime],
    has_traffic: bool,
    now: datetime,
) -> str:
    """Return the activity state every page shows for one agent.

    "Active now" means traffic recency, never registration recency:
    ``last_seen_at`` is stamped by CLI enrollment and heartbeats, and
    ``last_activity_at`` at session-token mint, so counting them alone made a
    freshly onboarded agent with zero requests render as active. An agent
    without traffic is idle; once traffic exists, later session activity keeps
    it fresh.

    Args:
        lifecycle_state: The agent's lifecycle state.
        ended_at: When the session the agent is bound to ended.
        last_activity_at: Last activity of the bound session.
        last_request_at: Last model or tool request in any session the agent
            owns: a per-run session keeps it fresh while the bound one is quiet.
        has_traffic: Whether the agent ever made a request.
        now: Current time, timezone-aware.

    Returns:
        ``decommissioned``, ``suspended``, ``ended``, ``active_now``,
        ``recently_active`` or ``idle``.
    """
    if lifecycle_state in ("decommissioned", "suspended"):
        return lifecycle_state
    if ended_at is not None:
        return "ended"
    latest = _later(last_activity_at, last_request_at) if has_traffic else None
    if latest is None:
        return "idle"
    if now - latest <= MANAGED_AGENT_ACTIVE_WINDOW:
        return "active_now"
    if now - latest <= MANAGED_AGENT_RECENT_WINDOW:
        return "recently_active"
    return "idle"


def _agent_traffic_condition() -> Any:
    """Return a filter that keeps the agent's own gateway calls.

    Preloop's own calls (session summaries, titles, governance reviews) are
    recorded under the agent's principal and session but run on whatever model
    Preloop uses for them, usually the account's built-in model. They are not
    the model the agent uses, so they never decide its "latest model".

    Returns:
        A NULL-safe SQLAlchemy boolean expression.
    """
    purpose = ApiUsage.meta_data["purpose"].astext
    return or_(purpose.is_(None), purpose.notin_(sorted(GATEWAY_USAGE_PURPOSES)))


def _own_call_columns(alias: Any) -> list[Any]:
    """Columns of an agent's newest own call, as the model readers use them."""
    return [
        ApiUsage.id.label("own_call_id"),
        ApiUsage.timestamp.label("own_call_at"),
        alias.label("own_model_alias"),
        ApiUsage.provider_name.label("own_provider_name"),
    ]


def _own_call_lateral(
    db: Session,
    *,
    account_id: str,
    principal_type: Any,
    principal_id: Any,
    window: list[Any],
) -> Any:
    """LATERAL probe for one principal's newest own (non-internal) call."""
    return (
        select(*_own_call_columns(usage_alias(db, account_id)))
        .where(
            ApiUsage.account_id == account_id,
            gateway_action_condition(),
            ApiUsage.runtime_principal_type == principal_type,
            ApiUsage.runtime_principal_id == principal_id,
            _agent_traffic_condition(),
            *window,
        )
        .order_by(ApiUsage.timestamp.desc(), ApiUsage.id.desc())
        .limit(1)
        .lateral("principal_latest_own_call")
    )


def _latest_agent_models(
    db: Session,
    *,
    account_id: str,
    principals: Sequence[tuple[str, str]],
    ownership: _AgentSessionOwnership,
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    principal_rows: Optional[dict[tuple[str, str], Any]] = None,
) -> dict[tuple[str, str], tuple[Optional[str], Optional[str]]]:
    """Return the model of each agent's newest own call, in two statements.

    One rule for every read: the newest call the agent made itself, under its
    principal or in a session it owns, whichever is newer. Probe each base
    principal once, then rank all owned sessions together by owner.

    Args:
        db: Active database session.
        account_id: Account that owns the usage.
        principals: ``(runtime_principal_type, runtime_principal_id)`` pairs.
        ownership: Sessions owned by each principal.
        start_date: Optional inclusive lower bound.
        end_date: Optional inclusive upper bound.
        principal_rows: Each principal's newest own call when the caller
            already read it in its own statement (see
            :func:`_own_call_lateral`); the principal probe is then skipped.

    Returns:
        ``(model_alias, provider_name)`` per principal that made a call.
    """
    unique = list(dict.fromkeys(principals))
    if not unique:
        return {}
    window = []
    if start_date:
        window.append(ApiUsage.timestamp >= start_date)
    if end_date:
        window.append(ApiUsage.timestamp <= end_date)
    newest: dict[tuple[str, str], tuple[Any, Any, int, Any, Any]] = {}

    def offer(key: tuple[str, str], row: Any, rank: int) -> None:
        if row is None or row.own_call_at is None:
            return
        candidate = (
            row.own_call_at,
            rank,
            row.own_call_id,
            row.own_model_alias,
            row.own_provider_name,
        )
        current = newest.get(key)
        # Newer wins; on a tie the principal's own row (rank 0) wins.
        if current is None or (candidate[0], -candidate[1], str(candidate[2])) > (
            current[0],
            -current[1],
            str(current[2]),
        ):
            newest[key] = candidate

    if principal_rows is None:
        listed = values(
            column("principal_type", String),
            column("principal_id", String),
            name="model_principals",
        ).data(unique)
        own_call = _own_call_lateral(
            db,
            account_id=account_id,
            principal_type=listed.c.principal_type,
            principal_id=listed.c.principal_id,
            window=window,
        )
        principal_rows = {
            (row.principal_type, row.principal_id): row
            for row in db.execute(
                select(
                    listed.c.principal_type, listed.c.principal_id, own_call
                ).select_from(listed.join(own_call, true()))
            )
        }
    for key, row in principal_rows.items():
        offer(key, row, 0)

    wanted = set(unique)
    owned_pairs = [
        (session_id, principal[0], principal[1])
        for principal, session_ids in ownership.sessions_by_principal.items()
        if principal in wanted
        for session_id in session_ids
    ]
    if owned_pairs:
        # A missing principal winner must not open the entire account's
        # history for every other owner. Keep its bound with each session.
        owned = _owned_sessions_from(
            owned_pairs,
            ("owned_session_id", "owner_type", "owner_id"),
            "model_owned_sessions",
            cutoffs=[
                newest[(kind, key)][0] if (kind, key) in newest else None
                for _, kind, key in owned_pairs
            ],
        )
        owner = (owned.c.owner_type, owned.c.owner_id)
        # OFFSET 0 separates the account/session/timestamp range scan from
        # the outer limit. Keep the published partial-index predicate here
        # and defer the current JSON purpose check until after base-principal
        # exclusions. Ties at the cutoff still lose to the principal in offer.
        scope = (
            select(*_own_call_columns(usage_alias(db, account_id)), ApiUsage.meta_data)
            .where(
                ApiUsage.runtime_session_id == owned.c.owned_session_id,
                ApiUsage.timestamp
                >= func.coalesce(
                    owned.c.cutoff, literal_column("'-infinity'::timestamp")
                ),
                *_session_usage_filter(
                    account_id=account_id,
                    known_principals=ownership.known_principals,
                    start_date=start_date,
                    end_date=end_date,
                ),
                text(AGENT_GATEWAY_INDEX_PREDICATE),
            )
            .order_by(ApiUsage.timestamp.desc())
            .offset(literal_column("0"))
            .correlate(owned)
            .subquery("bounded_usage")
        )
        # The session index orders by time only. Keep all ties so the
        # final owner ranking can break them by request id.
        latest = (
            select(
                scope.c.own_call_id,
                scope.c.own_call_at,
                scope.c.own_model_alias,
                scope.c.own_provider_name,
            )
            .where(
                func.coalesce(scope.c.meta_data["purpose"].astext, "").notin_(
                    sorted(GATEWAY_USAGE_PURPOSES)
                )
            )
            .order_by(scope.c.own_call_at.desc())
            .fetch(1, with_ties=True)
            .lateral("session_candidate")
        )
        session_latest = (
            select(*owner, latest)
            .select_from(owned.join(latest, true()))
            .distinct(*owner)
            .order_by(*owner, latest.c.own_call_at.desc(), latest.c.own_call_id.desc())
        )
        for row in db.execute(session_latest):
            offer((row.owner_type, row.owner_id), row, 1)
    return {key: (value[3], value[4]) for key, value in newest.items()}


def _apply_latest_agent_models(
    results: dict[tuple[str, str], dict[str, Any]],
    models_by_principal: dict[tuple[str, str], tuple[Optional[str], Optional[str]]],
    principals: Sequence[tuple[str, str]],
) -> None:
    """Write each principal's own latest model into its aggregate."""
    for principal in principals:
        alias, provider = models_by_principal.get(principal, (None, None))
        results[principal]["latest_model_alias"] = alias
        results[principal]["latest_provider_name"] = provider


def _latest_gateway_usage_for_runtime_session(
    db: Session, *, account_id: str, runtime_session_id: Any
):
    """Return the latest gateway usage row for one runtime session."""
    if runtime_session_id is None:
        return None
    return (
        db.query(
            usage_alias(db, account_id).label("latest_model_alias"),
            ApiUsage.provider_name.label("latest_provider_name"),
            ApiUsage.timestamp.label("last_request_at"),
        )
        .filter(
            ApiUsage.account_id == account_id,
            ApiUsage.action_type == "model_gateway",
            ApiUsage.runtime_session_id == runtime_session_id,
        )
        .order_by(ApiUsage.timestamp.desc(), ApiUsage.id.desc())
        .first()
    )


def _latest_gateway_usage_for_principal(
    db: Session,
    *,
    account_id: str,
    principal_type: str,
    principal_id: str,
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
):
    """Return the latest gateway usage row for one durable agent principal."""
    q = db.query(
        _agent_traffic_condition().label("own_call"),
        usage_alias(db, account_id).label("latest_model_alias"),
        ApiUsage.provider_name.label("latest_provider_name"),
        ApiUsage.timestamp.label("last_request_at"),
    ).filter(
        ApiUsage.account_id == account_id,
        gateway_action_condition(),
        ApiUsage.runtime_principal_type == principal_type,
        ApiUsage.runtime_principal_id == principal_id,
    )
    if start_date:
        q = q.filter(ApiUsage.timestamp >= start_date)
    if end_date:
        q = q.filter(ApiUsage.timestamp <= end_date)
    return q.order_by(ApiUsage.timestamp.desc(), ApiUsage.id.desc()).first()


# Gateway counters are maintained by database triggers. Keep tool traffic
# separate so it cannot change the last model, token count or gateway spend.
_MCP_USAGE = "mcp_tool_call"


def _mcp_usage(
    db: Session,
    account_id: str,
    agent_ids: Sequence[str],
    start_date: datetime | None = None,
    end_date: datetime | None = None,
) -> dict[str, Any]:
    """Batch tool traffic by authenticated agent, independent of model metering."""
    if not agent_ids:
        return {}
    if start_date is None and end_date is None:
        total = models.AgentUsageTotal
        rows = db.execute(
            select(
                total.principal_id,
                total.request_count.label("calls"),
                total.success_count.label("successful"),
                total.last_request_at.label("latest"),
            ).where(
                total.account_id == account_id,
                total.principal_type == _MCP_USAGE,
                total.principal_id.in_(agent_ids),
                total.session_id.is_(None),
            )
        )
        return {str(row.principal_id): row for row in rows}
    query = select(
        ApiUsage.runtime_principal_id,
        func.count().label("calls"),
        func.count().filter(ApiUsage.status_code == 200).label("successful"),
        func.max(ApiUsage.timestamp).label("latest"),
    ).where(
        ApiUsage.account_id == account_id,
        ApiUsage.runtime_principal_type == "managed_agent",
        ApiUsage.runtime_principal_id.in_(agent_ids),
        ApiUsage.action_type == _MCP_USAGE,
    )
    if start_date:
        query = query.where(ApiUsage.timestamp >= start_date)
    if end_date:
        query = query.where(ApiUsage.timestamp <= end_date)
    return {
        str(row.runtime_principal_id): row
        for row in db.execute(query.group_by(ApiUsage.runtime_principal_id))
    }


def _with_mcp_usage(aggregate: dict[str, Any], activity: Any) -> dict[str, Any]:
    """Keep cost, token counts and the most recent model strictly model-only."""
    if not activity:
        return aggregate
    return {
        **aggregate,
        "total_requests": aggregate["total_requests"] + activity.calls,
        "successful_requests": aggregate["successful_requests"] + activity.successful,
        "failed_requests": aggregate["failed_requests"]
        + activity.calls
        - activity.successful,
        "last_request_at": _later(aggregate["last_request_at"], activity.latest),
    }


def _empty_usage_aggregate() -> dict[str, Any]:
    """Return a zeroed principal usage aggregate."""
    return {
        "session_count": 0,
        "total_requests": 0,
        "successful_requests": 0,
        "failed_requests": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        **EMPTY_CACHE_SPLIT,
        "estimated_cost": 0.0,
        "unpriced_requests": 0,
        "latest_model_alias": None,
        "latest_provider_name": None,
        "last_request_at": None,
        "subscription_usage": None,
    }


#: Most native session ids kept per agent. A sidecar that owns more sessions
#: than this is unusual. Plugins report oldest first, so the last (newest)
#: entries are kept.
CONTROL_REACHABLE_SESSION_IDS_CAP = 50
_REACHABLE_SESSION_ID_MAX_LEN = 255


def normalize_reachable_session_ids(values: Sequence[Any]) -> list[str]:
    """Clean a plugin-reported list of reachable native session ids.

    Args:
        values: Raw list from the presence frame.

    Returns:
        Distinct non-blank string ids in their reported order, keeping the
        newest (last reported) ``CONTROL_REACHABLE_SESSION_IDS_CAP``.
    """
    cleaned: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, str):
            continue
        item = value.strip()
        if not item or len(item) > _REACHABLE_SESSION_ID_MAX_LEN or item in seen:
            continue
        seen.add(item)
        cleaned.append(item)
    return cleaned[-CONTROL_REACHABLE_SESSION_IDS_CAP:]


class _PageRow:
    """One listed agent: the page columns plus its model request count."""

    id: UUID
    session_source_type: str
    session_source_id: str
    request_count: int
    last_request_at: datetime | None

    def __init__(self, **values: Any) -> None:
        """Expose every column as an attribute, like the SQL row it replaces.

        Args:
            **values: Column values keyed by label.
        """
        self.__dict__.update(values)


def _usage_total_columns(*, index_only: bool = False) -> list[Any]:
    """Return the summed columns of one agent usage aggregate.

    Args:
        index_only: Count NULL-cost requests with tokens as
            ``null_cost_requests`` instead of ``unpriced_requests``. Every
            column then comes from ``ix_api_usage_principal_totals``, which
            does not carry ``cost_source``; the caller subtracts the
            subscription-covered part (see :func:`_covered_null_cost_column`).

    Returns:
        The labelled aggregate columns.
    """
    return [
        func.count(ApiUsage.id).label("request_count"),
        func.coalesce(
            func.sum(case((ApiUsage.status_code < 400, 1), else_=0)), 0
        ).label("success_count"),
        func.coalesce(
            func.sum(case((ApiUsage.status_code >= 400, 1), else_=0)), 0
        ).label("error_count"),
        func.coalesce(func.sum(ApiUsage.prompt_tokens), 0).label("prompt_tokens"),
        func.coalesce(func.sum(ApiUsage.completion_tokens), 0).label(
            "completion_tokens"
        ),
        func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("total_tokens"),
        func.coalesce(func.sum(ApiUsage.estimated_cost), 0.0).label("estimated_cost"),
        _null_cost_count_column() if index_only else _unpriced_count_column(),
        *cache_split_columns(),
    ]


def _null_cost_count_column() -> Any:
    """Count requests with tokens and no cost, whatever their cost source."""
    return func.coalesce(
        func.sum(
            case(
                (
                    and_(ApiUsage.estimated_cost.is_(None), ApiUsage.total_tokens > 0),
                    1,
                ),
                else_=0,
            )
        ),
        0,
    ).label("null_cost_requests")


def _covered_null_cost_column() -> Any:
    """Count subscription-covered requests with tokens and no cost.

    Read over ``cost_source = 'subscription'`` rows only, so that
    ``null_cost_requests`` minus this count is exactly
    :func:`unpriced_execution_condition`.
    """
    return func.count(ApiUsage.id).label("covered_null_cost")


def _unpriced_count_column() -> Any:
    """Count requests with billable tokens and no resolved price.

    The same rule as the usage totals' ``unpriced_requests``: a NULL cost on a
    call with tokens that subscription did not cover. ``SUM(estimated_cost)``
    skips these rows, so the sum alone cannot tell them from a real zero.
    """
    return func.coalesce(
        func.sum(case((unpriced_execution_condition(), 1), else_=0)), 0
    ).label("unpriced_requests")


def priced_cost(aggregate: dict[str, Any]) -> Optional[float]:
    """Return an aggregate's spend, or None when none of it is priced.

    A sum over only unpriced requests is not a zero: it is unknown. When some
    requests are priced and some are not, the sum of the priced ones is kept
    and ``unpriced_requests`` says how many are missing from it.

    Args:
        aggregate: One principal usage aggregate.

    Returns:
        The spend, or None when every counted request with tokens is unpriced,
        or when nothing is priced and coverage was not counted yet.
    """
    cost = float(aggregate.get("estimated_cost") or 0.0)
    unpriced = aggregate.get("unpriced_requests", 0)
    if cost == 0.0 and (
        (unpriced is None and int(aggregate.get("total_tokens") or 0) > 0)
        or (unpriced is not None and int(unpriced) > 0)
    ):
        # Nothing priced, and either some requests are unpriced or the stored
        # counters have not checked yet: unknown, not a confirmed zero.
        return None
    return cost


def _add_usage_totals(aggregate: dict[str, Any], row: Any) -> None:
    """Add one row of :func:`_usage_total_columns` sums into an aggregate."""
    aggregate["total_requests"] += int(row.request_count or 0)
    aggregate["successful_requests"] += int(row.success_count or 0)
    aggregate["failed_requests"] += int(row.error_count or 0)
    aggregate["prompt_tokens"] += int(row.prompt_tokens or 0)
    aggregate["completion_tokens"] += int(row.completion_tokens or 0)
    aggregate["total_tokens"] += int(row.total_tokens or 0)
    aggregate["estimated_cost"] += float(row.estimated_cost or 0.0)
    # None (not counted) is sticky: an unknown part makes the whole unknown.
    if aggregate.get("unpriced_requests", 0) is None or int(
        getattr(row, "unpriced_unknown", 0) or 0
    ):
        aggregate["unpriced_requests"] = None
    else:
        aggregate["unpriced_requests"] = int(
            aggregate.get("unpriced_requests") or 0
        ) + int(getattr(row, "unpriced_requests", 0) or 0)
    for key, value in cache_split_from_row(row).items():
        aggregate[key] = int(aggregate.get(key) or 0) + value


def _leave_out_internal_failures(
    db: Session,
    *,
    account_id: str,
    ownership: _AgentSessionOwnership,
    results: dict[tuple[str, str], dict[str, Any]],
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
) -> None:
    """Take failures of Preloop's own calls out of each agent's failures.

    The totals count every row under the agent, which is right for usage and
    cost. They come from a covering index or from stored counters, neither of
    which knows whose call a row was, so the few failed internal rows are
    subtracted here.

    Args:
        db: Active database session.
        account_id: Account that owns the usage.
        ownership: Sessions owned by each principal.
        results: Aggregates to correct in place.
        start_date: Inclusive lower bound of the aggregates.
        end_date: Inclusive upper bound of the aggregates.
    """
    failing = [key for key, value in results.items() if value["failed_requests"]]
    if not failing:
        return
    internal = (
        ApiUsage.status_code >= literal_column("400"),
        internal_purpose_condition(),
    )
    window = [
        *([ApiUsage.timestamp >= start_date] if start_date else []),
        *([ApiUsage.timestamp <= end_date] if end_date else []),
    ]
    principal = (ApiUsage.runtime_principal_type, ApiUsage.runtime_principal_id)
    statements = [
        select(*principal, func.count())
        .where(
            ApiUsage.account_id == account_id,
            gateway_action_condition(),
            tuple_(*principal).in_(failing),
            *internal,
            *window,
        )
        .group_by(*principal)
    ]
    owned_pairs = [
        (session_id, *key)
        for key in failing
        for session_id in ownership.sessions_by_principal.get(key, [])
    ]
    if owned_pairs:
        owned = _owned_sessions_from(
            owned_pairs,
            ("owned_session_id", "owner_type", "owner_id"),
            "failing_owned_sessions",
        )
        statements.append(
            select(owned.c.owner_type, owned.c.owner_id, func.count())
            .select_from(
                owned.join(
                    ApiUsage, ApiUsage.runtime_session_id == owned.c.owned_session_id
                )
            )
            .where(
                *_session_usage_filter(
                    account_id=account_id,
                    known_principals=ownership.known_principals,
                    start_date=start_date,
                    end_date=end_date,
                ),
                *internal,
            )
            .group_by(owned.c.owner_type, owned.c.owner_id)
        )
    for statement in statements:
        for kind, uid, count in db.execute(statement):
            result = results[(kind, uid)]
            result["failed_requests"] = max(0, result["failed_requests"] - int(count))


def _set_untrusted_prices_apart(
    db: Session,
    *,
    account_id: str,
    ownership: _AgentSessionOwnership,
    results: dict[tuple[str, str], dict[str, Any]],
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
) -> None:
    """Move untrusted costs out of the spend and into the unpriced count.

    The stored counters and the covering index sum every stored cost and know
    neither its source nor its currency. See
    :mod:`preloop.models.crud.untrusted_prices` for what this reads.

    Args:
        db: Active database session.
        account_id: Account that owns the usage.
        ownership: Sessions owned by each principal.
        results: Aggregates to correct in place.
        start_date: Optional inclusive lower bound for usage.
        end_date: Optional inclusive upper bound for usage.
    """
    rows = list(
        untrusted_costs(db, account_id, start_date=start_date, end_date=end_date)
    )
    if not rows:
        return
    known = set(ownership.known_principals)
    owners: dict[str, list[tuple[str, str]]] = {}
    for principal, session_ids in ownership.sessions_by_principal.items():
        for session_id in session_ids:
            owners.setdefault(str(session_id), []).append(principal)
    for row in rows:
        principal = (row.runtime_principal_type, row.runtime_principal_id)
        # A row under an agent's own principal is that agent's wherever it ran.
        if principal in results:
            targets = [principal]
        elif principal in known:
            continue
        else:
            targets = owners.get(str(row.runtime_session_id), [])
        for target in targets:
            aggregate = results.get(target)
            if aggregate is None:
                continue
            # Rounded, so a sum that is all untrusted leaves an exact zero.
            aggregate["estimated_cost"] = round(
                aggregate["estimated_cost"] - float(row.cost), 12
            )
            if aggregate["unpriced_requests"] is not None:
                aggregate["unpriced_requests"] += int(row.unpriced)


def _like_prefix(value: str) -> str:
    """Escape ``value`` for use as a literal LIKE prefix."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _is_run_of(value: Optional[str], base: str) -> bool:
    """True when ``value`` is ``base`` or a per-run variant of it.

    Per-run sessions key off the agent's base source id plus a run suffix:
    ``<base>:<run>`` (X-Preloop-Session-Id) or ``<base>-<timestamp|uuid>``
    (runtime-token agents). The Overview matches both forms, so this does too.
    """
    if not value:
        return False
    return value == base or value.startswith(f"{base}:") or value.startswith(f"{base}-")


@dataclass
class _AgentSessionOwnership:
    """Which runtime sessions belong to which listed agent principal."""

    sessions_by_principal: dict[tuple[str, str], list[Any]] = field(
        default_factory=dict
    )
    session_started_at: dict[Any, Optional[datetime]] = field(default_factory=dict)
    #: Every agent base principal of the account. A usage row written under
    #: one of these is that agent's wherever it ran, so the session pass
    #: never counts it a second time.
    known_principals: list[tuple[str, str]] = field(default_factory=list)


class AgentUsageFigures(NamedTuple):
    """The all-time figures of one agent, as the agent list prints them."""

    agent_id: str
    owner_id: Any
    requests: int
    tokens: int
    spend: Optional[float]
    unsubscribed: Optional[float]


def _without_subscriptions(
    spend: Optional[float], usage: dict[str, Any]
) -> Optional[float]:
    """Add the API price of subscription requests, or None without a full basis."""
    if spend is None or usage["unpriced_requests"] != 0:
        return None
    block = usage["subscription_usage"]
    if not block or not block["request_count"]:
        return spend
    if not block["covered_requests"]:
        return None
    return spend + float(block["api_equivalent_cost"])


def _agent_session_ownership(
    db: Session, *, account_id: str, principals: list[tuple[str, str]]
) -> _AgentSessionOwnership:
    """Resolve the runtime sessions each listed agent principal owns.

    A session is an agent's when (in this order, the Overview's order) it is
    the session the agent is bound to, its runtime principal is
    ``("managed_agent", <agent id>)``, or its source id or runtime principal
    id is the agent's base source id or a per-run variant of it. When two
    agents' base ids both prefix a session id, the longest base wins.

    Args:
        db: Database session.
        account_id: Account that owns the agents and sessions.
        principals: ``(session_source_type, session_source_id)`` of the agents
            whose sessions are wanted.

    Returns:
        The owned session ids per listed principal, their start times, and the
        account's agent base principals.
    """
    known = (
        db.query(
            ManagedAgent.id,
            ManagedAgent.session_source_type,
            ManagedAgent.session_source_id,
            ManagedAgent.runtime_session_id,
        )
        .filter(ManagedAgent.account_id == account_id)
        .all()
    )
    ownership = _AgentSessionOwnership(
        known_principals=list(
            dict.fromkeys(
                (row.session_source_type, row.session_source_id)
                for row in known
                if row.session_source_type and row.session_source_id
            )
        )
    )
    wanted = set(principals)
    listed = [
        row
        for row in known
        if (row.session_source_type, row.session_source_id) in wanted
    ]
    if not listed:
        return ownership
    bound_owner = {
        row.runtime_session_id: (row.session_source_type, row.session_source_id)
        for row in known
        if row.runtime_session_id is not None
    }
    agent_owner = {
        str(row.id): (row.session_source_type, row.session_source_id) for row in known
    }
    bases_by_type: dict[str, list[str]] = {}
    for principal_type, principal_id in ownership.known_principals:
        bases_by_type.setdefault(principal_type, []).append(principal_id)
    for bases in bases_by_type.values():
        bases.sort(key=len, reverse=True)

    candidates: list[Any] = [
        RuntimeSession.id.in_(
            [row.runtime_session_id for row in listed if row.runtime_session_id]
        ),
        and_(
            RuntimeSession.runtime_principal_type == "managed_agent",
            RuntimeSession.runtime_principal_id.in_([str(row.id) for row in listed]),
        ),
    ]
    for principal_type, base in wanted:
        if not principal_type or not base:
            continue
        escaped = _like_prefix(base)
        for type_column, id_column in (
            (RuntimeSession.session_source_type, RuntimeSession.session_source_id),
            (
                RuntimeSession.runtime_principal_type,
                RuntimeSession.runtime_principal_id,
            ),
        ):
            candidates.append(
                and_(
                    type_column == principal_type,
                    or_(
                        id_column == base,
                        id_column.like(f"{escaped}:%", escape="\\"),
                        id_column.like(f"{escaped}-%", escape="\\"),
                    ),
                )
            )
    sessions = (
        db.query(
            RuntimeSession.id,
            RuntimeSession.started_at,
            RuntimeSession.session_source_type,
            RuntimeSession.session_source_id,
            RuntimeSession.runtime_principal_type,
            RuntimeSession.runtime_principal_id,
        )
        .filter(RuntimeSession.account_id == account_id, or_(*candidates))
        .all()
    )

    def owner_of(session: Any) -> Optional[tuple[str, str]]:
        if session.id in bound_owner:
            return bound_owner[session.id]
        if session.runtime_principal_type == "managed_agent":
            owner = agent_owner.get(str(session.runtime_principal_id))
            if owner is not None:
                return owner
        for key_type, key_id in (
            (session.session_source_type, session.session_source_id),
            (session.runtime_principal_type, session.runtime_principal_id),
        ):
            for base in bases_by_type.get(key_type or "", []):
                if _is_run_of(key_id, base):
                    return (key_type, base)
        return None

    for session in sessions:
        owner = owner_of(session)
        if owner in wanted:
            ownership.sessions_by_principal.setdefault(owner, []).append(session.id)
            ownership.session_started_at[session.id] = session.started_at
    return ownership


def _outside_principals(
    type_column: Any, id_column: Any, principals: list[tuple[str, str]]
) -> Any:
    """Rows without a principal, or with one that is not in the list.

    The list is every agent of the account. Written out in the statement, its
    hundreds of comparisons were checked against each partial index of the
    table, and planning took longer than the read itself. An empty list, as when
    the only agent has no identity of its own, leaves nothing out.
    """
    if not principals:
        return true()
    kinds, keys = zip(*principals, strict=True)
    known = (
        func.unnest(
            bindparam(None, value=list(kinds), type_=ARRAY(String)),
            bindparam(None, value=list(keys), type_=ARRAY(String)),
        )
        .table_valued("kind", "key", name="known_principals")
        .render_derived()
    )
    return or_(
        type_column.is_(None),
        id_column.is_(None),
        tuple_(type_column, id_column).not_in(select(known.c.kind, known.c.key)),
    )


def _session_usage_filter(
    *,
    account_id: str,
    known_principals: list[tuple[str, str]],
    start_date: Optional[datetime],
    end_date: Optional[datetime],
) -> list[Any]:
    """Rows an agent's sessions add on top of its own principal's rows.

    Rows written under any agent's base principal are counted by the
    principal pass (for that agent) and are left out here.
    """
    conditions = [ApiUsage.account_id == account_id, gateway_action_condition()]
    if known_principals:
        conditions.append(
            _outside_principals(
                ApiUsage.runtime_principal_type,
                ApiUsage.runtime_principal_id,
                known_principals,
            )
        )
    if start_date:
        conditions.append(ApiUsage.timestamp >= start_date)
    if end_date:
        conditions.append(ApiUsage.timestamp <= end_date)
    return conditions


def _subscription_rows(*owner: Any) -> Any:
    """Project the numeric price once per subscription request.

    Subscription rows (``cost_source='subscription'``) record $0 marginal
    spend and carry ``meta_data.api_equivalent_cost``, an ESTIMATE of the
    pay-per-use price (#1401). Rows without a numeric estimate are counted
    but not covered, so coverage says how much of the workload the sum
    describes instead of reading a missing estimate as $0.
    """
    # Strict mode does not unwrap arrays; silent mode treats absent keys and
    # non-object metadata like the original JSON key lookup. The type filter
    # yields SQL NULL for every nonnumeric price. OFFSET 0 prevents PostgreSQL
    # from flattening this projection and extracting large JSON metadata
    # twice, once for coverage and again for the sum.
    equivalent = func.jsonb_path_query_first(
        ApiUsage.meta_data,
        cast('strict $.api_equivalent_cost ? (@.type() == "number")', JSONPATH),
        literal_column("'{}'::jsonb", JSONB),
        True,
    )
    return select(
        *owner,
        ApiUsage.prompt_tokens,
        ApiUsage.completion_tokens,
        ApiUsage.total_tokens,
        ApiUsage.estimated_cost,
        equivalent.label("equivalent"),
    ).offset(literal_column("0"))


def _subscription_columns(rows: Any) -> list[Any]:
    """Sum a projected subscription scope, counting zero prices as covered."""
    return [
        func.count().label("sub_requests"),
        func.coalesce(func.sum(rows.c.prompt_tokens), 0).label("sub_prompt"),
        func.coalesce(func.sum(rows.c.completion_tokens), 0).label("sub_completion"),
        func.coalesce(func.sum(rows.c.total_tokens), 0).label("sub_total"),
        func.count(rows.c.equivalent).label("sub_covered"),
        func.coalesce(
            func.sum(cast(rows.c.equivalent, Float)),
            0.0,
        ).label("sub_equivalent"),
    ]


def _add_subscription(aggregate: dict[str, Any], row: Any) -> None:
    """Add one row of :func:`_subscription_columns` sums into an aggregate."""
    if not int(row.sub_requests or 0):
        return
    block = aggregate.get("subscription_usage") or {
        "request_count": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "api_equivalent_cost": 0.0,
        "api_equivalent_cost_is_estimate": True,
        "covered_requests": 0,
        "coverage": None,
        "billed": None,
        "billed_available": False,
    }
    block["request_count"] += int(row.sub_requests or 0)
    block["prompt_tokens"] += int(row.sub_prompt or 0)
    block["completion_tokens"] += int(row.sub_completion or 0)
    block["total_tokens"] += int(row.sub_total or 0)
    block["covered_requests"] += int(row.sub_covered or 0)
    block["api_equivalent_cost"] += float(row.sub_equivalent or 0.0)
    block["coverage"] = block["covered_requests"] / block["request_count"]
    aggregate["subscription_usage"] = block


def _read_stored_usage(
    db: Session,
    *,
    account_id: str,
    principals: list[tuple[str, str]],
    ownership: _AgentSessionOwnership,
    results: dict[tuple[str, str], dict[str, Any]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Read compact counters using the same principal/session ownership rules."""
    total = models.AgentUsageTotal
    fields = (
        "request_count",
        "success_count",
        "error_count",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "estimated_cost",
        "cache_read_tokens",
        "cache_write_tokens",
        "covered_prompt_tokens",
        "sub_requests",
        "sub_prompt",
        "sub_completion",
        "sub_total",
        "sub_covered",
        "sub_equivalent",
    )
    # Code can run before revision agent_usage_unpriced adds the column; then
    # every scope's price coverage is unknown.
    counted = unpriced_counter_available(db)

    def sums() -> list[Any]:
        columns = [
            func.coalesce(func.sum(getattr(total, name)), 0).label(name)
            for name in fields
        ]
        if not counted:
            return [*columns, literal_column("1").label("unpriced_unknown")]
        return [
            *columns,
            func.coalesce(func.sum(total.unpriced_requests), 0).label(
                "unpriced_requests"
            ),
            # Scopes not yet counted: their price coverage is unknown.
            func.count()
            .filter(total.unpriced_requests.is_(None))
            .label("unpriced_unknown"),
        ]

    direct_filter = [
        total.account_id == account_id,
        tuple_(total.principal_type, total.principal_id).in_(principals),
    ]
    direct = (
        select(
            total.principal_type.label("owner_type"),
            total.principal_id.label("owner_id"),
            *sums(),
        )
        .where(*direct_filter)
        .group_by(total.principal_type, total.principal_id)
    )
    latest = select(
        total.principal_type.label("owner_type"),
        total.principal_id.label("owner_id"),
        total.last_request_at,
        total.last_usage_id,
        total.latest_model_alias,
        total.latest_provider_name,
        # The live path keeps the principal's own latest request on a tie
        # and lets a session row win only when it is strictly newer.
        literal_column("0").label("source_rank"),
    ).where(*direct_filter)
    aggregate_queries = [direct]
    owned_pairs = [
        (session_id, principal[0], principal[1])
        for principal, session_ids in ownership.sessions_by_principal.items()
        for session_id in session_ids
    ]
    if owned_pairs:
        owned = _owned_sessions_from(
            owned_pairs,
            ("session_id", "owner_type", "owner_id"),
            "stored_owned_sessions",
        )
        session_filter = [total.account_id == account_id]
        if ownership.known_principals:
            session_filter.append(
                _outside_principals(
                    total.principal_type,
                    total.principal_id,
                    ownership.known_principals,
                )
            )
        joined = owned.join(total, total.session_id == owned.c.session_id)
        aggregate_queries.append(
            select(
                owned.c.owner_type,
                owned.c.owner_id,
                *sums(),
            )
            .select_from(joined)
            .where(*session_filter)
            .group_by(owned.c.owner_type, owned.c.owner_id)
        )
        latest = latest.union_all(
            select(
                owned.c.owner_type,
                owned.c.owner_id,
                total.last_request_at,
                total.last_usage_id,
                total.latest_model_alias,
                total.latest_provider_name,
                literal_column("1").label("source_rank"),
            )
            .select_from(joined)
            .where(*session_filter)
        )
    for query in aggregate_queries:
        for row in db.execute(query):
            key = (row.owner_type, row.owner_id)
            _add_usage_totals(results[key], row)
            _add_subscription(results[key], row)
    # This sorts compact principal/session counters, not raw requests. The
    # sums above already visit these scopes. Keep the write path free of an
    # additional timestamp index (updated on every request); this read remains
    # dependent on session count, so very high cardinality may warrant a
    # separately maintained principal-latest projection after profiling.
    candidates = latest.subquery()
    latest_usage_ids: dict[tuple[str, str], Any] = {}
    for row in db.execute(
        select(candidates)
        .distinct(
            candidates.c.owner_type,
            candidates.c.owner_id,
        )
        .order_by(
            candidates.c.owner_type,
            candidates.c.owner_id,
            candidates.c.last_request_at.desc(),
            candidates.c.source_rank,
            candidates.c.last_usage_id.desc(),
        )
    ):
        result = results[(row.owner_type, row.owner_id)]
        result["last_request_at"] = row.last_request_at
        result["latest_model_alias"] = row.latest_model_alias
        result["latest_provider_name"] = row.latest_provider_name
        if row.last_usage_id is not None:
            latest_usage_ids[(row.owner_type, row.owner_id)] = row.last_usage_id
    _replace_internal_latest_models(
        db,
        account_id=account_id,
        ownership=ownership,
        results=results,
        latest_usage_ids=latest_usage_ids,
    )
    _leave_out_internal_failures(
        db, account_id=account_id, ownership=ownership, results=results
    )
    _set_untrusted_prices_apart(
        db, account_id=account_id, ownership=ownership, results=results
    )
    for result in results.values():
        result["_stored_totals"] = True
    return results


def _replace_internal_latest_models(
    db: Session,
    *,
    account_id: str,
    ownership: _AgentSessionOwnership,
    results: dict[tuple[str, str], dict[str, Any]],
    latest_usage_ids: dict[tuple[str, str], Any],
) -> None:
    """Swap a stored latest model that came from a Preloop-internal call.

    The stored counters track the newest row of any purpose. When that row is
    one of Preloop's own calls, the agent's latest model is read from its own
    newest call instead (two statements however many agents).

    Args:
        db: Active database session.
        account_id: Account that owns the usage.
        ownership: Sessions owned by each principal.
        results: Aggregates to correct in place.
        latest_usage_ids: The stored newest usage row id per principal.
    """
    if not latest_usage_ids:
        return
    internal_ids = {
        row.id
        for row in db.query(ApiUsage.id).filter(
            ApiUsage.id.in_(list(set(latest_usage_ids.values()))),
            ~_agent_traffic_condition(),
        )
    }
    affected = [
        principal
        for principal, usage_id in latest_usage_ids.items()
        if usage_id in internal_ids
    ]
    if not affected:
        return
    _apply_latest_agent_models(
        results,
        _latest_agent_models(
            db, account_id=account_id, principals=affected, ownership=ownership
        ),
        affected,
    )


def _session_ids_param(session_ids: list[Any]) -> Any:
    """Bind runtime session ids as ONE ``uuid[]`` parameter (``= ANY``).

    ``IN (...)`` binds one parameter per id; a long-lived agent owns
    thousands of per-run sessions, and past 65,535 parameters the statement
    cannot be sent at all.
    """
    return any_(
        bindparam(None, value=list(session_ids), type_=ARRAY(PG_UUID(as_uuid=True)))
    )


def _owned_sessions_from(
    owned_pairs: list[tuple[Any, str, str]],
    names: tuple[str, str, str],
    name: str,
    *,
    cutoffs: Optional[list[Optional[datetime]]] = None,
) -> Any:
    """Expand session-owner arrays and optional per-session time bounds.

    A VALUES list bound three parameters per owned session, so an agent with
    more than 21,845 sessions failed to load. Array parameters keep the
    statement the same size however many sessions an agent owns.
    """
    session_ids, owner_types, owner_ids = (
        list(part) for part in zip(*owned_pairs, strict=False)
    )
    dates = (
        [bindparam(None, value=cutoffs, type_=ARRAY(DateTime))]
        if cutoffs is not None
        else []
    )
    columns = [column("cutoff", DateTime)] if cutoffs is not None else []
    return (
        func.unnest(
            bindparam(None, value=session_ids, type_=ARRAY(PG_UUID(as_uuid=True))),
            bindparam(None, value=owner_types, type_=ARRAY(String)),
            bindparam(None, value=owner_ids, type_=ARRAY(String)),
            *dates,
        )
        .table_valued(
            column(names[0], PG_UUID(as_uuid=True)),
            column(names[1], String),
            column(names[2], String),
            *columns,
        )
        .render_derived(name=name)
    )


def _usage_aggregates_for_principals(
    db: Session,
    *,
    account_id: str,
    principals: list[tuple[str, str]],
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    ownership: Optional[_AgentSessionOwnership] = None,
    include_subscription_usage: bool = True,
    use_stored_totals: bool = False,
    include_latest_model: bool = True,
    defer_agent_estimates: bool = False,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Return principal-scoped usage totals for many agents in few queries.

    Args:
        db: Active database session.
        account_id: Account that owns the usage and sessions.
        principals: ``(runtime_principal_type, runtime_principal_id)`` pairs.
        start_date: Optional inclusive lower bound for sessions and usage.
        end_date: Optional inclusive upper bound for sessions and usage.
        ownership: Sessions already resolved for these principals, so one
            request that reads several windows resolves them once.
        include_subscription_usage: Read API-equivalent subscription pricing.
            Disable for list reads to avoid parsing historical request metadata.
        use_stored_totals: Use complete stored counters for an all-time list.
        include_latest_model: Resolve the latest model for windowed reads.
        defer_agent_estimates: Inventory only. Count subscription traffic
            without computing the price or internal unpriced counter.

    Returns:
        Mapping from principal tuple to the same aggregate shape produced by
        :func:`_usage_aggregate_for_principal`.
    """
    unique_principals = list(dict.fromkeys(principals))
    if not unique_principals:
        return {}

    results = {principal: _empty_usage_aggregate() for principal in unique_principals}
    if ownership is None:
        ownership = _agent_session_ownership(
            db, account_id=account_id, principals=unique_principals
        )
    lower = _coerce_utc(start_date)
    upper = _coerce_utc(end_date)
    for principal, session_ids in ownership.sessions_by_principal.items():
        started = [
            _coerce_utc(ownership.session_started_at.get(session_id))
            for session_id in session_ids
        ]
        results[principal]["session_count"] = sum(
            1
            for started_at in started
            if (lower is None or (started_at is not None and started_at >= lower))
            and (upper is None or (started_at is not None and started_at <= upper))
        )

    if (
        use_stored_totals
        and not defer_agent_estimates
        and start_date is None
        and end_date is None
    ):
        return _read_stored_usage(
            db,
            account_id=account_id,
            principals=unique_principals,
            ownership=ownership,
            results=results,
        )

    # One LATERAL pair per principal: its totals (a plain aggregate over its
    # own index range) and its latest request (the head of
    # ix_api_usage_account_principal_ts). Grouping every principal's rows in
    # one statement sorted all of them first: 215k rows spilled to disk and a
    # window over the same rows, ~0.6 s for the founder account on prod
    # (#1694).
    principal_rows = values(
        column("principal_type", String),
        column("principal_id", String),
        name="listed_principals",
    ).data(unique_principals)

    def _principal_usage_filter() -> list[Any]:
        conditions = [
            ApiUsage.account_id == account_id,
            # Literal so a generic prepared plan can still match the partial
            # ix_api_usage_principal_totals index (#1694).
            gateway_action_condition(),
            ApiUsage.runtime_principal_type == principal_rows.c.principal_type,
            ApiUsage.runtime_principal_id == principal_rows.c.principal_id,
        ]
        if start_date:
            conditions.append(ApiUsage.timestamp >= start_date)
        if end_date:
            conditions.append(ApiUsage.timestamp <= end_date)
        return conditions

    # Every totals column is in the covering index, so the scan stays
    # index-only. That index has no cost_source: the subscription-covered
    # NULL-cost requests come from the subscription partial index instead.
    total_columns = _usage_total_columns(index_only=True)
    if not include_latest_model:
        total_columns.append(func.max(ApiUsage.timestamp).label("last_request_at"))
    totals = (
        select(*total_columns)
        .where(*_principal_usage_filter())
        .lateral("principal_usage_totals")
    )
    # Detailed reads already visit every subscription row for the estimate.
    # Count covered NULL costs in that pass. The list needs only those rows
    # and must never read the pricing metadata.
    subscription_filters = [
        *_principal_usage_filter(),
        ApiUsage.cost_source == literal_column("'subscription'"),
    ]
    if defer_agent_estimates:
        # The Inventory needs only the presence of a tooltip. The partial
        # index can count these rows without reading pricing metadata.
        include_subscription_usage = False
        subscription = (
            select(func.count().label("deferred_subscription_requests"))
            .where(*subscription_filters)
            .lateral("principal_subscription_counts")
        )
    elif include_subscription_usage:
        priced = (
            _subscription_rows()
            .where(*subscription_filters)
            .correlate(principal_rows)
            .subquery()
        )
        subscription = select(
            *_subscription_columns(priced),
            func.count()
            .filter(priced.c.estimated_cost.is_(None), priced.c.total_tokens > 0)
            .label("covered_null_cost"),
        ).lateral("principal_subscription_totals")
    else:
        subscription = (
            select(_covered_null_cost_column())
            .where(
                *subscription_filters,
                ApiUsage.estimated_cost.is_(None),
                ApiUsage.total_tokens > 0,
            )
            .lateral("principal_covered_null_cost")
        )
    usage_query = select(
        principal_rows.c.principal_type,
        principal_rows.c.principal_id,
        totals,
        subscription,
    )
    if defer_agent_estimates:
        # This counter is internal and omitted from usage_by_agent. Keep
        # unknown coverage explicit until the full price pass.
        usage_query = usage_query.add_columns(
            totals.c.null_cost_requests.label("unpriced_unknown")
        )
    else:
        usage_query = usage_query.add_columns(
            (totals.c.null_cost_requests - subscription.c.covered_null_cost).label(
                "unpriced_requests"
            )
        )
    usage_from = principal_rows.join(totals, true()).join(subscription, true())
    if include_latest_model:
        # Recency includes internal calls; the model comes from the agent's own calls.
        latest = (
            select(ApiUsage.timestamp.label("last_request_at"))
            .where(*_principal_usage_filter())
            .order_by(ApiUsage.timestamp.desc(), ApiUsage.id.desc())
            .limit(1)
            .lateral("principal_latest_usage")
        )
        own_call = _own_call_lateral(
            db,
            account_id=account_id,
            principal_type=principal_rows.c.principal_type,
            principal_id=principal_rows.c.principal_id,
            window=[
                *([ApiUsage.timestamp >= start_date] if start_date else []),
                *([ApiUsage.timestamp <= end_date] if end_date else []),
            ],
        )
        usage_query = usage_query.add_columns(latest, own_call)
        usage_from = usage_from.outerjoin(latest, true()).outerjoin(own_call, true())
    usage_rows = db.execute(usage_query.select_from(usage_from)).all()
    own_calls: dict[tuple[str, str], Any] = {}
    for row in usage_rows:
        key = (row.principal_type, row.principal_id)
        if key not in results:
            continue
        if include_latest_model:
            own_calls[key] = row
        if int(row.request_count or 0):
            _add_usage_totals(results[key], row)
        results[key]["last_request_at"] = row.last_request_at
        if defer_agent_estimates:
            results[key]["deferred_subscription_requests"] = (
                row.deferred_subscription_requests
            )
        elif include_subscription_usage:
            _add_subscription(results[key], row)

    # Rows in the agent's own sessions written under another principal (a
    # per-run ``<base>:<run>`` id, or none): the same rows the Overview maps
    # to the agent through the session (B-02).
    owned_pairs = [
        (session_id, principal[0], principal[1])
        for principal, session_ids in ownership.sessions_by_principal.items()
        for session_id in session_ids
    ]
    if owned_pairs:
        owned = _owned_sessions_from(
            owned_pairs,
            ("owned_session_id", "owner_type", "owner_id"),
            "agent_owned_sessions",
        )
        session_columns = _usage_total_columns()
        if defer_agent_estimates:
            session_columns.append(
                func.count()
                .filter(ApiUsage.cost_source == "subscription")
                .label("deferred_subscription_requests")
            )
        session_rows = db.execute(
            select(
                owned.c.owner_type,
                owned.c.owner_id,
                *session_columns,
                func.max(ApiUsage.timestamp).label("last_request_at"),
            )
            .select_from(
                owned.join(
                    ApiUsage, ApiUsage.runtime_session_id == owned.c.owned_session_id
                )
            )
            .where(
                *_session_usage_filter(
                    account_id=account_id,
                    known_principals=ownership.known_principals,
                    start_date=start_date,
                    end_date=end_date,
                )
            )
            .group_by(owned.c.owner_type, owned.c.owner_id)
        ).all()
        for row in session_rows:
            key = (row.owner_type, row.owner_id)
            if key not in results or not int(row.request_count or 0):
                continue
            _add_usage_totals(results[key], row)
            if defer_agent_estimates:
                results[key]["deferred_subscription_requests"] += (
                    row.deferred_subscription_requests
                )
            current = results[key]["last_request_at"]
            if current is None or (
                row.last_request_at is not None and row.last_request_at > current
            ):
                results[key]["last_request_at"] = row.last_request_at
        if include_subscription_usage:
            session_prices = (
                _subscription_rows(owned.c.owner_type, owned.c.owner_id)
                .select_from(
                    owned.join(
                        ApiUsage,
                        ApiUsage.runtime_session_id == owned.c.owned_session_id,
                    )
                )
                .where(
                    *_session_usage_filter(
                        account_id=account_id,
                        known_principals=ownership.known_principals,
                        start_date=start_date,
                        end_date=end_date,
                    ),
                    ApiUsage.cost_source == literal_column("'subscription'"),
                )
                .subquery()
            )
            owner = (session_prices.c.owner_type, session_prices.c.owner_id)
            for row in db.execute(
                select(*owner, *_subscription_columns(session_prices)).group_by(*owner)
            ).all():
                key = (row.owner_type, row.owner_id)
                if key in results:
                    _add_subscription(results[key], row)

    _leave_out_internal_failures(
        db,
        account_id=account_id,
        ownership=ownership,
        results=results,
        start_date=start_date,
        end_date=end_date,
    )
    _set_untrusted_prices_apart(
        db,
        account_id=account_id,
        ownership=ownership,
        results=results,
        start_date=start_date,
        end_date=end_date,
    )
    if include_latest_model:
        # The model is the agent's own newest call: Preloop's summaries and
        # reviews recorded under the agent run on another model.
        _apply_latest_agent_models(
            results,
            _latest_agent_models(
                db,
                account_id=account_id,
                principals=unique_principals,
                ownership=ownership,
                start_date=start_date,
                end_date=end_date,
                principal_rows=own_calls,
            ),
            unique_principals,
        )
    return results


def _last_owned_session_requests(
    db: Session,
    *,
    account_id: str,
    principals: list[tuple[str, str]],
    use_stored_totals: bool,
) -> dict[tuple[str, str], datetime]:
    """Newest request in each agent's sessions written under another principal.

    The recency part of what :func:`_usage_aggregates_for_principals` adds for
    owned sessions, with the same ownership rule and row filter.

    Args:
        db: Active database session.
        account_id: Account that owns the agents and sessions.
        principals: Base principals of the agents.
        use_stored_totals: Read the stored counters instead of raw requests.

    Returns:
        Newest request time by principal; agents without such traffic are absent.
    """
    if not principals:
        return {}
    ownership = _agent_session_ownership(
        db, account_id=account_id, principals=principals
    )
    owned_pairs = [
        (session_id, principal[0], principal[1])
        for principal, session_ids in ownership.sessions_by_principal.items()
        for session_id in session_ids
    ]
    if not owned_pairs:
        return {}
    owned = _owned_sessions_from(
        owned_pairs, ("owned_session_id", "owner_type", "owner_id"), "owned_recency"
    )
    if use_stored_totals:
        total = models.AgentUsageTotal
        source, moment = total, total.last_request_at
        matches = total.session_id == owned.c.owned_session_id
        conditions = [
            total.account_id == account_id,
            _outside_principals(
                total.principal_type, total.principal_id, ownership.known_principals
            ),
        ]
    else:
        source, moment = ApiUsage, ApiUsage.timestamp
        matches = ApiUsage.runtime_session_id == owned.c.owned_session_id
        conditions = _session_usage_filter(
            account_id=account_id,
            known_principals=ownership.known_principals,
            start_date=None,
            end_date=None,
        )
    rows = db.execute(
        select(owned.c.owner_type, owned.c.owner_id, func.max(moment).label("latest"))
        .select_from(owned.join(source, matches))
        .where(*conditions)
        .group_by(owned.c.owner_type, owned.c.owner_id)
    )
    return {(row.owner_type, row.owner_id): row.latest for row in rows}


def _stored_totals_ready(db: Session) -> bool:
    """Whether ``agent_usage_total`` holds every historical gateway row.

    The online backfill flips ``agent_usage_backfill.ready`` once it has
    counted all existing rows; until then readers keep aggregating
    ``api_usage`` so partial counters never reach a page.

    Args:
        db: Active database session.

    Returns:
        ``True`` when all-time reads may use the stored counters.
    """
    backfill = db.get(models.AgentUsageBackfill, "agents")
    return backfill is not None and backfill.ready is True


def _token_usage_from_aggregate(aggregate: dict[str, Any]) -> dict[str, Any]:
    """Return the token-figure block a managed-agent summary carries.

    The agents list shows tokens before cost, so the registry row needs the
    same in/out/cache split every other aggregate returns rather than the
    total alone.

    Args:
        aggregate: One principal usage aggregate.

    Returns:
        A mapping accepted by ``GatewayTokenUsage``.
    """
    return {
        "prompt_tokens": aggregate.get("prompt_tokens", 0),
        "completion_tokens": aggregate.get("completion_tokens", 0),
        "total_tokens": aggregate.get("total_tokens", 0),
        "cache_read_tokens": aggregate.get("cache_read_tokens", 0),
        "cache_write_tokens": aggregate.get("cache_write_tokens", 0),
        "uncached_input_tokens": aggregate.get("uncached_input_tokens", 0),
    }


def _usage_aggregate_for_principal(
    db: Session,
    *,
    account_id: str,
    principal_type: str,
    principal_id: str,
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    ownership: Optional[_AgentSessionOwnership] = None,
    use_stored_totals: bool = False,
) -> dict[str, Any]:
    """Return principal-scoped usage totals across all runtime sessions.

    ``use_stored_totals`` reads ``agent_usage_total`` for all-time reads
    (no window); windowed reads always aggregate ``api_usage``.
    """
    aggregates = _usage_aggregates_for_principals(
        db,
        account_id=account_id,
        principals=[(principal_type, principal_id)],
        start_date=start_date,
        end_date=end_date,
        ownership=ownership,
        use_stored_totals=use_stored_totals,
    )
    aggregate = aggregates.get((principal_type, principal_id), _empty_usage_aggregate())
    # List-only marker; callers return this dict to the API as is.
    aggregate.pop("_stored_totals", None)
    return aggregate


def _owner_claimed(agent: Any) -> Any:
    """SQL: the agent's owner comes from a Claude seat's unverified claim.

    An organization device's agent is owned by the member whose email the
    seat claimed; until the claim is verified the console shows the owner
    with a "claimed" badge.
    """
    device = models.ClaudeOrgDevice
    return (
        select(device.id)
        .where(
            agent.session_source_type == "claude_org_device",
            cast(device.id, String) == agent.session_source_id,
            device.identity_state == "claimed",
            device.member_user_id == agent.owner_user_id,
        )
        .exists()
    )


class CRUDManagedAgent(CRUDBase[ManagedAgent]):
    """CRUD helpers for account-scoped managed-agent registry entries."""

    def active_reader(self, db: Session, *, user: models.User) -> bool:
        """Check the current membership, linked person and account in one query."""
        return (
            db.query(models.User.id)
            .join(models.Account, models.Account.id == models.User.account_id)
            .join(models.Person, models.Person.id == models.User.person_id)
            .filter(
                models.User.id == user.id,
                models.User.account_id == user.account_id,
                models.User.person_id == user.person_id,
                models.User.is_active.is_(True),
                models.Account.is_active.is_(True),
                models.Person.identity_status == "active",
            )
            .first()
            is not None
        )

    def list_batch_after(
        self,
        db: Session,
        *,
        account_id: str,
        after_id: Optional[UUID] = None,
        limit: int = 1000,
    ) -> list[ManagedAgent]:
        """Return one batch of the account's agents ordered by id.

        Keyset pagination over ``id`` lets a caller scan every agent of a
        large account in stable batches.

        Args:
            db: Database session.
            account_id: Account whose agents are read.
            after_id: Last id of the previous batch, or None for the first.
            limit: Maximum batch size.

        Returns:
            Up to ``limit`` agents with ids greater than ``after_id``.
        """
        query = self._scope_to_account(db.query(ManagedAgent), account_id)
        if after_id is not None:
            query = query.filter(ManagedAgent.id > after_id)
        return query.order_by(ManagedAgent.id).limit(limit).all()

    def list_offboard_targets(
        self,
        db: Session,
        *,
        source: ManagedAgent,
        supported_kinds: set[str],
        heartbeat_since: datetime,
        after_id: UUID | None,
        target_id: UUID | None,
        limit: int,
    ) -> list[ManagedAgent]:
        """Page active, connected candidates before checking enrollment and visibility."""
        query = db.query(ManagedAgent).filter(
            ManagedAgent.account_id == source.account_id,
            ManagedAgent.id != source.id,
            ManagedAgent.lifecycle_state == "active",
            ManagedAgent.agent_kind.in_(supported_kinds),
            ManagedAgent.control_last_heartbeat_at >= heartbeat_since,
            or_(
                ManagedAgent.others_may_start_sessions == "allow",
                (ManagedAgent.others_may_start_sessions == "ask_me")
                & ManagedAgent.owner_user_id.is_not(None),
            ),
        )
        if target_id is not None:
            query = query.filter(ManagedAgent.id == target_id)
        if after_id is not None:
            query = query.filter(ManagedAgent.id > after_id)
        return query.order_by(ManagedAgent.id).limit(limit).all()

    def governed_owner_ids(
        self,
        db: Session,
        *,
        account_id: UUID | str,
        user_ids: Sequence[UUID],
    ) -> set[UUID]:
        """Return candidate owners with an active agent in this account."""
        if not user_ids:
            return set()
        rows = (
            db.query(models.ManagedAgent.owner_user_id)
            .filter(
                models.ManagedAgent.account_id == account_id,
                models.ManagedAgent.owner_user_id.in_(set(user_ids)),
                models.ManagedAgent.lifecycle_state == "active",
            )
            .distinct()
            .all()
        )
        return {row.owner_user_id for row in rows if row.owner_user_id is not None}

    def record_mcp_call(
        self,
        db: Session,
        *,
        account_id: str,
        agent_id: str,
        api_key_id: str | None,
        succeeded: bool,
        elapsed_ms: int | None,
    ) -> None:
        """Record one completed MCP request without retaining arguments or results."""
        now = _utc_now().replace(tzinfo=None)
        usage_id = uuid4()
        db.add(
            ApiUsage(
                id=usage_id,
                account_id=UUID(account_id),
                api_key_id=UUID(api_key_id) if api_key_id else None,
                action_type=_MCP_USAGE,
                endpoint="/mcp",
                method="POST",
                runtime_principal_type="managed_agent",
                runtime_principal_id=agent_id,
                status_code=200 if succeeded else 502,
                duration=(elapsed_ms or 0) / 1000,
                timestamp=now,
            )
        )
        # Increment atomically in the same transaction. Concurrent completions
        # can arrive out of order, so only the newest updates the timestamp.
        total = models.AgentUsageTotal
        statement = insert(total).values(
            account_id=UUID(account_id),
            principal_type=_MCP_USAGE,
            principal_id=agent_id,
            session_id=None,
            request_count=1,
            success_count=int(succeeded),
            error_count=int(not succeeded),
            last_request_at=now,
            last_usage_id=usage_id,
        )
        db.execute(
            statement.on_conflict_do_update(
                constraint="uq_agent_usage_total_scope",
                set_={
                    "request_count": total.request_count + 1,
                    "success_count": total.success_count + int(succeeded),
                    "error_count": total.error_count + int(not succeeded),
                    "last_request_at": func.greatest(total.last_request_at, now),
                    "last_usage_id": case(
                        (total.last_request_at <= now, usage_id),
                        else_=total.last_usage_id,
                    ),
                    "updated_at": func.now(),
                },
            )
        )

    def has_recorded_usage(self, db: Session, *, agent: ManagedAgent) -> bool:
        """Tell whether any request was ever recorded for the agent.

        Usage counts when it was authenticated by a key bound to the agent or
        attributed to the agent's durable runtime principal. Sibling registry
        entries can share a principal; that errs towards "has usage".

        Args:
            db: Database session.
            agent: The managed agent.

        Returns:
            True when at least one usage row exists.
        """
        account_id = str(agent.account_id)
        by_principal = (
            db.query(ApiUsage.id)
            .filter(
                ApiUsage.account_id == account_id,
                ApiUsage.runtime_principal_type == agent.session_source_type,
                ApiUsage.runtime_principal_id == agent.session_source_id,
            )
            .first()
        )
        if by_principal is not None:
            return True
        key = models.ApiKey
        by_key = (
            db.query(ApiUsage.id)
            .join(key, key.id == ApiUsage.api_key_id)
            .filter(
                ApiUsage.account_id == account_id,
                key.account_id == account_id,
                key.context_data.op("->>")("managed_agent_id") == str(agent.id),
            )
            .first()
        )
        return by_key is not None

    def remove_registry_entry(
        self, db: Session, *, agent: ManagedAgent, commit: bool = True
    ) -> None:
        """Delete a resolved registry entry, allowing an atomic audited removal."""
        db.delete(agent)
        if commit:
            db.commit()
        else:
            db.flush()

    def get_visible_target(self, db: Session, *, account_id: Any, agent_id: Any) -> Any:
        """Resolve an own or currently shared target for execution only."""
        from preloop.models.crud.resource_share import crud_resource_share

        own = self.get_for_account(
            db, account_id=str(account_id), agent_id=str(agent_id)
        )
        if own is not None:
            return own
        return crud_resource_share.visible_resource(
            db,
            account_id=account_id,
            resource_type="managed_agent",
            resource_id=agent_id,
        )

    def get_for_note_session(
        self, db: Session, *, account_id: str, runtime_session: models.RuntimeSession
    ) -> Optional[ManagedAgent]:
        """Resolve a note session's agent using its durable runtime identity.

        Native runs have their own session rows while the managed agent
        pointer names only its latest run. Resolve older and concurrent runs
        by principal too, always within the target account.
        """
        if str(runtime_session.account_id) != str(account_id):
            return None
        agent = getattr(runtime_session, "managed_agent", None)
        if agent is not None and str(agent.account_id) == str(account_id):
            return agent
        principal_type = runtime_session.runtime_principal_type
        principal_id = runtime_session.runtime_principal_id
        if not principal_type or not principal_id:
            return None
        if principal_type == "managed_agent":
            try:
                UUID(principal_id)
            except (ValueError, TypeError, AttributeError):
                return None
            return self.get_for_account(
                db, account_id=account_id, agent_id=principal_id
            )
        agent = self.get_by_source(
            db,
            account_id=account_id,
            session_source_type=principal_type,
            session_source_id=principal_id,
        )
        if agent is None and ":" in principal_id:
            agent = self.get_by_source(
                db,
                account_id=account_id,
                session_source_type=principal_type,
                session_source_id=principal_id.split(":", 1)[0],
            )
        return agent

    def get_by_source(
        self,
        db: Session,
        *,
        account_id: str,
        session_source_type: str,
        session_source_id: str,
    ) -> Optional[ManagedAgent]:
        """Look up one agent by its durable source identity, deterministically.

        A unique constraint normally keeps one row per
        ``(account, source_type, source_id)``, but sibling rows do exist in
        the field (rekey/merge races, databases restored from older dumps).
        An unordered ``.first()`` let a stale archived sibling shadow the live
        agent, which nondeterministically blocked runtime token issuance and
        broke key-to-agent resolution on the gateway auth path. Resolution is
        therefore explicit: most usable lifecycle first (active, then the
        resumable suspended, then decommissioned, then anything unrecognised),
        then most recent.

        Args:
            db: Database session.
            account_id: Account that owns the agent.
            session_source_type: Durable principal type.
            session_source_id: Durable principal id.

        Returns:
            The best-matching managed agent, or None when there is no match.
        """
        # Unknown states sort last, not between suspended and decommissioned:
        # an unrecognised value is the one case where we know least, so it must
        # never win over a state we do understand.
        lifecycle_rank = case(
            (self.model.lifecycle_state == "active", 0),
            (self.model.lifecycle_state == "suspended", 1),
            (self.model.lifecycle_state == "decommissioned", 2),
            else_=99,
        )
        return (
            db.query(self.model)
            .filter(
                self.model.account_id == account_id,
                self.model.session_source_type == session_source_type,
                self.model.session_source_id == session_source_id,
            )
            .order_by(
                lifecycle_rank.asc(),
                self.model.created_at.desc(),
                self.model.id.desc(),
            )
            .first()
        )

    def list_by_kind(
        self,
        db: Session,
        *,
        account_id: str,
        agent_kind: str,
        active_only: bool = True,
    ) -> list[ManagedAgent]:
        """Return the account's managed agents of one kind, newest first.

        Used by usage ingest to resolve the default attribution target when
        the caller does not name an agent explicitly. By default only
        rows with ``lifecycle_state == "active"`` are returned so archived
        duplicates do not trip ambiguity errors.

        Args:
            db: Database session.
            account_id: Account that owns the agents.
            agent_kind: Normalized agent kind (for example ``"cursor"``).
            active_only: When True (default), keep only
                ``lifecycle_state == "active"`` rows.

        Returns:
            Matching managed agents ordered by ``created_at`` descending.
        """
        query = db.query(self.model).filter(
            self.model.account_id == account_id,
            self.model.agent_kind == agent_kind,
        )
        if active_only:
            query = query.filter(self.model.lifecycle_state == "active")
        return query.order_by(self.model.created_at.desc()).all()

    def get_for_account(
        self,
        db: Session,
        *,
        account_id: str,
        agent_id: str,
        for_update: bool = False,
    ) -> Optional[ManagedAgent]:
        """Return one managed agent scoped to the given account.

        Args:
            db: Database session.
            account_id: Account the agent must belong to.
            agent_id: Identifier of the agent to load.
            for_update: Take a row lock (``SELECT ... FOR UPDATE``) so the
                caller can read ``lifecycle_state``, decide on it, and write
                without a concurrent operator action landing in between. Only
                meaningful inside a transaction that commits afterwards.

        Returns:
            The managed agent, or ``None`` when no such agent exists.
        """
        parsed_id = parse_id(agent_id)
        if parsed_id is None:
            return None
        query = db.query(self.model).filter(
            self.model.account_id == account_id, self.model.id == parsed_id
        )
        if for_update:
            query = query.with_for_update()
        return query.first()

    def existing_ids_for_account(
        self, db: Session, *, account_id: str, agent_ids: Sequence[str]
    ) -> set[str]:
        """Return which of ``agent_ids`` still name an agent in the account.

        Args:
            db: Database session.
            account_id: Account the agents must belong to.
            agent_ids: Candidate agent ids; values that are not UUIDs are
                ignored.

        Returns:
            The subset of ``agent_ids`` (as given) that exist in the account.
        """
        parsed: dict[UUID, str] = {}
        for agent_id in agent_ids:
            try:
                parsed[UUID(str(agent_id))] = agent_id
            except ValueError:
                continue
        if not parsed:
            return set()
        rows = (
            db.query(self.model.id)
            .filter(
                self.model.account_id == account_id,
                self.model.id.in_(list(parsed)),
            )
            .all()
        )
        return {parsed[row.id] for row in rows if row.id in parsed}

    def latest_merge_into_at(
        self, db: Session, *, account_id: str, survivor_id: str
    ) -> Optional[datetime]:
        """Return when the most recent duplicate was merged into an agent.

        A merge tags the duplicate with ``merged_into`` and ``merged_at``.
        ``merged_at`` is the merge time. Duplicates merged before that tag
        existed fall back to ``lifecycle_updated_at``, which the merge also
        stamped but a later lifecycle write can move.

        Args:
            db: Database session.
            account_id: Account the agents belong to.
            survivor_id: Agent that absorbed the duplicates.

        Returns:
            The latest merge time, or ``None`` when nothing was merged in.
        """
        merged_at = func.coalesce(
            cast(self.model.tags["merged_at"].astext, DateTime(timezone=True)),
            func.timezone("UTC", self.model.lifecycle_updated_at),
        )
        return (
            db.query(func.max(merged_at))
            .filter(
                self.model.account_id == account_id,
                self.model.tags["merged_into"].astext == str(survivor_id),
            )
            .scalar()
        )

    def touch_last_seen_for_principal(
        self,
        db: Session,
        *,
        account_id: Any,
        session_source_type: str,
        session_source_id: str,
        runtime_session_id: Optional[Any] = None,
        observed_at: datetime,
        control_session_mode: Optional[str] = None,
        control_heartbeat_at: Optional[datetime] = None,
        control_reachable_session_ids: Optional[Sequence[Any]] = None,
        commit: bool = False,
    ) -> Optional[ManagedAgent]:
        """Update last-seen timestamp for one durable managed agent.

        ``control_reachable_session_ids`` replaces the stored list of native
        session ids the plugin can drive when given (None leaves it alone).
        Non-string and blank entries are dropped, duplicates collapse, and
        the list is capped at ``CONTROL_REACHABLE_SESSION_IDS_CAP``.

        ``control_heartbeat_at`` is passed only by the Agent Control
        WebSocket. It is a separate column from ``last_seen_at`` because
        enrollment and gateway traffic stamp that one too, and presence has to
        mean "the plugin is connected", not "this agent did something".
        """
        db_obj = self.get_by_source(
            db,
            account_id=str(account_id),
            session_source_type=session_source_type,
            session_source_id=session_source_id,
        )
        if db_obj is None:
            return None
        if db_obj.lifecycle_state != "active":
            return db_obj
        db_obj.last_seen_at = observed_at
        if control_heartbeat_at is not None:
            db_obj.control_last_heartbeat_at = control_heartbeat_at
        if control_session_mode in {"local", "remote", "queued"}:
            db_obj.control_session_mode = control_session_mode
        if control_reachable_session_ids is not None:
            db_obj.control_reachable_session_ids = normalize_reachable_session_ids(
                control_reachable_session_ids
            )
        if runtime_session_id is not None:
            db_obj.runtime_session_id = runtime_session_id
        db.add(db_obj)
        if commit:
            db.commit()
            db.refresh(db_obj)
        else:
            db.flush()
        return db_obj

    def update_operator_state(
        self,
        db: Session,
        *,
        account_id: str,
        agent_id: str,
        owner_user_id: Any = None,
        set_owner: bool = False,
        display_name: Optional[str] = None,
        set_display_name: bool = False,
        lifecycle_state: Optional[str] = None,
        lifecycle_reason: Optional[str] = None,
        tags: Optional[dict[str, str]] = None,
        set_tags: bool = False,
        others_may_start_sessions: Optional[str] = None,
        retain_subscription_ownership: bool = False,
        commit: bool = True,
    ) -> Optional[ManagedAgent]:
        """Update ownership and lifecycle controls for one managed agent.

        Raises:
            ValueError: If ``lifecycle_state`` is not a recognised state.
        """
        if (
            lifecycle_state is not None
            and lifecycle_state not in MANAGED_AGENT_LIFECYCLE_STATES
        ):
            raise ValueError(
                f"Invalid managed agent lifecycle_state {lifecycle_state!r}; "
                f"expected one of {sorted(MANAGED_AGENT_LIFECYCLE_STATES)}"
            )
        if lifecycle_state is not None:
            from .billing import billing

            with db.no_autoflush:
                billing.lock_account(db, str(account_id))
                db_obj = (
                    db.query(self.model)
                    .filter(
                        self.model.account_id == account_id, self.model.id == agent_id
                    )
                    .with_for_update()
                    .populate_existing()
                    .one_or_none()
                )
        else:
            db_obj = self.get_for_account(db, account_id=account_id, agent_id=agent_id)
        if db_obj is None:
            return None
        if lifecycle_state == "active" and db_obj.lifecycle_state != "active":
            from .capacity import authorize_capacity

            authorize_capacity(db, str(account_id), "agents")
        now = _utc_now()
        if set_owner:
            db_obj.owner_user_id = owner_user_id
        if set_display_name and display_name is not None:
            db_obj.display_name = display_name.strip()
            db_obj.name_is_default = False
        if others_may_start_sessions is not None:
            if others_may_start_sessions not in {"ask_me", "allow", "deny"}:
                raise ValueError("Invalid session consent mode")
            db_obj.others_may_start_sessions = others_may_start_sessions
        if set_tags and tags is not None:
            db_obj.tags = tags
        if lifecycle_state is not None:
            if lifecycle_state != db_obj.lifecycle_state:
                db_obj.retains_subscription_ownership = (
                    retain_subscription_ownership
                    and lifecycle_state == "decommissioned"
                    and db_obj.lifecycle_state == "active"
                )
            db_obj.lifecycle_state = lifecycle_state
            # Reset deliberately, including to None. lifecycle_reason explains
            # the CURRENT state, alongside lifecycle_updated_at; carrying a
            # previous transition's reason forward would label a resumed agent
            # with the reason it was paused.
            db_obj.lifecycle_reason = lifecycle_reason
            db_obj.lifecycle_updated_at = now
            # Only the terminal state unbinds the runtime session. Pausing is
            # reversible and every auth path rejects non-active agents on each
            # request, so dropping the binding here would just make resume
            # unable to restore the agent to its previous state.
            if lifecycle_state != "active":
                db_obj.control_connection_id = None
                db_obj.control_last_heartbeat_at = None
                db_obj.control_session_mode = None
            if lifecycle_state == "decommissioned":
                from .upstream_connections import clear_machine

                clear_machine(db, agent_id=db_obj.id)
                db_obj.runtime_session_id = None
        db.add(db_obj)
        if commit:
            db.commit()
            db.refresh(db_obj)
        else:
            db.flush()
        return db_obj

    def clear_runtime_session_binding(
        self,
        db: Session,
        *,
        account_id: str,
        session_source_type: str,
        session_source_id: str,
        runtime_session_id: Optional[Any] = None,
        commit: bool = False,
    ) -> Optional[ManagedAgent]:
        """Clear the active runtime-session binding for one managed agent."""
        db_obj = self.get_by_source(
            db,
            account_id=account_id,
            session_source_type=session_source_type,
            session_source_id=session_source_id,
        )
        if db_obj is None:
            return None
        if runtime_session_id is not None and str(db_obj.runtime_session_id) != str(
            runtime_session_id
        ):
            return db_obj
        db_obj.runtime_session_id = None
        db.add(db_obj)
        if commit:
            db.commit()
            db.refresh(db_obj)
        else:
            db.flush()
        return db_obj

    def clear_control_heartbeat(
        self,
        db: Session,
        *,
        account_id: str,
        session_source_type: str,
        session_source_id: str,
        not_newer_than: datetime,
        commit: bool = False,
    ) -> Optional[ManagedAgent]:
        """Drop the presence heartbeat when a control socket closes cleanly.

        Without this the badge would keep saying online for the length of the
        presence window after somebody quits their agent. ``not_newer_than``
        is the last heartbeat this connection wrote: if the stored value has
        moved past it the plugin already reconnected (possibly to another api
        replica), and this late close must not report it offline.
        """
        db_obj = self.get_by_source(
            db,
            account_id=account_id,
            session_source_type=session_source_type,
            session_source_id=session_source_id,
        )
        if db_obj is None:
            return None
        stored = db_obj.control_last_heartbeat_at
        if stored is not None:
            if stored.tzinfo is None:
                stored = stored.replace(tzinfo=UTC)
            if stored > not_newer_than:
                return db_obj
        db_obj.control_last_heartbeat_at = None
        db_obj.control_session_mode = None
        db.add(db_obj)
        if commit:
            db.commit()
            db.refresh(db_obj)
        else:
            db.flush()
        return db_obj

    def upsert_from_runtime_session(
        self,
        db: Session,
        *,
        account_id: Any,
        runtime_session_id: Any,
        session_source_type: str,
        session_source_id: str,
        display_name: str,
        session_reference: Optional[str] = None,
        managed_mcp_servers: Optional[list[str]] = None,
        enrolled_via: str = "runtime_session_token",
        last_seen_at: Optional[datetime] = None,
        owner_user_id: Any = None,
        enrollment_hostname: Optional[str] = None,
        enrollment_os_user: Optional[str] = None,
        use_default_name: bool = False,
        identity_derivation: Optional[str] = None,
        agent_kind: Optional[str] = None,
    ) -> ManagedAgent:
        """Create or update one registry entry from a runtime-session token flow.

        ``owner_user_id`` (the enrolling user) is set on create and backfilled on
        update only when the agent has no owner yet, so a manually assigned owner
        is never overwritten. This owner drives per-user cost attribution and
        per-user budgets.

        ``agent_kind`` lets a newer CLI declare the product it is enrolling
        (``cursor``) while keeping the transport ``session_source_type``
        (``desktop_agent``) that the v2 principal id is derived from, so the
        agent's identity is preserved. On update the stored kind is only
        refined, never reset to the generic transport value, so an older CLI
        re-enrolling an agent cannot regress a known product kind.
        """
        from .agent_name import allocate_agent_name
        from .expected_device import crud_expected_device

        host = short_hostname(enrollment_hostname) if use_default_name else None
        if host:
            crud_expected_device.lock_account(db, account_id=account_id)
        db_obj = self.get_by_source(
            db,
            account_id=str(account_id),
            session_source_type=session_source_type,
            session_source_id=session_source_id,
        )
        normalized_servers = list(dict.fromkeys(managed_mcp_servers or []))
        observed_at = last_seen_at or _utc_now()

        if db_obj is None:
            from .capacity import authorize_capacity

            authorize_capacity(db, str(account_id), "agents")
            kind = normalize_managed_agent_kind(
                session_source_type, agent_kind=agent_kind
            )
            if host:
                display_name = allocate_agent_name(
                    db,
                    account_id=account_id,
                    kind=kind,
                    host=host,
                    os_user=enrollment_os_user,
                )
            db_obj = ManagedAgent(
                account_id=account_id,
                runtime_session_id=runtime_session_id,
                agent_kind=kind,
                session_source_type=session_source_type,
                session_source_id=session_source_id,
                session_reference=session_reference,
                enrollment_hostname=host or enrollment_hostname,
                enrollment_os_user=enrollment_os_user,
                name_is_default=bool(host),
                identity_derivation=identity_derivation,
                display_name=display_name,
                enrolled_via=enrolled_via,
                managed_mcp_servers=normalized_servers,
                owner_user_id=owner_user_id,
                lifecycle_state="active",
                lifecycle_reason=None,
                lifecycle_updated_at=observed_at,
                last_seen_at=observed_at,
            )
            db.add(db_obj)
            db.flush()
            return db_obj

        db_obj.runtime_session_id = runtime_session_id
        if should_refine_agent_kind(
            db_obj.agent_kind,
            session_source_type=session_source_type,
            agent_kind=agent_kind,
        ):
            db_obj.agent_kind = normalize_managed_agent_kind(
                session_source_type, agent_kind=agent_kind
            )
        # Preserve operator renames on reuse; only fill an empty display name.
        if not (db_obj.display_name or "").strip():
            db_obj.display_name = display_name
        db_obj.enrolled_via = enrolled_via
        db_obj.last_seen_at = observed_at
        if session_reference is not None:
            db_obj.session_reference = session_reference
        if enrollment_hostname is not None:
            db_obj.enrollment_hostname = (
                short_hostname(enrollment_hostname)
                if db_obj.name_is_default
                else enrollment_hostname
            )
        if enrollment_os_user is not None:
            db_obj.enrollment_os_user = enrollment_os_user
        if identity_derivation is not None:
            db_obj.identity_derivation = identity_derivation
        if owner_user_id is not None and db_obj.owner_user_id is None:
            db_obj.owner_user_id = owner_user_id
        db_obj.managed_mcp_servers = normalized_servers
        db.add(db_obj)
        db.flush()
        return db_obj

    def create_custom_agent(
        self,
        db: Session,
        *,
        account_id: Any,
        display_name: str,
        description: Optional[str] = None,
        owner_user_id: Any = None,
        agent_kind: Optional[str] = None,
        commit: bool = True,
        tool_set_id: UUID | None = None,
    ) -> ManagedAgent:
        """Register a custom managed agent the discovery CLI cannot find.

        Custom agents never connect through a runtime session, so they are
        given a generated ``session_source_id`` (``custom_<token>``) under the
        reserved ``custom`` source type. Because the id is random it can never
        collide with the real local-config source ids that ``preloop agents
        discover`` keys off, so a later discovery run will not be deduped
        against this row.

        ``agent_kind`` records which product the agent is (``cursor``) so
        API-created agents are no longer indistinguishable from genuinely
        bespoke ones. The ``custom`` ``session_source_type`` is kept regardless:
        it drives the generated-id/dedupe contract above and is part of the v2
        principal-id fingerprint, so it must not vary with the declared kind.

        Args:
            db: Active database session.
            account_id: Owning account identifier.
            display_name: Operator-facing name for the agent.
            description: Optional free-form description; stored under ``tags``.
            owner_user_id: User credited as the agent owner.
            agent_kind: Optional product kind; defaults to ``custom``.
            tool_set_id: Optional assigned MCP surface.
            commit: Whether to commit the transaction.

        Returns:
            The newly created ManagedAgent row.
        """
        from .capacity import authorize_capacity

        authorize_capacity(db, str(account_id), "agents")
        now = _utc_now()
        normalized_name = display_name.strip()
        session_source_id = f"custom_{secrets.token_urlsafe(16)}"
        tags: dict[str, str] = {}
        if description and description.strip():
            tags["description"] = description.strip()
        db_obj = ManagedAgent(
            account_id=account_id,
            runtime_session_id=None,
            agent_kind=normalize_managed_agent_kind("custom", agent_kind=agent_kind),
            session_source_type="custom",
            session_source_id=session_source_id,
            session_reference=None,
            display_name=normalized_name,
            enrolled_via="operator_registration",
            managed_mcp_servers=[],
            owner_user_id=owner_user_id,
            tool_set_id=tool_set_id,
            tags=tags,
            lifecycle_state="active",
            lifecycle_reason=None,
            lifecycle_updated_at=now,
            last_seen_at=now,
        )
        db.add(db_obj)
        if commit:
            db.commit()
            db.refresh(db_obj)
        else:
            db.flush()
        return db_obj

    def upsert_external_agent(
        self,
        db: Session,
        *,
        account_id: Any,
        session_source_type: str,
        session_source_id: str,
        agent_kind: str,
        display_name: str,
        enrollment_hostname: Optional[str] = None,
        enrollment_os_user: Optional[str] = None,
        use_default_name: bool = False,
        tags: Optional[dict[str, str]] = None,
        commit: bool = True,
    ) -> ManagedAgent:
        """Record an agent that an external runtime reports, once per identity.

        An external runtime (for example a Copilot Studio threat detection
        callback) names the agent on every call. The first call inserts one
        row under ``(account, session_source_type, session_source_id)`` with
        ``enrolled_via="external_runtime"``; later calls only refresh
        ``last_seen_at`` and the display name. Only the first insert counts
        against the account's agent capacity, so an account at its limit
        keeps the agents it already has. Two concurrent first calls end with
        one row: the loser of the insert adopts the winner's row.

        Args:
            db: Database session.
            account_id: Owning account.
            session_source_type: Runtime that reports the agent.
            session_source_id: Agent identity inside that runtime.
            agent_kind: Product kind shown in the agent list.
            display_name: Operator-facing name; blank keeps the stored one.
            enrollment_hostname: Host reported by a machine-local agent.
            enrollment_os_user: OS user that reported the agent.
            use_default_name: Generate a name on insert and preserve it on reuse.
            tags: Tags merged into the stored tags.
            commit: Commit the transaction (otherwise flush).

        Returns:
            The managed agent row.

        Raises:
            Exception: Whatever the edition's capacity authorizer raises when
                a new agent would exceed the plan (none in the open edition).
        """
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        from .agent_name import allocate_agent_name
        from .capacity import authorize_capacity

        now = _utc_now()
        name = (display_name or "").strip()[:255]
        existing = self.get_by_source(
            db,
            account_id=str(account_id),
            session_source_type=session_source_type,
            session_source_id=session_source_id,
        )
        if existing is None:
            try:
                authorize_capacity(db, str(account_id), "agents")
            except Exception:
                # A concurrent first call may have inserted the agent while
                # this one waited on the capacity lock: adopt it, since only
                # a new agent counts against capacity.
                existing = self.get_by_source(
                    db,
                    account_id=str(account_id),
                    session_source_type=session_source_type,
                    session_source_id=session_source_id,
                )
                if existing is None:
                    raise
        if existing is None:
            kind = normalize_managed_agent_kind(
                session_source_type, agent_kind=agent_kind
            )
            host = short_hostname(enrollment_hostname) if use_default_name else None
            if host:
                name = allocate_agent_name(
                    db,
                    account_id=account_id,
                    kind=kind,
                    host=host,
                    os_user=enrollment_os_user,
                )
            stmt = (
                pg_insert(ManagedAgent)
                .values(
                    account_id=account_id,
                    runtime_session_id=None,
                    agent_kind=kind,
                    enrollment_hostname=host,
                    enrollment_os_user=enrollment_os_user,
                    name_is_default=bool(host) if use_default_name else None,
                    session_source_type=session_source_type,
                    session_source_id=session_source_id,
                    display_name=name or session_source_id[:255],
                    enrolled_via="external_runtime",
                    managed_mcp_servers=[],
                    tags=dict(tags or {}),
                    lifecycle_state="active",
                    lifecycle_updated_at=now,
                    last_seen_at=now,
                )
                .on_conflict_do_nothing(constraint="uq_managed_agent_account_source")
            )
            db.execute(stmt)
            db.flush()
            existing = self.get_by_source(
                db,
                account_id=str(account_id),
                session_source_type=session_source_type,
                session_source_id=session_source_id,
            )
            if existing is None:  # pragma: no cover - insert or conflict wins
                raise RuntimeError("External agent row was not created")
        else:
            existing.last_seen_at = now
            if name and not use_default_name and existing.display_name != name:
                existing.display_name = name
            if tags:
                existing.tags = {**(existing.tags or {}), **tags}
        if commit:
            db.commit()
            db.refresh(existing)
        else:
            db.flush()
        return existing

    def list_for_account(
        self,
        db: Session,
        *,
        account_id: str,
        query: Optional[str] = None,
        name_only: bool = False,
        agent_kind: Optional[str] = None,
        last_seen_after: Optional[datetime] = None,
        status: str = "all",
        tags: Optional[dict[str, str]] = None,
        owner_username: Optional[str] = None,
        owner: Optional[str] = None,
        limit: Optional[int] = 20,
        offset: int = 0,
        page_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """List managed agents with runtime-session and gateway usage summary.

        ``limit=None`` returns every matching agent, in the same stable order.
        ``owner_username`` matches the login name only. ``owner`` is what a
        person types: a username, an email or the name the page shows.
        """
        base_query = (
            db.query(self.model)
            .outerjoin(
                RuntimeSession, self.model.runtime_session_id == RuntimeSession.id
            )
            .outerjoin(User, self.model.owner_user_id == User.id)
        )
        from preloop.plugins.account_hooks import (
            VISIBLE_MANAGED_AGENT,
            extra_visible_ids,
        )

        shared_ids = {
            str(shared)
            for shared in extra_visible_ids(db, account_id, VISIBLE_MANAGED_AGENT)
        }
        if shared_ids:
            # Agents another account shares here (account hook H3).
            base_query = base_query.filter(
                or_(
                    self.model.account_id == account_id,
                    self.model.id.in_(list(shared_ids)),
                )
            )
        else:
            base_query = base_query.filter(self.model.account_id == account_id)

        if page_ids is None:
            from .claude_org_seat import visible_agent_identity

            base_query = base_query.filter(visible_agent_identity(account_id))

        name = (
            NameSearch(self.model.display_name, query) if query and name_only else None
        )
        if name:
            base_query = base_query.filter(name.matches)
        elif query:
            normalized_query = f"%{' '.join(query.strip().split())}%"
            base_query = base_query.filter(
                or_(
                    self.model.display_name.ilike(normalized_query),
                    self.model.session_source_type.ilike(normalized_query),
                    self.model.session_source_id.ilike(normalized_query),
                    self.model.session_reference.ilike(normalized_query),
                )
            )
        if agent_kind:
            if "," in agent_kind:
                kinds = [k.strip() for k in agent_kind.split(",") if k.strip()]
                base_query = base_query.filter(self.model.agent_kind.in_(kinds))
            else:
                base_query = base_query.filter(self.model.agent_kind == agent_kind)
        if last_seen_after:
            last_seen_utc = (
                last_seen_after.astimezone(UTC).replace(tzinfo=None)
                if last_seen_after.tzinfo
                else last_seen_after
            )
            base_query = base_query.filter(self.model.last_seen_at >= last_seen_utc)
        if owner_username:
            base_query = base_query.filter(User.username == owner_username)
        if owner:
            base_query = base_query.filter(
                self.model.owner_user_id.in_(members_called(account_id, owner))
            )
        if tags:
            base_query = base_query.filter(self.model.tags.contains(tags))
        if status == "active":
            base_query = base_query.filter(
                self.model.lifecycle_state == "active",
                RuntimeSession.id.isnot(None),
                RuntimeSession.ended_at.is_(None),
            )
        elif status == "ended":
            base_query = base_query.filter(
                or_(
                    RuntimeSession.ended_at.isnot(None),
                    self.model.lifecycle_state.in_(["suspended", "decommissioned"]),
                )
            )

        if page_ids is not None:
            base_query = base_query.filter(self.model.id.in_(page_ids))
        stored_ready = _stored_totals_ready(db)
        total = base_query.count() if page_ids is None else len(page_ids)

        # Rank with indexed gateway and MCP timestamps, then aggregate only
        # the page's principals. Joining api_usage for every
        # agent and grouping on every column before the LIMIT made the cost
        # follow the account's whole gateway history (#1694).
        last_gateway = (
            db.query(func.max(ApiUsage.timestamp))
            .filter(
                ApiUsage.runtime_session_id == self.model.runtime_session_id,
                ApiUsage.action_type == "model_gateway",
            )
            .correlate(self.model)
            .scalar_subquery()
        )
        if stored_ready:
            stored = models.AgentUsageTotal
            last_gateway = (
                db.query(func.max(stored.last_request_at))
                .filter(
                    stored.account_id == self.model.account_id,
                    stored.session_id == self.model.runtime_session_id,
                )
                .correlate(self.model)
                .scalar_subquery()
            )
        if name:
            base_query = base_query.order_by(name.exact_first)
        tool_total = models.AgentUsageTotal
        last_tool = (
            select(tool_total.last_request_at)
            .where(
                tool_total.account_id == self.model.account_id,
                tool_total.principal_type == _MCP_USAGE,
                tool_total.principal_id == cast(self.model.id, String),
                tool_total.session_id.is_(None),
            )
            .correlate(self.model)
            .scalar_subquery()
        )
        last_request = func.greatest(last_gateway, last_tool)
        page = (
            base_query.with_entities(
                self.model.id,
                self.model.runtime_session_id,
                self.model.owner_user_id,
                self.model.others_may_start_sessions,
                self.model.agent_kind,
                self.model.display_name,
                select(models.ToolSet.name)
                .where(models.ToolSet.id == self.model.tool_set_id)
                .correlate(self.model)
                .scalar_subquery()
                .label("tool_set_name"),
                self.model.session_source_type,
                self.model.session_source_id,
                self.model.session_reference,
                self.model.enrollment_hostname,
                self.model.name_is_default,
                self.model.identity_derivation,
                self.model.enrolled_via,
                self.model.managed_mcp_servers,
                self.model.lifecycle_state,
                self.model.lifecycle_reason,
                self.model.lifecycle_updated_at,
                self.model.last_seen_at,
                self.model.control_session_mode,
                self.model.control_last_heartbeat_at,
                self.model.tags,
                User.username.label("owner_username"),
                member_label(User).label("owner_display_name"),
                User.email.label("owner_email"),
                _owner_claimed(self.model).label("owner_claimed"),
                RuntimeSession.started_at,
                RuntimeSession.last_activity_at,
                RuntimeSession.ended_at,
                RuntimeSession.turn_state,
                RuntimeSession.turn_started_at,
                RuntimeSession.turn_ended_at,
                RuntimeSession.turn_interrupted,
                last_request.label("last_request_at"),
            )
            .order_by(
                func.coalesce(
                    last_request,
                    RuntimeSession.last_activity_at,
                    self.model.last_seen_at,
                    self.model.created_at,
                ).desc(),
                self.model.id.desc(),
            )
            .limit(limit)
            .offset(offset)
            .all()
        )
        rows = [
            _PageRow(
                **row._asdict(),
                # Both usage sources have non-null timestamps. The ranking
                # probe already tells us whether the bound session had traffic.
                request_count=int(row.last_request_at is not None),
                # Overwritten below from the principal-scoped aggregates.
                estimated_cost=0.0,
                latest_model_alias=None,
                latest_provider_name=None,
            )
            for row in page
        ]

        principals = [(row.session_source_type, row.session_source_id) for row in rows]
        aggregates = _usage_aggregates_for_principals(
            db,
            account_id=account_id,
            principals=principals,
            # Until the online backfill is complete, keep the hotfix path:
            # metered totals without parsing historical subscription JSON.
            include_subscription_usage=False,
            use_stored_totals=stored_ready,
        )

        activity = _mcp_usage(db, account_id, [str(r.id) for r in page])
        items = []
        for row in rows:
            aggregate = _with_mcp_usage(
                aggregates.get(
                    (row.session_source_type, row.session_source_id),
                    _empty_usage_aggregate(),
                ),
                activity.get(str(row.id)),
            )
            # Status reads the agent's traffic in every session it owns, not
            # only the bound one the page query ranked (B-02).
            row.request_count = max(
                int(row.request_count or 0), aggregate["total_requests"]
            )
            row.last_request_at = _later(
                row.last_request_at, aggregate["last_request_at"]
            )
            summary = self._row_to_summary(row)
            if str(row.id) in shared_ids:
                from preloop.models.crud.resource_share import crud_resource_share

                agent = self.get(db, id=row.id)
                if agent is None:
                    continue
                public = crud_resource_share.public_projection(
                    db, resource_type="managed_agent", row=agent
                )
                items.append(public.model_dump(mode="json"))
                continue
            summary["total_requests"] = aggregate["total_requests"]
            summary["successful_requests"] = aggregate["successful_requests"]
            summary["failed_requests"] = aggregate["failed_requests"]
            summary["token_usage"] = _token_usage_from_aggregate(aggregate)
            summary["estimated_cost"] = priced_cost(aggregate)
            summary["cost_unpriced_requests"] = aggregate["unpriced_requests"]
            summary["subscription_usage"] = aggregate["subscription_usage"]
            summary["subscription_usage_computed"] = bool(
                aggregate.get("_stored_totals")
            )
            summary["latest_model_alias"] = aggregate["latest_model_alias"]
            summary["latest_provider_name"] = aggregate["latest_provider_name"]
            summary["last_request_at"] = aggregate["last_request_at"]
            items.append(summary)

        return {"total": total, "items": items}

    def activity_statuses(
        self, db: Session, *, account_id: str, agent_ids: Sequence[str]
    ) -> dict[str, str]:
        """Return the activity state of the account's own agents, without totals.

        The same state :meth:`list_for_account` returns, from the timestamps
        :func:`agent_activity_status` needs and nothing else. The sessions an
        agent owns are resolved only when they can still change the answer.

        Args:
            db: Active database session.
            account_id: Account that owns the agents.
            agent_ids: Agents to read. Agents of another account are left out.

        Returns:
            ``activity_status`` by agent id.
        """
        if not agent_ids:
            return {}
        stored = models.AgentUsageTotal
        ready = _stored_totals_ready(db)
        moment = stored.last_request_at if ready else ApiUsage.timestamp

        def newest(*conditions: Any) -> Any:
            return (
                select(func.max(moment))
                .where(*conditions)
                .correlate(self.model)
                .scalar_subquery()
            )

        if ready:
            bound = newest(
                stored.account_id == self.model.account_id,
                stored.session_id == self.model.runtime_session_id,
            )
            own = newest(
                stored.account_id == self.model.account_id,
                stored.principal_type == self.model.session_source_type,
                stored.principal_id == self.model.session_source_id,
            )
        else:
            bound = newest(
                ApiUsage.runtime_session_id == self.model.runtime_session_id,
                gateway_action_condition(),
            )
            own = newest(
                ApiUsage.account_id == self.model.account_id,
                ApiUsage.runtime_principal_type == self.model.session_source_type,
                ApiUsage.runtime_principal_id == self.model.session_source_id,
                gateway_action_condition(),
            )
        tools = (
            select(stored.last_request_at)
            .where(
                stored.account_id == self.model.account_id,
                stored.principal_type == _MCP_USAGE,
                stored.principal_id == cast(self.model.id, String),
                stored.session_id.is_(None),
            )
            .correlate(self.model)
            .scalar_subquery()
        )
        rows = db.execute(
            select(
                self.model.id,
                self.model.session_source_type,
                self.model.session_source_id,
                self.model.lifecycle_state,
                RuntimeSession.ended_at,
                RuntimeSession.last_activity_at,
                func.greatest(bound, own, tools).label("last_request_at"),
            )
            .outerjoin(
                RuntimeSession, self.model.runtime_session_id == RuntimeSession.id
            )
            .where(self.model.account_id == account_id, self.model.id.in_(agent_ids))
        ).all()
        now = _utc_now()

        def status(row: Any, last_request_at: Optional[datetime]) -> str:
            return agent_activity_status(
                lifecycle_state=row.lifecycle_state,
                ended_at=row.ended_at,
                last_activity_at=row.last_activity_at,
                last_request_at=last_request_at,
                has_traffic=last_request_at is not None,
                now=now,
            )

        states = {str(row.id): status(row, row.last_request_at) for row in rows}
        open_rows = [r for r in rows if states[str(r.id)] not in _SETTLED_ACTIVITY]
        elsewhere = _last_owned_session_requests(
            db,
            account_id=account_id,
            principals=[
                (r.session_source_type, r.session_source_id) for r in open_rows
            ],
            use_stored_totals=ready,
        )
        for row in open_rows:
            latest = elsewhere.get((row.session_source_type, row.session_source_id))
            states[str(row.id)] = status(row, _later(row.last_request_at, latest))
        return states

    def stored_usage_ready(self, db: Session) -> bool:
        """Return whether all-time totals can be read without raw requests."""
        return _stored_totals_ready(db)

    def stored_usage_figures(
        self, db: Session, *, account_id: str
    ) -> list[AgentUsageFigures]:
        """Return the all-time figures the agent list prints, for ordering it.

        Reads only the stored counters, with the ownership rules of the list.

        Args:
            db: Active database session.
            account_id: Account that owns the agents.

        Returns:
            One entry per agent of the account.
        """
        a = self.model
        rows = db.execute(
            select(a.id, a.owner_user_id, a.session_source_type, a.session_source_id)
            .where(a.account_id == account_id)
            .order_by(a.id)
        ).all()
        aggregates = _usage_aggregates_for_principals(
            db,
            account_id=account_id,
            principals=[(r.session_source_type, r.session_source_id) for r in rows],
            include_subscription_usage=False,
            use_stored_totals=True,
        )
        activity = _mcp_usage(db, account_id, [str(row.id) for row in rows])
        figures = []
        for row in rows:
            usage = _with_mcp_usage(
                aggregates.get(
                    (row.session_source_type, row.session_source_id),
                    _empty_usage_aggregate(),
                ),
                activity.get(str(row.id)),
            )
            spend = priced_cost(usage)
            figures.append(
                AgentUsageFigures(
                    agent_id=str(row.id),
                    owner_id=row.owner_user_id,
                    requests=usage["total_requests"],
                    tokens=usage["total_tokens"],
                    spend=spend,
                    unsubscribed=_without_subscriptions(spend, usage),
                )
            )
        return figures

    def session_ownership(
        self, db: Session, *, account_id: str, agent: ManagedAgent
    ) -> _AgentSessionOwnership:
        """Resolve the sessions one agent owns, once per request.

        The Agent detail reads its all-time summary, a windowed aggregate and
        the per-model rows; passing this to each keeps the session match (an
        account-scoped scan of runtime sessions) to one statement.
        """
        return _agent_session_ownership(
            db,
            account_id=account_id,
            principals=[(agent.session_source_type, agent.session_source_id)],
        )

    def get_summary_for_account(
        self,
        db: Session,
        *,
        account_id: str,
        agent_id: str,
        ownership: Optional[_AgentSessionOwnership] = None,
        include_usage: bool = True,
    ) -> Optional[dict[str, Any]]:
        """Return one managed agent summary with runtime and usage aggregates."""
        parsed_id = parse_id(agent_id)
        if parsed_id is None:
            return None
        query = (
            db.query(self.model)
            .outerjoin(
                RuntimeSession, self.model.runtime_session_id == RuntimeSession.id
            )
            .outerjoin(User, self.model.owner_user_id == User.id)
            .filter(self.model.account_id == account_id, self.model.id == parsed_id)
        )
        if include_usage:
            query = query.outerjoin(
                ApiUsage,
                and_(
                    ApiUsage.runtime_session_id == self.model.runtime_session_id,
                    ApiUsage.action_type == "model_gateway",
                ),
            )
        usage_columns = (
            [
                func.count(ApiUsage.id).label("request_count"),
                func.coalesce(func.sum(ApiUsage.estimated_cost), 0.0).label(
                    "estimated_cost"
                ),
                func.max(usage_alias(db, account_id)).label("latest_model_alias"),
                func.max(ApiUsage.provider_name).label("latest_provider_name"),
                func.max(ApiUsage.timestamp).label("last_request_at"),
            ]
            if include_usage
            else [
                literal_column("0").label("request_count"),
                literal_column("NULL").label("estimated_cost"),
                literal_column("NULL").label("latest_model_alias"),
                literal_column("NULL").label("latest_provider_name"),
                literal_column("NULL").label("last_request_at"),
            ]
        )
        row = (
            query.with_entities(
                self.model.id,
                self.model.runtime_session_id,
                self.model.owner_user_id,
                self.model.others_may_start_sessions,
                self.model.agent_kind,
                self.model.display_name,
                select(models.ToolSet.name)
                .where(models.ToolSet.id == self.model.tool_set_id)
                .correlate(self.model)
                .scalar_subquery()
                .label("tool_set_name"),
                self.model.session_source_type,
                self.model.session_source_id,
                self.model.session_reference,
                self.model.enrollment_hostname,
                self.model.name_is_default,
                self.model.identity_derivation,
                self.model.enrolled_via,
                self.model.managed_mcp_servers,
                self.model.lifecycle_state,
                self.model.lifecycle_reason,
                self.model.lifecycle_updated_at,
                self.model.last_seen_at,
                self.model.control_session_mode,
                self.model.control_last_heartbeat_at,
                self.model.tags,
                User.username.label("owner_username"),
                member_label(User).label("owner_display_name"),
                User.email.label("owner_email"),
                _owner_claimed(self.model).label("owner_claimed"),
                RuntimeSession.started_at,
                RuntimeSession.last_activity_at,
                RuntimeSession.ended_at,
                RuntimeSession.turn_state,
                RuntimeSession.turn_started_at,
                RuntimeSession.turn_ended_at,
                RuntimeSession.turn_interrupted,
                *usage_columns,
            )
            .group_by(
                self.model.id,
                self.model.runtime_session_id,
                self.model.owner_user_id,
                self.model.others_may_start_sessions,
                self.model.agent_kind,
                self.model.display_name,
                self.model.session_source_type,
                self.model.session_source_id,
                self.model.session_reference,
                self.model.enrollment_hostname,
                self.model.name_is_default,
                self.model.identity_derivation,
                self.model.enrolled_via,
                self.model.managed_mcp_servers,
                self.model.lifecycle_state,
                self.model.lifecycle_reason,
                self.model.lifecycle_updated_at,
                self.model.last_seen_at,
                self.model.control_session_mode,
                self.model.control_last_heartbeat_at,
                self.model.tags,
                User.id,
                User.username,
                User.email,
                RuntimeSession.started_at,
                RuntimeSession.last_activity_at,
                RuntimeSession.ended_at,
                RuntimeSession.turn_state,
                RuntimeSession.turn_started_at,
                RuntimeSession.turn_ended_at,
                RuntimeSession.turn_interrupted,
            )
            .first()
        )
        if row is None:
            return None
        if not include_usage:
            # Identity requires recency, not historical totals. Read only the
            # latest matching usage, preserving the same attribution rule as
            # aggregates (including per-run and unlabelled session traffic).
            ownership = ownership or _agent_session_ownership(
                db,
                account_id=account_id,
                principals=[(row.session_source_type, row.session_source_id)],
            )
            latest = _latest_gateway_usage_for_principal(
                db,
                account_id=account_id,
                principal_type=row.session_source_type,
                principal_id=row.session_source_id,
            )
            session_ids = ownership.sessions_by_principal.get(
                (row.session_source_type, row.session_source_id), []
            )
            session_latest = None
            if session_ids:
                # The principal wins ties. Only newer session traffic can
                # change recency, even if the latest call was internal.
                newer = [ApiUsage.timestamp > latest.last_request_at] if latest else []
                session_latest = (
                    db.query(
                        _agent_traffic_condition().label("own_call"),
                        usage_alias(db, account_id).label("latest_model_alias"),
                        ApiUsage.provider_name.label("latest_provider_name"),
                        ApiUsage.timestamp.label("last_request_at"),
                    )
                    .filter(
                        ApiUsage.runtime_session_id == _session_ids_param(session_ids),
                        *newer,
                        *_session_usage_filter(
                            account_id=account_id,
                            known_principals=ownership.known_principals,
                            start_date=None,
                            end_date=None,
                        ),
                    )
                    .order_by(ApiUsage.timestamp.desc(), ApiUsage.id.desc())
                    .first()
                )
            latest = session_latest or latest
            latest_fields = latest._asdict() if latest else {}
            # Only an internal call needs a second search for the agent's model.
            if latest is not None and not latest_fields.pop("own_call"):
                principal = (row.session_source_type, row.session_source_id)
                alias, provider = _latest_agent_models(
                    db,
                    account_id=account_id,
                    principals=[principal],
                    ownership=ownership,
                ).get(principal, (None, None))
                latest_fields["latest_model_alias"] = alias
                latest_fields["latest_provider_name"] = provider
            tool_activity = _mcp_usage(db, account_id, [agent_id]).get(agent_id)
            latest_tool = tool_activity.latest if tool_activity else None
            # Both timestamps are stored as naive UTC. Preserve the
            # identity endpoint's existing timestamp representation.
            if latest_tool is not None and (
                latest is None or latest_tool > latest.last_request_at
            ):
                latest_fields["last_request_at"] = latest_tool
            identity = _PageRow(
                **{
                    **row._asdict(),
                    "request_count": int(latest is not None or latest_tool is not None),
                    **latest_fields,
                }
            )
            summary = self._row_to_summary(identity)
            # Recency's existence flag is not a request total.
            summary["total_requests"] = 0
            summary["usage_computed"] = False
            summary["estimated_cost"] = None
            return summary
        aggregate = _usage_aggregate_for_principal(
            db,
            account_id=account_id,
            principal_type=row.session_source_type,
            principal_id=row.session_source_id,
            ownership=ownership,
            # All-time figures: the stored counters replace a live scan of
            # every api_usage row the agent ever wrote.
            use_stored_totals=_stored_totals_ready(db),
        )
        aggregate = _with_mcp_usage(
            aggregate, _mcp_usage(db, account_id, [agent_id]).get(agent_id)
        )
        row = _PageRow(
            **{
                **row._asdict(),
                "request_count": max(
                    int(row.request_count or 0), aggregate["total_requests"]
                ),
                "last_request_at": _later(
                    row.last_request_at, aggregate["last_request_at"]
                ),
            }
        )
        summary = self._row_to_summary(row)
        summary["total_requests"] = aggregate["total_requests"]
        summary["successful_requests"] = aggregate["successful_requests"]
        summary["failed_requests"] = aggregate["failed_requests"]
        summary["token_usage"] = _token_usage_from_aggregate(aggregate)
        summary["estimated_cost"] = priced_cost(aggregate)
        summary["cost_unpriced_requests"] = aggregate["unpriced_requests"]
        summary["subscription_usage"] = aggregate["subscription_usage"]
        summary["subscription_usage_computed"] = True
        summary["latest_model_alias"] = aggregate["latest_model_alias"]
        summary["latest_provider_name"] = aggregate["latest_provider_name"]
        summary["last_request_at"] = aggregate["last_request_at"]
        return summary

    def get_usage_aggregate_for_account(
        self,
        db: Session,
        *,
        account_id: str,
        agent_id: str,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        ownership: Optional[_AgentSessionOwnership] = None,
    ) -> Optional[dict[str, Any]]:
        """Return historical usage totals across all sessions for one agent."""
        agent = self.get_for_account(db, account_id=account_id, agent_id=agent_id)
        if agent is None:
            return None

        aggregate = _usage_aggregate_for_principal(
            db,
            account_id=account_id,
            principal_type=agent.session_source_type,
            principal_id=agent.session_source_id,
            start_date=start_date,
            end_date=end_date,
            ownership=ownership,
            # Only consulted when there is no window.
            use_stored_totals=(
                start_date is None and end_date is None and _stored_totals_ready(db)
            ),
        )

        aggregate["estimated_cost"] = priced_cost(aggregate)
        return _with_mcp_usage(
            aggregate,
            _mcp_usage(db, account_id, [agent_id], start_date, end_date).get(agent_id),
        )

    def get_usage_by_agent_for_account(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        include_latest_model: bool = True,
        defer_agent_estimates: bool = False,
    ) -> list[dict[str, Any]]:
        """Return every own agent's usage in a window, by the agent rule.

        This is the Overview Inventory's agent breakdown. It reads the same
        aggregate as the Agents list and Agent detail, so the three surfaces
        agree for the same window (B-02). Agents without traffic in the
        window are left out.

        Args:
            db: Database session.
            account_id: Account whose agents are summed.
            start_date: Inclusive lower bound on the usage timestamp.
            end_date: Inclusive upper bound on the usage timestamp.
            include_latest_model: Resolve the latest model for windowed reads.
            defer_agent_estimates: Count subscriptions without pricing them.

        Returns:
            One dict per agent with traffic: ``agent_id`` plus the aggregate.
        """
        agents = (
            db.query(
                self.model.id,
                self.model.session_source_type,
                self.model.session_source_id,
            )
            .filter(self.model.account_id == account_id)
            .all()
        )
        aggregates = _usage_aggregates_for_principals(
            db,
            account_id=account_id,
            principals=[
                (agent.session_source_type, agent.session_source_id) for agent in agents
            ],
            start_date=start_date,
            end_date=end_date,
            include_latest_model=include_latest_model,
            defer_agent_estimates=defer_agent_estimates,
            use_stored_totals=(
                start_date is None and end_date is None and _stored_totals_ready(db)
            ),
        )
        activity = _mcp_usage(
            db, account_id, [str(agent.id) for agent in agents], start_date, end_date
        )
        rows: list[dict[str, Any]] = []
        for agent in agents:
            aggregate = _with_mcp_usage(
                aggregates.get(
                    (agent.session_source_type, agent.session_source_id),
                    _empty_usage_aggregate(),
                ),
                activity.get(str(agent.id)),
            )
            if not aggregate or not aggregate["total_requests"]:
                continue
            aggregate.pop("_stored_totals", None)
            aggregate.pop("unpriced_requests", None)
            rows.append({"agent_id": str(agent.id), **aggregate})
        return rows

    def get_usage_by_model_for_account(
        self,
        db: Session,
        *,
        account_id: str,
        agent_id: str,
        limit: int = 10,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        ownership: Optional[_AgentSessionOwnership] = None,
    ) -> list[dict[str, Any]]:
        """Return historical model usage grouped across all sessions for one agent.

        Each row also counts the requests its summed cost leaves out
        (``unpriced_request_count``: tokens and no price, or a stored cost that
        is untrusted or not in dollars), the ones priced at
        exactly zero outside subscriptions and client cancellations (HTTP 499),
        and subscription-covered requests. Cancellations still count toward
        usage and the priced subtotal.
        """
        agent = self.get_for_account(db, account_id=account_id, agent_id=agent_id)
        if agent is None:
            return []
        has_tokens = ApiUsage.total_tokens > 0
        unpriced = or_(
            and_(ApiUsage.estimated_cost.is_(None), has_tokens),
            missing_price_condition(),
        )
        subscription = ApiUsage.cost_source == "subscription"

        alias = usage_alias(db, account_id)
        q = db.query(
            ApiUsage.ai_model_id,
            alias.label("model_alias"),
            ApiUsage.provider_name,
            func.count(ApiUsage.id).label("request_count"),
            func.coalesce(func.sum(ApiUsage.prompt_tokens), 0).label("prompt_tokens"),
            func.coalesce(func.sum(ApiUsage.completion_tokens), 0).label(
                "completion_tokens"
            ),
            func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("total_tokens"),
            func.sum(
                case((untrusted_price_condition(), None), else_=ApiUsage.estimated_cost)
            ).label("estimated_cost"),
            func.coalesce(func.sum(case((unpriced, 1), else_=0)), 0).label(
                "unpriced_request_count"
            ),
            func.count()
            .filter(
                exclude_customer_overhead_condition(),
                zero_price_alert_condition(),
                # An untrusted zero is unpriced, not priced at zero.
                untrusted_price_condition().is_not(true()),
            )
            .label("zero_priced_request_count"),
            func.coalesce(func.sum(case((subscription, 1), else_=0)), 0).label(
                "subscription_request_count"
            ),
            func.max(ApiUsage.timestamp).label("last_request_at"),
        ).filter(
            ApiUsage.account_id == account_id,
            ApiUsage.action_type == "model_gateway",
        )
        # The same rows as the agent's aggregate: its own principal's rows
        # plus the other rows of the sessions it owns (B-02).
        principal = (agent.session_source_type, agent.session_source_id)
        if ownership is None:
            ownership = _agent_session_ownership(
                db, account_id=account_id, principals=[principal]
            )
        own_rows = and_(
            ApiUsage.runtime_principal_type == agent.session_source_type,
            ApiUsage.runtime_principal_id == agent.session_source_id,
        )
        owned_sessions = ownership.sessions_by_principal.get(principal, [])
        if owned_sessions:
            q = q.filter(
                or_(
                    own_rows,
                    and_(
                        ApiUsage.runtime_session_id
                        == _session_ids_param(owned_sessions),
                        *_session_usage_filter(
                            account_id=account_id,
                            known_principals=ownership.known_principals,
                            start_date=None,
                            end_date=None,
                        ),
                    ),
                )
            )
        else:
            q = q.filter(own_rows)
        if start_date:
            q = q.filter(ApiUsage.timestamp >= start_date)
        if end_date:
            q = q.filter(ApiUsage.timestamp <= end_date)

        rows = (
            q.group_by(ApiUsage.ai_model_id, alias, ApiUsage.provider_name)
            .order_by(
                func.count(ApiUsage.id).desc(), func.sum(ApiUsage.total_tokens).desc()
            )
            .limit(limit)
            .all()
        )

        return [
            {
                "ai_model_id": str(row.ai_model_id) if row.ai_model_id else None,
                "model_alias": row.model_alias,
                "provider_name": row.provider_name,
                "request_count": int(row.request_count or 0),
                "prompt_tokens": int(row.prompt_tokens or 0),
                "completion_tokens": int(row.completion_tokens or 0),
                "total_tokens": int(row.total_tokens or 0),
                "estimated_cost": float(row.estimated_cost)
                if row.estimated_cost is not None
                else None,
                "unpriced_request_count": int(row.unpriced_request_count or 0),
                "zero_priced_request_count": int(row.zero_priced_request_count or 0),
                "subscription_request_count": int(row.subscription_request_count or 0),
                "last_request_at": row.last_request_at,
            }
            for row in rows
        ]

    @staticmethod
    def _row_to_summary(row: Any) -> dict[str, Any]:
        """Normalize one list row into API response data."""
        activity_status = agent_activity_status(
            lifecycle_state=row.lifecycle_state,
            ended_at=row.ended_at,
            last_activity_at=row.last_activity_at,
            last_request_at=row.last_request_at,
            has_traffic=int(row.request_count or 0) > 0,
            now=_utc_now(),
        )
        return {
            "id": str(row.id),
            "runtime_session_id": (
                str(row.runtime_session_id) if row.runtime_session_id else None
            ),
            "owner_user_id": str(row.owner_user_id) if row.owner_user_id else None,
            "others_may_start_sessions": getattr(
                row, "others_may_start_sessions", "ask_me"
            ),
            "owner_username": row.owner_username,
            "owner_display_name": getattr(row, "owner_display_name", None),
            "owner_email": row.owner_email,
            "owner_claimed": bool(getattr(row, "owner_claimed", False)),
            "agent_kind": row.agent_kind,
            "display_name": row.display_name,
            "tool_set_name": getattr(row, "tool_set_name", None),
            "session_source_type": row.session_source_type,
            "session_source_id": row.session_source_id,
            "session_reference": row.session_reference,
            "enrollment_hostname": getattr(row, "enrollment_hostname", None),
            "name_is_default": getattr(row, "name_is_default", None),
            "identity_derivation": getattr(row, "identity_derivation", None),
            "enrolled_via": row.enrolled_via,
            "managed_mcp_servers": row.managed_mcp_servers or [],
            "lifecycle_state": row.lifecycle_state,
            "lifecycle_reason": row.lifecycle_reason,
            "lifecycle_updated_at": row.lifecycle_updated_at,
            "tags": row.tags or {},
            "is_active_now": activity_status == "active_now",
            "activity_status": activity_status,
            "turn_state": getattr(row, "turn_state", None),
            "turn_started_at": getattr(row, "turn_started_at", None),
            "turn_ended_at": getattr(row, "turn_ended_at", None),
            "turn_interrupted": getattr(row, "turn_interrupted", None),
            "last_seen_at": row.last_seen_at,
            "control_session_mode": getattr(row, "control_session_mode", None)
            or "offline",
            "control_last_heartbeat_at": getattr(
                row, "control_last_heartbeat_at", None
            ),
            "started_at": row.started_at,
            "last_activity_at": row.last_activity_at,
            "ended_at": row.ended_at,
            "total_requests": int(row.request_count or 0),
            "successful_requests": 0,
            "failed_requests": 0,
            # NULL when usage was not read: unknown, not free.
            "estimated_cost": None
            if row.estimated_cost is None
            else float(row.estimated_cost),
            "latest_model_alias": row.latest_model_alias,
            "latest_provider_name": row.latest_provider_name,
            "last_request_at": row.last_request_at,
        }


crud_managed_agent = CRUDManagedAgent(ManagedAgent)
