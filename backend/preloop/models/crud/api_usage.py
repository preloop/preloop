"""CRUD operations for ApiUsage model."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
import math
import logging
from types import SimpleNamespace
import uuid
from typing import Any, Dict, List, Literal, Mapping, Optional, Sequence, Union
from sqlalchemy import (
    BigInteger,
    ColumnElement,
    Float,
    FromClause,
    Integer,
    Select,
    SQLColumnExpression,
    String,
    and_,
    case,
    cast,
    false,
    func,
    inspect,
    literal_column,
    or_,
    select,
    text,
    true,
    tuple_,
    union_all,
)
from sqlalchemy.dialects.postgresql import JSONB, array
from sqlalchemy.exc import IntegrityError, TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.orm import Session, aliased, joinedload
from sqlalchemy.orm.attributes import set_committed_value

from preloop.models.crud.model_alias import (
    alias_renames,
    current_alias,
    usage_alias,
    usage_alias_is,
)
from preloop.models import models
from preloop.models.crud import spend_visibility
from preloop.models.crud.report_visibility import ordinary_usage
from preloop.models.crud.session_supervision import _owned_sessions
from preloop.models.gateway_usage import GATEWAY_USAGE_PURPOSES
from ...services.cache_accounting import uncached_input_tokens
from ...utils.jsonb_sanitize import sanitize_for_jsonb
from .base import CRUDBase

ApiUsage = models.ApiUsage
Flow = models.Flow
FlowExecution = models.FlowExecution
ManagedAgent = models.ManagedAgent
ApiKey = models.ApiKey
RuntimeSession = models.RuntimeSession
User = models.User

logger = logging.getLogger(__name__)


def _usage_session_ids(
    *conditions: ColumnElement[bool],
) -> Select[tuple[uuid.UUID | None]]:
    """Select distinct linked sessions before checking history and ownership."""
    session = ApiUsage.runtime_session_id
    return select(session).where(session.is_not(None), *conditions).distinct()


@dataclass(frozen=True)
class ModelSessionScope:
    """Which session-linked receipts a gateway usage reader can inspect."""

    allowed: bool
    owner_user_id: uuid.UUID | None = None

    def condition(
        self,
        account_id: str,
        *,
        session_ids: Select[tuple[uuid.UUID | None]] | set[uuid.UUID] | None = None,
        usage: Any = ApiUsage,
    ) -> ColumnElement[bool]:
        """Check each session or legacy execution link before ranking receipts.

        ``usage`` may alias a grouped selection that exposes the link columns.
        """
        session = usage.runtime_session_id
        return and_(
            or_(
                session.is_(None),
                self._session_condition(account_id, session, session_ids),
            ),
            self._execution_condition(account_id, usage),
        )

    def _session_condition(
        self,
        account_id: str,
        session: SQLColumnExpression[uuid.UUID | None],
        session_ids: Select[tuple[uuid.UUID | None]] | set[uuid.UUID] | None,
    ) -> ColumnElement[bool]:
        """Check a populated session link against its current source-first owner."""
        if not self.allowed:
            return false()
        if self.owner_user_id is None:
            return true()
        owned = _owned_sessions(account_id, self.owner_user_id)
        if session_ids is not None:
            owned = owned.where(RuntimeSession.id.in_(session_ids))
        return session.in_(owned)

    def _execution_condition(
        self, account_id: str, usage: Any = ApiUsage
    ) -> ColumnElement[bool]:
        """Check execution ownership independently of a receipt's session link."""
        execution = usage.flow_execution_id
        principal = usage.runtime_principal_id
        no_run_principal = or_(
            usage.runtime_principal_type.is_distinct_from("flow_execution"),
            principal.is_(None),
        )
        if not self.allowed:
            return and_(execution.is_(None), no_run_principal)
        if self.owner_user_id is None:
            return true()
        # Older receipts can identify a run through the principal alone.
        runs = (
            select(FlowExecution.id)
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .where(
                Flow.account_id == account_id,
                Flow.created_by_user_id == self.owner_user_id,
            )
        )
        return and_(
            or_(execution.is_(None), execution.in_(runs)),
            or_(
                no_run_principal,
                func.lower(func.left(principal, 36)).in_(
                    runs.with_only_columns(cast(FlowExecution.id, String))
                ),
            ),
        )


def _cost_visibility(
    account_id: str,
    conditions: Sequence[ColumnElement[bool]],
    session_scope: ModelSessionScope | None,
    *,
    session_ids: set[uuid.UUID] | None = None,
) -> ColumnElement[bool]:
    """Share the selected sessions between history and ownership in one query.

    Counts, ranking and attribution need the whole filtered window. For model
    slices the key scan has already narrowed that set to a page. Recheck all
    links even on that page, since the associations may have changed.
    """
    if session_ids is None:
        selected = _usage_session_ids(*conditions).cte()
    else:
        selected = (
            select(RuntimeSession.id)
            .where(
                RuntimeSession.account_id == account_id,
                RuntimeSession.id.in_(session_ids),
            )
            .cte()
        )
    candidates = select(selected.c[0])
    ordinary = ordinary_usage(account_id, candidates=candidates)
    if session_scope is None:
        return ordinary
    return and_(ordinary, session_scope.condition(account_id, session_ids=candidates))


def _refresh_committed_row(db: Session, db_obj: Any) -> None:
    """Reload server defaults without expiring a row the pool cannot reread.

    ``Session.refresh`` expires the instance before it loads. A
    ``SQLAlchemyTimeoutError`` then leaves the primary key expired, and the
    next attribute read checks out another connection. The gateway session
    uses ``expire_on_commit=False``, so the values already on the instance
    are the committed row. Snapshot them and put them back when the reload
    cannot get a connection.

    Args:
        db: Session that just committed ``db_obj``.
        db_obj: Persistent instance whose server defaults should be reloaded.
    """
    state = inspect(db_obj)
    column_keys = set(state.mapper.column_attrs.keys())
    snapshot = {key: state.dict[key] for key in column_keys if key in state.dict}
    identity = state.identity
    usage_id = identity[0] if identity else snapshot.get("id")
    try:
        db.refresh(db_obj)
    except SQLAlchemyTimeoutError:
        logger.warning(
            "Gateway usage row %s committed but refresh lost the pool",
            usage_id,
        )
        for key, value in snapshot.items():
            set_committed_value(db_obj, key, value)


#: Advisory lock key that serialises :meth:`CRUDApiUsage.repair_anthropic_cache_input`.
ANTHROPIC_CACHE_INPUT_REPAIR_LOCK = "api_usage:anthropic_cache_input_repair"

#: Convert raw (cache exclusive) Anthropic input rows since ``:since`` (#1955).
#: The outer ``WHERE`` repeats the guard on the target row so PostgreSQL's
#: re-check after a row-lock wait skips a row another writer already converted.
ANTHROPIC_CACHE_INPUT_REPAIR_SQL = """
WITH candidate AS (
    SELECT id,
           coalesce((meta_data -> 'usage_details'
                     ->> 'cache_read_input_tokens')::bigint, 0)
         + coalesce((meta_data -> 'usage_details'
                     ->> 'cache_creation_input_tokens')::bigint, 0)
           AS cache_tokens
    FROM api_usage
    WHERE timestamp >= :since
      AND action_type = 'model_gateway'
      AND usage_source IS DISTINCT FROM 'imported'
      AND NOT (meta_data ? 'input_cache_backfill')
      AND jsonb_typeof(meta_data -> 'usage_details') = 'object'
      AND NOT (meta_data -> 'usage_details' ? 'prompt_tokens')
      AND (meta_data -> 'usage_details' ->> 'input_tokens') ~ '^[0-9]+$'
      AND coalesce(meta_data -> 'usage_details'
                   ->> 'cache_read_input_tokens', '0') ~ '^[0-9]+$'
      AND coalesce(meta_data -> 'usage_details'
                   ->> 'cache_creation_input_tokens', '0') ~ '^[0-9]+$'
      AND (meta_data -> 'usage_details' ? 'cache_read_input_tokens'
           OR meta_data -> 'usage_details' ? 'cache_creation_input_tokens')
      AND prompt_tokens
          = (meta_data -> 'usage_details' ->> 'input_tokens')::bigint
)
UPDATE api_usage AS u
SET prompt_tokens = u.prompt_tokens + c.cache_tokens,
    total_tokens = CASE
        WHEN u.total_tokens IS NULL THEN NULL
        ELSE u.total_tokens + c.cache_tokens
    END,
    meta_data = jsonb_set(u.meta_data, '{input_cache_backfill}',
                          to_jsonb(c.cache_tokens))
FROM candidate AS c
WHERE u.id = c.id
  AND c.cache_tokens > 0
  AND NOT (u.meta_data ? 'input_cache_backfill')
  AND u.prompt_tokens
      = (u.meta_data -> 'usage_details' ->> 'input_tokens')::bigint
"""


@dataclass(frozen=True)
class GovernanceSpendSnapshot:
    """Statement-consistent governance costs read before account admission.

    Keep the original cost per id so settling a provisional row between the
    read and the lock contributes only its cost change, never a second charge.
    Comparing by row id also catches backdated and late-committing inserts.
    """

    account_id: str
    start: datetime
    costs: dict[str, float]
    total: float


GATEWAY_USAGE_FUNDING = frozenset({"platform", "account"})

# Replay-validation re-executions are Preloop-driven measurement traffic: real
# spend, but not the account's agent traffic. They are excluded from the
# user-facing usage aggregations below and from budget-bucket accumulation
# (the replay path carries its own hard spend cap; budget POLICIES are still
# checked per request at the gateway, so an account already at its limit
# cannot replay).
REPLAY_VALIDATION_PURPOSE = "replay_validation"


# The rows ix_api_usage_rate_limit_snapshot holds, spelled exactly as its
# WHERE clause so the planner can use it. JSON null (the common "no
# snapshot" case) yields NULL from ->>, so it never matches.
_RATE_LIMIT_SNAPSHOT_ROWS = (
    "action_type = 'model_gateway' "
    "AND (meta_data ->> 'rate_limit') IS NOT NULL "
    "AND ((meta_data ->> 'purpose') IS NULL "
    "OR (meta_data ->> 'purpose') <> 'replay_validation') "
    "AND ((meta_data ->> 'purpose') IS NULL "
    "OR left(meta_data ->> 'purpose', 11) <> 'governance_')"
)


def exclude_replay_usage_condition(purpose: Any = None) -> Any:
    """Return a NULL-safe filter excluding replay-validation usage rows.

    Rows are INCLUDED when ``meta_data`` is NULL or its ``purpose`` key is
    NULL; only rows explicitly tagged ``replay_validation`` are excluded.
    Mirrors ``crud/runtime_session.py``'s internal-usage exclusion style.

    The key and the excluded purpose are SQL literals, not bound parameters.
    The gateway covering indexes carry this exact predicate, and PostgreSQL
    can only prove a partial-index predicate against constants: with bound
    parameters a generic prepared plan (psycopg prepares a statement after a
    few executions) cannot use those indexes and reads the heap instead.

    Args:
        purpose: The purpose of a row a subquery already projected. By default
            it is read from ``ApiUsage.meta_data``.

    Returns:
        A SQLAlchemy boolean expression suitable for a WHERE clause.
    """
    purpose_expr = purpose
    if purpose_expr is None:
        purpose_expr = ApiUsage.meta_data.op("->>")(literal_column("'purpose'"))
    return or_(
        purpose_expr.is_(None),
        purpose_expr != literal_column(f"'{REPLAY_VALIDATION_PURPOSE}'"),
    )


def exclude_customer_overhead_condition(purpose: Any = None) -> Any:
    """Exclude replay and all governance purposes from customer reporting.

    Keep the replay predicate literal for existing partial indexes. Purpose-
    targeted budget reads bypass this filter, so analysis still consumes its
    own allowance and its cost remains visible in the policy review section.
    NULL metadata and unrelated purposes retain their existing semantics.

    Args:
        purpose: The purpose of a row a subquery already projected. By default
            it is read from ``ApiUsage.meta_data``.

    Returns:
        A SQLAlchemy boolean expression suitable for a WHERE clause.
    """
    if purpose is None:
        purpose = ApiUsage.meta_data.op("->>")(literal_column("'purpose'"))
    return and_(
        exclude_replay_usage_condition(purpose),
        or_(
            purpose.is_(None),
            func.left(purpose, literal_column("11")) != literal_column("'governance_'"),
        ),
    )


def gateway_action_condition() -> Any:
    """Return ``action_type = 'model_gateway'`` with a literal, not a parameter.

    Same reason as :func:`exclude_replay_usage_condition`: the gateway partial
    indexes are only usable by a generic prepared plan when the predicate
    they were built with appears as constants.

    Returns:
        A SQLAlchemy boolean expression suitable for a WHERE clause.
    """
    return ApiUsage.action_type == literal_column("'model_gateway'")


def flow_price_columns() -> tuple[Any, Any]:
    """Return matching Flow aggregates for displayed totals and SQL ordering.

    Returns:
        Nullable priced USD sum and number of requests missing a USD price.
        A measured zero can itself be a subtotal.
    """
    # Match Fleet's legacy markers. A resolved source (including a
    # subscription zero) or a positive legacy price supersedes a failed
    # budget preflight. Never add another currency to a USD estimate.
    missing_price = or_(
        ApiUsage.estimated_cost.is_(None),
        ApiUsage.cost_source.is_not_distinct_from("unpriced"),
        func.coalesce(ApiUsage.currency, "USD") != "USD",
        and_(
            ApiUsage.cost_source.is_(None),
            ApiUsage.estimated_cost == 0,
            ApiUsage.meta_data["budget"][
                "pricing_available"
            ].astext.is_not_distinct_from("false"),
        ),
    )
    # As on execution detail, an empty or subscription request with no
    # charge does not make a priced total partial. An excluded non-USD
    # charge still matters even if it has no token count.
    unpriced = and_(
        missing_price,
        or_(
            ApiUsage.estimated_cost != 0,
            and_(
                ApiUsage.total_tokens > 0,
                ApiUsage.cost_source.is_distinct_from("subscription"),
            ),
        ),
    )
    return (
        func.sum(ApiUsage.estimated_cost)
        .filter(~missing_price)
        .label("estimated_cost"),
        func.count().filter(unpriced).label("unpriced_requests"),
    )


def zero_price_alert_condition() -> Any:
    """Identify customer zeros worth checking, independent of failure totals."""
    return and_(
        ApiUsage.status_code != 499,
        ApiUsage.estimated_cost == literal_column("0"),
        ApiUsage.total_tokens > literal_column("0"),
        ApiUsage.cost_source.is_distinct_from(literal_column("'subscription'")),
    )


def internal_purpose_condition(purpose: Any = None) -> Any:
    """Identify the calls Preloop makes itself, such as session summaries.

    They are recorded under the agent whose session they serve, so their spend
    is attributed. A client cannot claim one of these purposes.

    Args:
        purpose: The purpose of a row a subquery already projected. By default
            it is read from ``ApiUsage.meta_data``.

    Returns:
        A SQLAlchemy boolean, NULL when the row names no purpose.
    """
    if purpose is None:
        purpose = ApiUsage.meta_data.op("->>")(literal_column("'purpose'"))
    return or_(
        purpose.in_(
            [literal_column(f"'{name}'") for name in sorted(GATEWAY_USAGE_PURPOSES)]
        ),
        func.left(purpose, literal_column("11")) == literal_column("'governance_'"),
    )


def own_failure_condition(status: Any = None, purpose: Any = None) -> Any:
    """Identify failures of the caller's own requests.

    A failure of one of Preloop's calls is not the agent's, the flow's or the
    model's trouble. The purpose is only read on rows that failed, so a covering
    index can still answer for the others.

    Args:
        status: Status column to test, ``ApiUsage.status_code`` by default.
        purpose: See :func:`internal_purpose_condition`.

    Returns:
        A SQLAlchemy boolean expression.
    """
    return and_(
        (ApiUsage.status_code if status is None else status) >= literal_column("400"),
        internal_purpose_condition(purpose).is_not(true()),
    )


def failed_request_condition() -> Any:
    """Identify the caller's failures. A cancelled request (499) did not fail."""
    return and_(
        own_failure_condition(),
        ApiUsage.status_code != literal_column("499"),
    )


def cache_covered_condition(usage_model: Any = ApiUsage) -> Any:
    """Return a filter for rows whose provider reported a cache split.

    A NULL cache column means "the provider said nothing about caching", which
    is not the same claim as zero cached tokens. Aggregates therefore compute
    the hit ratio over covered rows only, exactly as the per-session rollup in
    ``preloop.services.cache_accounting`` does, instead of folding blind rows
    in as misses.

    Args:
        usage_model: Usage model or an ORM alias of it.

    Returns:
        A SQLAlchemy boolean expression suitable for a FILTER clause.
    """
    return or_(
        usage_model.cache_read_tokens.isnot(None),
        usage_model.cache_creation_tokens.isnot(None),
    )


def consistent_total_tokens(
    prompt_tokens: Optional[int],
    completion_tokens: Optional[int],
    total_tokens: Optional[int],
) -> Optional[int]:
    """Return a total that is never below input plus output.

    A provider's own ``total_tokens`` is kept when it is at least the sum of
    the parts (some providers count more than input and output). A total that
    is missing or smaller, for example one that leaves the cached input out
    while the stored input is cache inclusive, is replaced by the sum, so a
    reader of the total and a reader of the parts cannot disagree downward.

    Args:
        prompt_tokens: Cache inclusive input tokens, if known.
        completion_tokens: Output tokens, if known.
        total_tokens: The provider-reported total, if any.

    Returns:
        The total to store, or None when no token count is known at all.
    """
    if prompt_tokens is None and completion_tokens is None:
        return total_tokens
    parts = max(int(prompt_tokens or 0), 0) + max(int(completion_tokens or 0), 0)
    return max(int(total_tokens or 0), parts)


def cache_split_columns(usage_model: Any = ApiUsage) -> list:
    """Return the aggregate columns backing the cache half of token figures.

    Args:
        usage_model: Usage model or an ORM alias of it.

    Returns:
        Labelled sums for cache reads, cache writes, and the input tokens of
        the cache-covered rows (the base the uncached remainder is derived
        from).
    """
    return [
        func.coalesce(func.sum(usage_model.cache_read_tokens), 0).label(
            "cache_read_tokens"
        ),
        func.coalesce(func.sum(usage_model.cache_creation_tokens), 0).label(
            "cache_write_tokens"
        ),
        func.coalesce(
            func.sum(usage_model.prompt_tokens).filter(
                cache_covered_condition(usage_model)
            ),
            0,
        ).label("covered_prompt_tokens"),
    ]


def cache_split_from_row(row: Any) -> Dict[str, int]:
    """Turn the :func:`cache_split_columns` sums into response keys.

    Args:
        row: A result row carrying the labels from :func:`cache_split_columns`.

    Returns:
        ``cache_read_tokens``, ``cache_write_tokens`` and
        ``uncached_input_tokens`` for one aggregate.
    """
    read = int(getattr(row, "cache_read_tokens", 0) or 0)
    write = int(getattr(row, "cache_write_tokens", 0) or 0)
    covered = int(getattr(row, "covered_prompt_tokens", 0) or 0)
    return {
        "cache_read_tokens": read,
        "cache_write_tokens": write,
        "uncached_input_tokens": uncached_input_tokens(
            prompt_tokens=covered,
            cache_read_tokens=read,
            cache_write_tokens=write,
        ),
    }


#: The cache half of a token figure when there was no traffic at all.
EMPTY_CACHE_SPLIT: Dict[str, int] = {
    "cache_read_tokens": 0,
    "cache_write_tokens": 0,
    "uncached_input_tokens": 0,
}


def cache_split_for_usage_row(usage: Any) -> Dict[str, Any]:
    """Return the cache half of one usage row's token figure.

    A NULL cache column means the provider reported no cache split, which is
    "unknown", not zero cached tokens: such a row reports
    ``cache_detail_source="absent"`` and contributes no uncached remainder, so
    its hit ratio is ``None`` rather than 0%.

    Args:
        usage: An ``ApiUsage`` row (or any object with the same attributes).

    Returns:
        ``cache_read_tokens``, ``cache_write_tokens``,
        ``uncached_input_tokens`` and ``cache_detail_source``.
    """
    read = getattr(usage, "cache_read_tokens", None)
    write = getattr(usage, "cache_creation_tokens", None)
    if read is None and write is None:
        return {**EMPTY_CACHE_SPLIT, "cache_detail_source": "absent"}
    return {
        "cache_read_tokens": int(read or 0),
        "cache_write_tokens": int(write or 0),
        "uncached_input_tokens": uncached_input_tokens(
            prompt_tokens=getattr(usage, "prompt_tokens", 0),
            cache_read_tokens=read,
            cache_write_tokens=write,
        ),
        "cache_detail_source": "upstream",
    }


# Cap for :meth:`CRUDApiUsage.get_by_ids` so a pathological caller cannot
# build an unbounded ``IN`` clause. Matches the gateway-activity payload
# load cap used by context analysis.
_MAX_GET_BY_IDS = 100


def _gateway_cost(*, complete: bool, column: Any = ApiUsage.estimated_cost) -> Any:
    """Sum spend, distinguishing empty windows from incomplete model usage.

    General gateway reports keep their historical subtotal. Model reads need
    a known amount for every receipt before comparing windows or ranking.
    """
    total = func.coalesce(func.sum(column), 0.0)
    if complete:
        return case((func.count(column) == func.count(), total)).label("estimated_cost")
    return total.label("estimated_cost")


def _usage_account_clause(
    column: Any, account_id: Any, account_ids: Optional[Sequence[Any]]
) -> Any:
    """``account_id`` equality, or membership in ``account_ids`` when given.

    ``account_ids`` is account hook H8: a plugin rolls up several accounts
    (for example a parent and its children) in one aggregate. ``None`` keeps
    the single-account filter unchanged; an empty list matches nothing.
    """
    if account_ids is None:
        return column == account_id
    return column.in_(
        [
            value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
            for value in account_ids
        ]
    )


def _api_key_owner_id(db: Session, api_key_id: Any) -> Optional[uuid.UUID]:
    """Owner of an API key, for per-user budgets; ``None`` if unknown."""
    try:
        key_id = (
            api_key_id
            if isinstance(api_key_id, uuid.UUID)
            else uuid.UUID(str(api_key_id))
        )
    except (TypeError, ValueError):
        return None
    return db.query(ApiKey.user_id).filter(ApiKey.id == key_id).scalar()


def unpriced_execution_condition() -> Any:
    """Match unpriced calls with billable tokens in list and detail totals."""
    return and_(
        ApiUsage.estimated_cost.is_(None),
        # Literal predicates also match ix_api_usage_customer_price_gap on generic plans.
        ApiUsage.cost_source.is_distinct_from(literal_column("'subscription'")),
        ApiUsage.total_tokens > literal_column("0"),
    )


def untrusted_price_condition() -> Any:
    """Match a stored cost that no spend total may add.

    It is tagged as unpriced, or it is not in US dollars. Current writers do
    not store either; legacy rows can.
    """
    return and_(
        ApiUsage.estimated_cost.is_not(None),
        or_(
            ApiUsage.cost_source == literal_column("'unpriced'"),
            ApiUsage.currency != literal_column("'USD'"),
        ),
    )


def missing_price_condition() -> Any:
    """Match every call with billable tokens that a trusted sum leaves out.

    Either no cost is stored, or the stored one cannot be trusted. Calls that
    a subscription covers are not missing a price.
    """
    return or_(
        unpriced_execution_condition(),
        and_(
            untrusted_price_condition(),
            ApiUsage.cost_source.is_distinct_from(literal_column("'subscription'")),
            ApiUsage.total_tokens > literal_column("0"),
        ),
    )


#: Requests per model read to tell covered use from a price of zero.
_COVERED_SAMPLE = 500

#: Newest requests per model read for the share of input it takes from cache,
#: and the fewest that say anything. One agent run makes about this many.
_CACHE_SHARE_SAMPLE = 500
_CACHE_SHARE_MINIMUM = 20


def zero_cost(covered: Optional[bool]) -> Optional[Literal["covered", "unclear"]]:
    """Name what a zero stands for, from an answer of ``covered_models``."""
    return None if covered is False else "covered" if covered else "unclear"


class CRUDApiUsage(CRUDBase[ApiUsage]):
    """CRUD operations for API usage tracking."""

    def get_by_ids(
        self,
        db: Session,
        *,
        ids: Sequence[Union[uuid.UUID, str]],
        account_id: Optional[Union[uuid.UUID, str]] = None,
    ) -> List[ApiUsage]:
        """Fetch ApiUsage rows by id, optionally scoped to an account.

        Invalid UUID strings are skipped. At most ``_MAX_GET_BY_IDS`` unique
        ids are queried.

        Args:
            db: Database session.
            ids: ApiUsage primary keys to load.
            account_id: When set, restrict to this account's rows.

        Returns:
            Matching rows (order not guaranteed).
        """
        if not ids:
            return []
        parsed: list[uuid.UUID] = []
        seen: set[uuid.UUID] = set()
        for raw in ids:
            try:
                value = raw if isinstance(raw, uuid.UUID) else uuid.UUID(str(raw))
            except (TypeError, ValueError, AttributeError):
                continue
            if value in seen:
                continue
            seen.add(value)
            parsed.append(value)
            if len(parsed) >= _MAX_GET_BY_IDS:
                break
        if not parsed:
            return []
        query = db.query(self.model).filter(self.model.id.in_(parsed))
        if account_id is not None:
            query = query.filter(self.model.account_id == account_id)
        return query.all()

    def runs_failed_by_login(
        self,
        db: Session,
        *,
        account_id: Any,
        since: datetime,
        ai_model_ids: Sequence[uuid.UUID],
        execution_ids: Sequence[uuid.UUID],
    ) -> dict[str, str]:
        """Find the runs whose requests an ended subscription login refused.

        Args:
            db: Database session.
            account_id: Account of the runs.
            since: When the login ended; nothing older is read.
            ai_model_ids: Models that use the login.
            execution_ids: The runs to look at.

        Returns:
            One of the models by execution id, for the runs it explains.
        """
        from preloop.services.model_gateway_errors import SUBSCRIPTION_RECONNECT_ERROR

        if not ai_model_ids or not execution_ids:
            return {}
        rows = (
            db.query(ApiUsage.flow_execution_id, ApiUsage.ai_model_id)
            .filter(
                ApiUsage.account_id == account_id,
                ApiUsage.ai_model_id.in_(ai_model_ids),
                ApiUsage.timestamp
                >= (since - timedelta(hours=1))
                .astimezone(timezone.utc)
                .replace(tzinfo=None),
                ApiUsage.error_class == SUBSCRIPTION_RECONNECT_ERROR,
                ApiUsage.flow_execution_id.in_(execution_ids),
            )
            .distinct()
            .all()
        )
        return {str(execution): str(model) for execution, model in rows}

    def log_request(
        self,
        db: Session,
        *,
        username: Optional[str] = None,
        endpoint: str,
        method: str,
        status_code: int,
        duration: float,
        action_type: Optional[str] = None,
        create_user_if_missing: bool = False,
    ) -> Optional[ApiUsage]:
        """Log an API request.

        Args:
            db: Database session
            username: Username of the user making the request
            endpoint: API endpoint being accessed
            method: HTTP method used (GET, POST, etc.)
            status_code: HTTP status code of the response
            duration: Time taken to process the request in seconds
            action_type: Type of action (create_issue, update_issue, etc.)
            create_user_if_missing: Whether to create a user account if it doesn't exist (not supported)

        Returns:
            Created API usage record, or None if the user doesn't exist and create_user_if_missing is False
        """
        user_id = None

        # Only check for user existence if a username is provided
        if username:
            user = db.query(User).filter(User.username == username).first()

            if user:
                user_id = user.id
            elif not create_user_if_missing:
                # Set user_id to None for non-existent users
                user_id = None

        try:
            # Create the API usage record
            db_obj = ApiUsage(
                user_id=user_id,
                endpoint=endpoint,
                method=method,
                status_code=status_code,
                duration=duration,
                action_type=action_type,
                timestamp=datetime.now(timezone.utc),
            )

            db.add(db_obj)
            db.commit()
            db.refresh(db_obj)
            return db_obj
        except IntegrityError:
            # If there's still an integrity error, roll back and return None
            db.rollback()
            return None

    def log_gateway_request(
        self,
        db: Session,
        *,
        endpoint: str,
        method: str,
        status_code: int,
        duration: float,
        user_id: Optional[str] = None,
        account_id: Optional[str] = None,
        api_key_id: Optional[str] = None,
        api_key_user_id: Optional[Any] = None,
        auth_subject_type: Optional[str] = None,
        ai_model_id: Optional[str] = None,
        flow_id: Optional[str] = None,
        flow_execution_id: Optional[str] = None,
        runtime_session_id: Optional[str] = None,
        model_alias: Optional[str] = None,
        provider_name: Optional[str] = None,
        upstream_request_id: Optional[str] = None,
        prompt_tokens: Optional[int] = None,
        completion_tokens: Optional[int] = None,
        total_tokens: Optional[int] = None,
        cache_read_tokens: Optional[int] = None,
        cache_creation_tokens: Optional[int] = None,
        reasoning_tokens: Optional[int] = None,
        estimated_cost: Optional[float] = None,
        currency: Optional[str] = None,
        cost_source: Optional[str] = None,
        usage_source: Optional[str] = None,
        is_retry: Optional[bool] = None,
        error_class: Optional[str] = None,
        runtime_principal_type: Optional[str] = None,
        runtime_principal_id: Optional[str] = None,
        runtime_principal_name: Optional[str] = None,
        managed_agent_id: Optional[str] = None,
        rate_limit_retry_after_ms: Optional[int] = None,
        meta_data: Optional[Dict[str, Any]] = None,
        gateway_subject_id: Optional[Any] = None,
        gateway_subject_user_id: Optional[Any] = None,
        internal: bool = False,
    ) -> ApiUsage:
        """Log a model gateway request with usage and attribution fields.

        ``internal`` marks a call Preloop made on the account's behalf (the
        session summary). It describes no client request, so it never claims
        a client's telemetry row.

        ``gateway_subject_id`` names the developer a trusted upstream gateway
        identified. Its spend is recorded under the ``gateway_subject``
        budget scope, and the ``user`` scope goes to the member the subject
        linked to (``gateway_subject_user_id``) instead of the key owner.

        ``api_key_user_id`` is the owner of ``api_key_id`` when the caller
        already knows it (the gateway does); otherwise it is looked up, once,
        for the per-user budget scope.

        ``total_tokens`` is stored no smaller than ``prompt_tokens`` plus
        ``completion_tokens`` (see :func:`consistent_total_tokens`).
        """
        total_tokens = consistent_total_tokens(
            prompt_tokens, completion_tokens, total_tokens
        )
        db_obj = ApiUsage(
            user_id=user_id,
            account_id=account_id,
            api_key_id=api_key_id,
            endpoint=endpoint,
            method=method,
            status_code=status_code,
            duration=duration,
            action_type="model_gateway",
            auth_subject_type=auth_subject_type,
            ai_model_id=ai_model_id,
            flow_id=flow_id,
            flow_execution_id=flow_execution_id,
            runtime_session_id=runtime_session_id,
            model_alias=model_alias,
            provider_name=provider_name,
            upstream_request_id=upstream_request_id,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_creation_tokens,
            reasoning_tokens=reasoning_tokens,
            estimated_cost=estimated_cost,
            currency=currency or ("USD" if estimated_cost is not None else None),
            cost_source=cost_source,
            usage_source=usage_source,
            is_retry=is_retry,
            error_class=error_class,
            runtime_principal_type=runtime_principal_type,
            runtime_principal_id=runtime_principal_id,
            runtime_principal_name=runtime_principal_name,
            rate_limit_retry_after_ms=rate_limit_retry_after_ms,
            # error_detail here can carry raw upstream body text, which for a
            # binary response contains NUL and would be rejected by JSONB.
            meta_data=sanitize_for_jsonb(meta_data),
            timestamp=datetime.now(timezone.utc),
        )

        db.add(db_obj)
        db.flush()  # assign an ID

        # One usage row per request (#1412): client telemetry may have
        # landed first and created an OTLP row for this request. Drop it in
        # this transaction, keeping its telemetry enrichment on this row.
        from .telemetry_ingest import CRUDTelemetryIngest

        if not internal:
            CRUDTelemetryIngest().supersede_for_gateway_row(db, db_obj)

        # Atomically record spend if estimated_cost is present and > 0.
        # Replay and governance analysis have their own purpose-targeted caps.
        # Letting overhead consume customer budget-bucket
        # headroom would abort the user's REAL agent traffic (budget policies
        # are still checked per request at the gateway, so an account already
        # at its limit cannot replay either).
        usage_purpose = (meta_data or {}).get("purpose")
        is_overhead = usage_purpose == REPLAY_VALIDATION_PURPOSE or (
            isinstance(usage_purpose, str) and usage_purpose.startswith("governance_")
        )
        if (
            account_id
            and not internal
            and not is_overhead
            and (total_tokens or 0) > 0
            and cost_source != "subscription"
            and estimated_cost in (None, 0)
        ):
            from .notification_delivery import price_observed

            price_observed(db, db_obj)
        # A subscription call has no metered price. Its API-equivalent estimate
        # reaches only the budgets whose basis is that estimate.
        equivalent = (
            (meta_data or {}).get("api_equivalent_cost")
            if cost_source == "subscription"
            else None
        )
        equivalent_cost = (
            float(equivalent) if isinstance(equivalent, (int, float)) else 0.0
        )
        if (estimated_cost or equivalent_cost > 0) and account_id and not is_overhead:
            from .budget import record_spend_for_request

            try:
                parsed_account_id = (
                    account_id
                    if isinstance(account_id, uuid.UUID)
                    else uuid.UUID(str(account_id))
                )
            except (ValueError, TypeError, AttributeError):
                # account_id is not a valid UUID — skip budget recording only.
                parsed_account_id = None

            if parsed_account_id is not None:
                subject_scopes: list[tuple[str, Optional[str]]] = []
                if api_key_id:
                    subject_scopes.append(("api_key", str(api_key_id)))
                    # A per-user budget also counts calls made with an API key
                    # the user owns. Agent traffic counts against the agent's
                    # owner instead (below), so one call never counts against
                    # two users.
                    if gateway_subject_id:
                        subject_scopes.append(
                            ("gateway_subject", str(gateway_subject_id))
                        )
                        if gateway_subject_user_id:
                            subject_scopes.append(
                                ("user", str(gateway_subject_user_id))
                            )
                    elif not managed_agent_id and auth_subject_type != "managed_agents":
                        key_owner_id = api_key_user_id or _api_key_owner_id(
                            db, api_key_id
                        )
                        if key_owner_id:
                            subject_scopes.append(("user", str(key_owner_id)))
                if managed_agent_id:
                    subject_scopes.append(("managed_agent", str(managed_agent_id)))
                    # A per-user budget counts spend from every agent the user
                    # owns, so record this spend against the owning user too.
                    owner_user_id = (
                        db.query(ManagedAgent.owner_user_id)
                        .filter(ManagedAgent.id == managed_agent_id)
                        .scalar()
                    )
                    if owner_user_id:
                        subject_scopes.append(("user", str(owner_user_id)))
                elif auth_subject_type == "managed_agents" and runtime_principal_id:
                    subject_scopes.append(("managed_agents", str(runtime_principal_id)))
                elif auth_subject_type == "flows" and flow_id:
                    subject_scopes.append(("flows", str(flow_id)))

                record_spend_for_request(
                    db=db,
                    account_id=parsed_account_id,
                    subject_type=auth_subject_type,
                    subject_id=None,
                    model_alias=model_alias,
                    estimated_cost=estimated_cost or 0.0,
                    equivalent_cost=equivalent_cost,
                    timestamp=db_obj.timestamp,
                    subject_scopes=subject_scopes,
                )

        db.commit()
        # Flush already assigned the id and commit persisted the row.
        # Refresh is a second checkout for server defaults. A peer holding
        # the only pool slot must not expire this committed row, or the
        # caller retries the insert and records the call twice.
        _refresh_committed_row(db, db_obj)
        return db_obj

    def get_gateway_cost_by_provider_day(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        provider_name: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Aggregate estimated cost and tokens per provider and day.

        Used by billing reconciliation to compare against provider-reported
        actuals. Replay-validation traffic is excluded like the other
        user-facing aggregations.
        """
        query = db.query(
            func.lower(ApiUsage.provider_name).label("provider"),
            func.date_trunc("day", ApiUsage.timestamp).label("day"),
            func.coalesce(func.sum(ApiUsage.estimated_cost), 0.0).label(
                "estimated_cost"
            ),
            func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("total_tokens"),
        ).filter(
            ApiUsage.action_type == "model_gateway",
            ApiUsage.account_id == account_id,
            ApiUsage.provider_name.isnot(None),
            exclude_customer_overhead_condition(),
            ApiUsage.timestamp >= start_date,
            ApiUsage.timestamp < end_date,
        )
        if provider_name:
            query = query.filter(
                func.lower(ApiUsage.provider_name) == provider_name.lower()
            )
        rows = query.group_by("provider", "day").order_by("provider", "day").all()
        return [
            {
                "provider": row.provider,
                "day": row.day,
                "estimated_cost": float(row.estimated_cost or 0.0),
                "total_tokens": int(row.total_tokens or 0),
            }
            for row in rows
        ]

    def list_models_for_repricing(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        start: datetime,
        end: datetime,
        limit: int = 200,
    ) -> list[models.AIModel]:
        """Load a bounded model set and credentials for catalog preflight.

        One query covers models referenced by this account's usage window;
        eager credentials avoid per-model lazy queries during preparation.
        """
        if limit <= 0:
            return []
        return (
            db.query(models.AIModel)
            .join(ApiUsage, ApiUsage.ai_model_id == models.AIModel.id)
            .options(joinedload(models.AIModel.credentials_secret))
            .filter(
                ApiUsage.account_id == account_id,
                ApiUsage.action_type == "model_gateway",
                ApiUsage.timestamp >= start,
                ApiUsage.timestamp < end,
                or_(
                    models.AIModel.account_id == account_id,
                    models.AIModel.account_id.is_(None),
                ),
            )
            .distinct()
            .order_by(models.AIModel.id)
            .limit(limit)
            .all()
        )

    def iter_gateway_rows_for_repricing(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        start: datetime,
        end: datetime,
        only_unpriced: bool = True,
        batch_size: int = 500,
        lock: bool = False,
    ):
        """Yield gateway usage rows in a window, keyset-paginated by id.

        Args:
            db: Database session.
            account_id: Account scope.
            start: Window start (inclusive).
            end: Window end (exclusive).
            only_unpriced: Restrict to rows without a resolved cost: NULL
                ``estimated_cost`` (however tagged) plus rows explicitly
                tagged ``cost_source='unpriced'`` that carry a stray numeric
                cost (legacy $0 writes), plus explicit false pricing
                availability metadata, so those anomalies heal too.
            batch_size: Rows fetched per query.
            lock: Hold candidate rows until reviewed corrections commit.

        Yields:
            ApiUsage rows ordered by id.
        """
        last_id: Optional[uuid.UUID] = None
        while True:
            query = db.query(ApiUsage).filter(
                ApiUsage.account_id == account_id,
                ApiUsage.action_type == "model_gateway",
                ApiUsage.timestamp >= start,
                ApiUsage.timestamp < end,
            )
            if lock:
                query = query.populate_existing().with_for_update()
            if only_unpriced:
                query = query.filter(
                    or_(
                        ApiUsage.estimated_cost.is_(None),
                        ApiUsage.cost_source == "unpriced",
                        ApiUsage.meta_data["budget"]["pricing_available"].astext
                        == "false",
                    )
                )
            if last_id is not None:
                query = query.filter(ApiUsage.id > last_id)
            batch = query.order_by(ApiUsage.id).limit(batch_size).all()
            if not batch:
                return
            yield from batch
            last_id = batch[-1].id

    def iter_unpriced_provider_rows(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        provider_name: str,
        start: datetime,
        end: datetime,
        batch_size: int = 500,
    ):
        """Yield unpriced gateway rows for one provider, keyset-paginated.

        Deliberately narrower than :meth:`iter_gateway_rows_for_repricing`:
        only rows explicitly tagged ``cost_source='unpriced'`` — plus legacy
        rows recorded before provenance existed (``cost_source IS NULL`` with
        a NULL cost, i.e. before the 20260712 accuracy-columns migration) —
        are eligible for the given provider, so a ledger backfill can never
        touch rows the catalog (or the provider itself) already priced.

        Args:
            db: Database session.
            account_id: Account scope (required; no default).
            provider_name: Recorded provider name (e.g. ``openrouter``).
            start: Window start (inclusive).
            end: Window end (exclusive).
            batch_size: Rows fetched per query.

        Yields:
            ApiUsage rows ordered by id.
        """
        last_id: Optional[uuid.UUID] = None
        while True:
            query = db.query(ApiUsage).filter(
                ApiUsage.account_id == account_id,
                ApiUsage.action_type == "model_gateway",
                ApiUsage.provider_name == provider_name,
                or_(
                    ApiUsage.cost_source == "unpriced",
                    and_(
                        ApiUsage.cost_source.is_(None),
                        ApiUsage.estimated_cost.is_(None),
                    ),
                ),
                ApiUsage.timestamp >= start,
                ApiUsage.timestamp < end,
            )
            if last_id is not None:
                query = query.filter(ApiUsage.id > last_id)
            batch = query.order_by(ApiUsage.id).limit(batch_size).all()
            if not batch:
                return
            yield from batch
            last_id = batch[-1].id

    def list_execution_ids_with_gateway_usage(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        start: datetime,
        end: datetime,
    ) -> List[uuid.UUID]:
        """List distinct flow execution ids with gateway usage in a window.

        Used after a repricing pass to know which stored per-execution cost
        rollups may have gone stale (issue #209). The window is half-open:
        ``start <= timestamp < end``.

        Args:
            db: Database session.
            account_id: Account scope.
            start: Window start (inclusive).
            end: Window end (exclusive).

        Returns:
            Distinct ``flow_execution_id`` values (order not guaranteed).
        """
        rows = (
            db.query(ApiUsage.flow_execution_id)
            .filter(
                ApiUsage.action_type == "model_gateway",
                ApiUsage.account_id == account_id,
                ApiUsage.flow_execution_id.isnot(None),
                ApiUsage.timestamp >= start,
                ApiUsage.timestamp < end,
            )
            .distinct()
            .all()
        )
        return [row.flow_execution_id for row in rows]

    def list_token_detail_repair_candidates(
        self,
        db: Session,
        *,
        account_id: Optional[Union[uuid.UUID, str]] = None,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        limit: int = 1000,
        after_id: Optional[uuid.UUID] = None,
    ) -> List[ApiUsage]:
        """Return gateway rows whose Responses usage details were not normalized.

        Selects ``model_gateway`` rows whose retained
        ``meta_data.usage_details`` carries a Responses detail field
        (``input_tokens_details.cached_tokens`` /
        ``.cache_creation_tokens``, ``output_tokens_details.reasoning_tokens``)
        that holds a usable count (a non-negative integer, as
        ``coerce_token_count`` accepts) while the matching normalized column is
        NULL (#1401). Malformed values are never selected, so every candidate
        can be repaired and bounded runs always make progress.

        Args:
            db: Database session.
            account_id: Optional account scope.
            since: Optional window start (inclusive).
            until: Optional window end (exclusive).
            limit: Maximum rows returned.
            after_id: Keyset cursor; only rows with a greater id.

        Returns:
            Candidate rows ordered by id.
        """
        usage_details = ApiUsage.meta_data["usage_details"]
        input_details = usage_details["input_tokens_details"]
        output_details = usage_details["output_tokens_details"]

        def _usable(value: Any) -> Any:
            # Mirror coerce_token_count, so every candidate is repairable and
            # a bounded run cannot stall on rows it can never fix.
            text = value.astext
            return or_(
                and_(
                    func.jsonb_typeof(value) == "number",
                    text.op("~")(r"^[0-9]+(\.0+)?$"),
                ),
                and_(
                    func.jsonb_typeof(value) == "string",
                    text.op("~")(r"^\s*[0-9]+\s*$"),
                ),
            )

        query = db.query(ApiUsage).filter(
            ApiUsage.action_type == "model_gateway",
            or_(
                and_(
                    ApiUsage.cache_read_tokens.is_(None),
                    _usable(input_details["cached_tokens"]),
                ),
                and_(
                    ApiUsage.cache_creation_tokens.is_(None),
                    _usable(input_details["cache_creation_tokens"]),
                ),
                and_(
                    ApiUsage.reasoning_tokens.is_(None),
                    _usable(output_details["reasoning_tokens"]),
                ),
            ),
        )
        if account_id is not None:
            query = query.filter(ApiUsage.account_id == account_id)
        if since is not None:
            query = query.filter(ApiUsage.timestamp >= since)
        if until is not None:
            query = query.filter(ApiUsage.timestamp < until)
        if after_id is not None:
            query = query.filter(ApiUsage.id > after_id)
        return query.order_by(ApiUsage.id).limit(max(int(limit), 0)).all()

    def fill_token_detail_columns(
        self,
        db: Session,
        *,
        api_usage_id: Union[uuid.UUID, str],
        values: Mapping[str, Optional[int]],
    ) -> Dict[str, int]:
        """Fill NULL normalized token-detail columns on one usage row.

        Only NULL columns are written and only with non-None values, so a
        re-run is a no-op and a recorded value is never overwritten. The
        caller owns the commit.

        Args:
            db: Database session.
            api_usage_id: Target ``ApiUsage`` row id.
            values: Candidate values keyed by column name
                (``cache_read_tokens``, ``cache_creation_tokens``,
                ``reasoning_tokens``).

        Returns:
            The columns actually written, with their new values.
        """
        db_obj = db.query(ApiUsage).filter(ApiUsage.id == api_usage_id).first()
        if db_obj is None:
            return {}
        written: Dict[str, int] = {}
        for column in (
            "cache_read_tokens",
            "cache_creation_tokens",
            "reasoning_tokens",
        ):
            value = values.get(column)
            if value is not None and getattr(db_obj, column) is None:
                setattr(db_obj, column, int(value))
                written[column] = int(value)
        if written:
            db.flush()
        return written

    def update_cost_fields(
        self,
        db: Session,
        *,
        api_usage_id: Union[uuid.UUID, str],
        estimated_cost: Optional[float],
        cost_source: Optional[str],
        currency: Optional[str] = "USD",
        meta_data_patch: Optional[Dict[str, Any]] = None,
        commit: bool = True,
    ) -> Optional[ApiUsage]:
        """Update cost columns on an existing usage row without budget effects.

        Used by repricing: budget spend was charged at request time and is
        deliberately NOT rewritten here — repricing is analytics-only.

        Args:
            db: Database session.
            api_usage_id: Target ``ApiUsage`` row id.
            estimated_cost: New estimated cost (may be None to mark unpriced).
            cost_source: New cost provenance marker.
            currency: ISO-4217 code of the new cost (defaults to USD).
            meta_data_patch: Keys merged into ``meta_data`` (existing keys win
                only when absent from the patch).
            commit: When False, flush only so callers can batch commits.

        Returns:
            The updated row, or None when the row does not exist.
        """
        db_obj = db.query(ApiUsage).filter(ApiUsage.id == api_usage_id).first()
        if db_obj is None:
            return None

        db_obj.estimated_cost = estimated_cost
        db_obj.cost_source = cost_source
        db_obj.currency = currency if estimated_cost is not None else db_obj.currency
        if meta_data_patch:
            merged = dict(db_obj.meta_data or {})
            merged.update(meta_data_patch)
            db_obj.meta_data = merged

        if commit:
            try:
                db.commit()
                db.refresh(db_obj)
            except Exception:
                db.rollback()
                raise
        else:
            db.flush()
        return db_obj

    def repair_anthropic_cache_input(self, db: Session, *, since: datetime) -> int:
        """Store raw Anthropic input written since ``since`` cache inclusive.

        Migration ``20261106_anthropic_cache_input`` backfills the rows that
        existed when it ran. Pods still on the previous release keep writing
        raw (cache exclusive) Anthropic input until the rollout finishes, so
        this pass repeats the same predicate over recent rows once the new
        release is serving. The amount added goes to
        ``meta_data.input_cache_backfill`` like the migration's, so the
        migration's downgrade reverts these rows too (#1955).

        Safe to run from several replicas at once: one pass runs at a time
        (a transaction-scoped advisory lock; a replica that finds it taken
        skips), and the outer ``UPDATE`` re-checks the guard on the row it
        writes, so a row converted by a concurrent writer is never converted
        twice.

        Args:
            db: Database session; committed when the pass ran.
            since: Earliest ``timestamp`` to repair.

        Returns:
            How many rows were converted (0 when another pass holds the lock).
        """
        locked = db.execute(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": ANTHROPIC_CACHE_INPUT_REPAIR_LOCK},
        ).scalar()
        if not locked:
            db.rollback()
            return 0
        result = db.execute(text(ANTHROPIC_CACHE_INPUT_REPAIR_SQL), {"since": since})
        db.commit()
        return int(result.rowcount or 0)

    def get_gateway_attempt_summary(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        runtime_session_id: Union[uuid.UUID, str],
        request_fingerprint: str,
    ) -> Dict[str, Any]:
        """Return prior attempts for the same logical gateway request."""
        if not account_id or not runtime_session_id or not request_fingerprint:
            return {"count": 0, "first_api_usage_id": None}

        rows = (
            db.query(ApiUsage.id)
            .filter(
                ApiUsage.account_id == account_id,
                ApiUsage.runtime_session_id == runtime_session_id,
                ApiUsage.action_type == "model_gateway",
                ApiUsage.meta_data["request_fingerprint"].astext == request_fingerprint,
            )
            .order_by(ApiUsage.timestamp.asc())
            .all()
        )
        return {
            "count": len(rows),
            "first_api_usage_id": str(rows[0].id) if rows else None,
        }

    def get_previous_gateway_input(
        self,
        db: Session,
        *,
        account_id: str,
        ai_model_id: str,
        runtime_session_id: str | None,
        execution_id: str | None,
    ) -> Optional[Dict[str, Any]]:
        """Read the last input observation within the same model conversation.

        Never compare accounts, models, concurrent subagent sessions, or an
        estimated fallback against provider-reported tokens.
        """
        if not runtime_session_id and not execution_id:
            return None
        query = db.query(
            ApiUsage.prompt_tokens, ApiUsage.meta_data, ApiUsage.usage_source
        ).filter(
            ApiUsage.account_id == account_id,
            ApiUsage.ai_model_id == ai_model_id,
            ApiUsage.action_type == "model_gateway",
        )
        if runtime_session_id:
            query = query.filter(ApiUsage.runtime_session_id == runtime_session_id)
        else:
            query = query.filter(ApiUsage.flow_execution_id == execution_id)
        row = query.order_by(ApiUsage.timestamp.desc(), ApiUsage.id.desc()).first()
        if row is None:
            return None
        metadata = row.meta_data or {}
        if metadata.get("usage_estimated") or row.usage_source == "estimated":
            return None
        return {
            "estimated_input_tokens": metadata.get("input_token_estimate"),
            "reported_input_tokens": row.prompt_tokens,
        }

    def get_recent_gateway_outcomes(
        self,
        db: Session,
        *,
        execution_id: Union[uuid.UUID, str],
        limit: int,
    ) -> List[Dict[str, Any]]:
        """Return the newest gateway attempts of one execution, newest first.

        Feeds the repeated-upstream-failure breaker (#1336), which only needs
        the trailing run of outcomes, so the read is bounded by ``limit`` and
        served by the ``flow_execution_id`` index.

        Args:
            db: Database session.
            execution_id: The flow execution whose attempts to read.
            limit: Maximum number of rows to return.

        Returns:
            Dicts with ``status_code``, ``error_class`` and
            ``request_fingerprint`` (``None`` when the row has none).
        """
        if not execution_id or limit <= 0:
            return []
        rows = (
            db.query(
                ApiUsage.status_code,
                ApiUsage.error_class,
                ApiUsage.meta_data["request_fingerprint"].astext.label(
                    "request_fingerprint"
                ),
            )
            .filter(
                ApiUsage.flow_execution_id == execution_id,
                ApiUsage.action_type == "model_gateway",
            )
            .order_by(ApiUsage.timestamp.desc(), ApiUsage.id.desc())
            .limit(limit)
            .all()
        )
        return [
            {
                "status_code": row.status_code,
                "error_class": row.error_class,
                "request_fingerprint": row.request_fingerprint,
            }
            for row in rows
        ]

    def get_first_gateway_failure(
        self,
        db: Session,
        *,
        execution_id: Union[uuid.UUID, str],
        excluded_error_classes: Sequence[str] = (),
    ) -> Optional[Dict[str, Any]]:
        """Return the earliest failure since the execution's last success.

        The repeated-upstream-failure breaker (#1336) reports the trailing
        streak; this is the failure that started the run of failures, so the
        stop summary names the first cause and not only the last (#2288).

        Args:
            db: Database session.
            execution_id: The flow execution whose attempts to read.
            excluded_error_classes: Classes that are not upstream failures
                (client cancels, budget refusals) and are skipped.

        Returns:
            A dict with ``status_code``, ``error_class``, ``provider_name``,
            ``error_detail`` and ``gateway_request_id``, or ``None`` when the
            execution has no such failure.
        """
        if not execution_id:
            return None
        scope = (
            ApiUsage.flow_execution_id == execution_id,
            ApiUsage.action_type == "model_gateway",
        )
        last_success = (
            db.query(func.max(ApiUsage.timestamp))
            .filter(*scope, ApiUsage.status_code < 400)
            .scalar()
        )
        query = db.query(
            ApiUsage.status_code,
            ApiUsage.error_class,
            ApiUsage.provider_name,
            ApiUsage.meta_data["error_detail"].astext.label("error_detail"),
            ApiUsage.meta_data["gateway_request_id"].astext.label("gateway_request_id"),
        ).filter(*scope, own_failure_condition())
        if excluded_error_classes:
            # A provider 4xx (for example a routing 404) is recorded without
            # a class, so a NULL class is kept.
            query = query.filter(
                or_(
                    ApiUsage.error_class.is_(None),
                    ApiUsage.error_class.notin_(list(excluded_error_classes)),
                )
            )
        if last_success is not None:
            query = query.filter(ApiUsage.timestamp > last_success)
        row = query.order_by(ApiUsage.timestamp.asc(), ApiUsage.id.asc()).first()
        if row is None:
            return None
        return {
            "status_code": row.status_code,
            "error_class": row.error_class,
            "provider_name": row.provider_name,
            "error_detail": row.error_detail,
            "gateway_request_id": row.gateway_request_id,
        }

    def get_user_usage(
        self,
        db: Session,
        *,
        username: str,
        days: int = 30,
        account_id: Optional[str] = None,
    ) -> List[ApiUsage]:
        """Get API usage for a specific user within a time period."""
        start_date = datetime.now(timezone.utc) - timedelta(days=days)
        query = (
            db.query(ApiUsage)
            .join(User, ApiUsage.user_id == User.id)
            .filter(User.username == username, ApiUsage.timestamp >= start_date)
        )
        if account_id:
            query = query.filter(User.account_id == account_id)
        return query.order_by(ApiUsage.timestamp.desc()).all()

    def get_endpoint_stats(
        self, db: Session, *, days: int = 30, account_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Get statistics for API endpoints."""
        start_date = datetime.now(timezone.utc) - timedelta(days=days)
        query = db.query(
            ApiUsage.endpoint,
            ApiUsage.method,
            func.count().label("request_count"),
            func.avg(ApiUsage.duration).label("avg_duration"),
            func.min(ApiUsage.duration).label("min_duration"),
            func.max(ApiUsage.duration).label("max_duration"),
        ).filter(ApiUsage.timestamp >= start_date)

        if account_id:
            query = query.join(User, ApiUsage.user_id == User.id).filter(
                User.account_id == account_id
            )

        result = (
            query.group_by(ApiUsage.endpoint, ApiUsage.method)
            .order_by(func.count().desc())
            .all()
        )

        return [
            {
                "endpoint": row.endpoint,
                "method": row.method,
                "request_count": row.request_count,
                "avg_duration": float(row.avg_duration),
                "min_duration": float(row.min_duration),
                "max_duration": float(row.max_duration),
            }
            for row in result
        ]

    def get_user_stats(
        self,
        db: Session,
        *,
        days: int = 30,
        limit: int = 10,
        account_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Get statistics for API users."""
        start_date = datetime.now(timezone.utc) - timedelta(days=days)
        query = (
            db.query(
                User.username,
                func.count().label("request_count"),
                func.avg(ApiUsage.duration).label("avg_duration"),
            )
            .join(User, ApiUsage.user_id == User.id)
            .filter(ApiUsage.timestamp >= start_date)
        )

        if account_id:
            query = query.filter(User.account_id == account_id)

        result = (
            query.group_by(User.username)
            .order_by(func.count().desc())
            .limit(limit)
            .all()
        )

        return [
            {
                "username": row.username,
                "request_count": row.request_count,
                "avg_duration": float(row.avg_duration),
            }
            for row in result
        ]

    def get_for_user_filtered(
        self,
        db: Session,
        *,
        username: str,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        account_id: Optional[str] = None,
        limit: int = 100_000,
    ) -> List[ApiUsage]:
        """Get API usage for a user with optional date filters.

        Caps the result set at ``limit`` to avoid unbounded memory use for
        accounts with very large histories. Callers that need full aggregates
        over huge windows should use ``get_statistics_for_user`` instead.
        """
        query = (
            db.query(ApiUsage)
            .join(User, ApiUsage.user_id == User.id)
            .filter(User.username == username)
        )

        if start_date:
            query = query.filter(ApiUsage.timestamp >= start_date)
        if end_date:
            query = query.filter(ApiUsage.timestamp <= end_date)

        if account_id:
            query = query.filter(User.account_id == account_id)

        return (
            query.order_by(ApiUsage.timestamp.desc(), ApiUsage.id.desc())
            .limit(limit)
            .all()
        )

    def get_statistics_for_user(
        self,
        db: Session,
        *,
        username: str,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        account_id: Optional[str] = None,
        endpoint_limit: int = 50,
    ) -> Dict[str, Any]:
        """Aggregate API usage statistics for a user via SQL GROUP BY.

        When neither ``start_date`` nor ``end_date`` is provided, defaults to
        the last 30 days (inclusive of ``now - 30 days``). Prefer this over
        ``get_for_user_filtered`` for stats endpoints — it never loads raw
        rows into Python.

        Args:
            db: Database session.
            username: Username whose usage to aggregate.
            start_date: Inclusive lower bound on ``timestamp``.
            end_date: Inclusive upper bound on ``timestamp``.
            account_id: Optional account scope via the user's account.
            endpoint_limit: Max endpoints in ``requests_by_endpoint``
                (top N by count DESC). Defaults to 50.

        Returns:
            Dict with ``total_requests``, ``requests_by_date``,
            ``issues_created``, ``issues_updated``, ``issues_closed``,
            and ``requests_by_endpoint``.
        """
        if start_date is None and end_date is None:
            start_date = datetime.now(timezone.utc) - timedelta(days=30)

        base_filter = [
            User.username == username,
        ]
        if start_date is not None:
            base_filter.append(ApiUsage.timestamp >= start_date)
        if end_date is not None:
            base_filter.append(ApiUsage.timestamp <= end_date)
        if account_id is not None:
            base_filter.append(User.account_id == account_id)

        totals_row = (
            db.query(
                func.count(ApiUsage.id).label("total_requests"),
                func.coalesce(
                    func.sum(
                        case((ApiUsage.action_type == "create_issue", 1), else_=0)
                    ),
                    0,
                ).label("issues_created"),
                func.coalesce(
                    func.sum(
                        case((ApiUsage.action_type == "update_issue", 1), else_=0)
                    ),
                    0,
                ).label("issues_updated"),
                func.coalesce(
                    func.sum(case((ApiUsage.action_type == "close_issue", 1), else_=0)),
                    0,
                ).label("issues_closed"),
            )
            .join(User, ApiUsage.user_id == User.id)
            .filter(*base_filter)
            .one()
        )

        day_bucket = func.date_trunc("day", ApiUsage.timestamp)
        by_date_rows = (
            db.query(
                day_bucket.label("day"),
                func.count(ApiUsage.id).label("request_count"),
            )
            .join(User, ApiUsage.user_id == User.id)
            .filter(*base_filter)
            .group_by(day_bucket)
            .order_by(day_bucket.asc())
            .all()
        )
        requests_by_date: Dict[str, int] = {
            row.day.date().isoformat(): int(row.request_count or 0)
            for row in by_date_rows
            if row.day is not None
        }

        by_endpoint_rows = (
            db.query(
                ApiUsage.endpoint,
                func.count(ApiUsage.id).label("request_count"),
            )
            .join(User, ApiUsage.user_id == User.id)
            .filter(*base_filter)
            .group_by(ApiUsage.endpoint)
            .order_by(func.count(ApiUsage.id).desc())
            .limit(endpoint_limit)
            .all()
        )
        requests_by_endpoint: Dict[str, int] = {
            row.endpoint: int(row.request_count or 0) for row in by_endpoint_rows
        }

        return {
            "total_requests": int(totals_row.total_requests or 0),
            "requests_by_date": requests_by_date,
            "issues_created": int(totals_row.issues_created or 0),
            "issues_updated": int(totals_row.issues_updated or 0),
            "issues_closed": int(totals_row.issues_closed or 0),
            "requests_by_endpoint": requests_by_endpoint,
        }

    def get_gateway_usage_summary(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        flow_id: Optional[str] = None,
        runtime_session_id: Optional[str] = None,
        runtime_principal_id: Optional[str] = None,
        ai_model_id: Optional[str] = None,
        api_key_id: Optional[str] = None,
        exclude_retries: bool = False,
        account_ids: Optional[Sequence[str]] = None,
        require_complete_cost: bool = False,
    ) -> Dict[str, Any]:
        """Get aggregated gateway usage totals for an account or flow.

        Args:
            account_ids: When given, aggregate over these accounts instead of
                ``account_id`` alone (account hook H8, for example a parent
                and its children). The caller decides who may read them.
            exclude_retries: When True, rows marked as retries of an earlier
                identical request are excluded. Default False — retried calls
                consume real provider tokens, so they count as spend unless
                the caller explicitly asks to collapse them.
        """
        query = db.query(
            func.count(ApiUsage.id).label("request_count"),
            func.coalesce(
                func.sum(case((ApiUsage.status_code < 400, 1), else_=0)), 0
            ).label("success_count"),
            func.coalesce(func.sum(ApiUsage.prompt_tokens), 0).label("prompt_tokens"),
            func.coalesce(func.sum(ApiUsage.completion_tokens), 0).label(
                "completion_tokens"
            ),
            func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("total_tokens"),
            _gateway_cost(complete=require_complete_cost),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                ApiUsage.estimated_cost.is_(None),
                                ApiUsage.total_tokens > 0,
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("unpriced_requests"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                ApiUsage.estimated_cost.is_(None),
                                ApiUsage.total_tokens > 0,
                            ),
                            ApiUsage.total_tokens,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("unpriced_tokens"),
            *cache_split_columns(),
        ).filter(
            gateway_action_condition(),
            _usage_account_clause(ApiUsage.account_id, account_id, account_ids),
            exclude_customer_overhead_condition(),
            ApiUsage.timestamp >= start_date,
            ApiUsage.timestamp < end_date,
        )

        if flow_id:
            query = query.filter(ApiUsage.flow_id == flow_id)
        if runtime_session_id:
            query = query.filter(ApiUsage.runtime_session_id == runtime_session_id)
        if runtime_principal_id:
            query = query.filter(ApiUsage.runtime_principal_id == runtime_principal_id)
        if ai_model_id:
            query = query.filter(ApiUsage.ai_model_id == ai_model_id)
        if api_key_id:
            query = query.filter(ApiUsage.api_key_id == api_key_id)
        if exclude_retries:
            query = query.filter(
                or_(ApiUsage.is_retry.is_(None), ApiUsage.is_retry.is_(False))
            )

        row = query.one_or_none()
        if row is None:
            return {
                "request_count": 0,
                "success_count": 0,
                "error_count": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "estimated_cost": 0.0,
                "unpriced_requests": 0,
                "unpriced_tokens": 0,
                **EMPTY_CACHE_SPLIT,
            }
        # Apart, so the totals stay on the covering index: whose call failed is
        # only in the metadata, and only the failed rows are read for it.
        error_count = (
            query.filter(own_failure_condition())
            .with_entities(func.count(ApiUsage.id))
            .scalar()
        )
        return {
            "request_count": int(row.request_count or 0),
            "success_count": int(row.success_count or 0),
            "error_count": int(error_count or 0),
            "prompt_tokens": int(row.prompt_tokens or 0),
            "completion_tokens": int(row.completion_tokens or 0),
            "total_tokens": int(row.total_tokens or 0),
            "estimated_cost": float(row.estimated_cost)
            if row.estimated_cost is not None
            else None,
            "unpriced_requests": int(row.unpriced_requests or 0),
            "unpriced_tokens": int(row.unpriced_tokens or 0),
            **cache_split_from_row(row),
        }

    def get_unpriced_model_breakdown(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        runtime_principal_id: Optional[str] = None,
        exclude_retries: bool = False,
        limit: int = 10,
    ) -> List[Dict[str, Any]]:
        """Group still-unpriced gateway rows by model for the cost banner.

        Uses the exact ``unpriced`` predicate of
        :meth:`get_gateway_usage_summary` (``estimated_cost IS NULL AND
        total_tokens > 0``) so the per-model rows explain the aggregate
        ``unpriced_requests``/``unpriced_tokens`` counts shown next to them.

        Args:
            db: Database session.
            account_id: Account whose gateway usage is aggregated.
            start_date: Inclusive lower bound on usage timestamp.
            end_date: Exclusive upper bound on usage timestamp.
            runtime_principal_id: Restrict to a single runtime principal.
            exclude_retries: When True, rows marked as retries of an earlier
                identical request are excluded. Mirrors the predicate in
                :meth:`get_gateway_usage_summary` exactly, so with
                ``exclude_retries=True`` the per-model rows cannot sum above
                the headline counts.
            limit: Maximum number of models returned, ordered by unpriced
                tokens descending so the biggest offenders name themselves
                first.

        Returns:
            One dict per model with ``model``, ``requests`` and ``tokens``,
            ordered by tokens descending.
        """
        model_label = func.coalesce(usage_alias(db, account_id), "unknown")
        query = db.query(
            model_label.label("model"),
            func.count(ApiUsage.id).label("requests"),
            func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("tokens"),
        ).filter(
            gateway_action_condition(),
            ApiUsage.account_id == account_id,
            exclude_customer_overhead_condition(),
            ApiUsage.timestamp >= start_date,
            ApiUsage.timestamp < end_date,
            ApiUsage.estimated_cost.is_(None),
            ApiUsage.total_tokens > 0,
        )
        if runtime_principal_id:
            query = query.filter(ApiUsage.runtime_principal_id == runtime_principal_id)
        if exclude_retries:
            query = query.filter(
                or_(ApiUsage.is_retry.is_(None), ApiUsage.is_retry.is_(False))
            )
        query = (
            query.group_by(model_label)
            .order_by(func.coalesce(func.sum(ApiUsage.total_tokens), 0).desc())
            .limit(limit)
        )
        return [
            {
                "model": str(row.model),
                "requests": int(row.requests or 0),
                "tokens": int(row.tokens or 0),
            }
            for row in query.all()
        ]

    def get_rate_limit_summary(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        runtime_principal_id: Optional[str] = None,
        breakdown_limit: int = 25,
    ) -> Dict[str, Any]:
        """Aggregate upstream 429 telemetry for an account window (#136).

        "Blocked" time is the sum of provider-advised ``Retry-After`` values
        observed on 429 responses (``rate_limit_retry_after_ms``): a lower
        bound on real wall-clock stall, never an estimate. Subtype counts
        come from ``meta_data["rate_limit"]["subtype"]`` recorded at capture
        time.

        Args:
            db: Database session.
            account_id: Account whose gateway traffic is aggregated.
            start_date: Inclusive lower bound on usage timestamp.
            end_date: Exclusive upper bound on usage timestamp.
            runtime_principal_id: Restrict to a single runtime principal.
            breakdown_limit: Max rows per breakdown, ordered by 429 count.

        Returns:
            Dict with ``totals`` (429 count, blocked ms, last-hit timestamp,
            subtype counts) plus ``by_model`` and ``by_session`` breakdowns.
        """
        base_filters = [
            ApiUsage.action_type == "model_gateway",
            ApiUsage.account_id == account_id,
            ApiUsage.status_code == 429,
            # Local budget denials and hosted-credit holds also return 429;
            # neither represents a provider rate limit.
            func.coalesce(ApiUsage.error_class, "").notin_(
                ("budget_exceeded", "hosted_credit_reserved")
            ),
            exclude_customer_overhead_condition(),
            ApiUsage.timestamp >= start_date,
            ApiUsage.timestamp < end_date,
        ]
        if runtime_principal_id:
            base_filters.append(ApiUsage.runtime_principal_id == runtime_principal_id)

        subtype_expr = ApiUsage.meta_data["rate_limit"]["subtype"].astext
        totals_row = (
            db.query(
                func.count(ApiUsage.id).label("rate_limited_requests"),
                func.coalesce(func.sum(ApiUsage.rate_limit_retry_after_ms), 0).label(
                    "blocked_ms"
                ),
                func.max(ApiUsage.timestamp).label("last_rate_limited_at"),
                func.coalesce(
                    func.sum(case((subtype_expr == "quota_exhausted", 1), else_=0)),
                    0,
                ).label("quota_exhausted_count"),
                func.coalesce(
                    func.sum(case((subtype_expr == "transient", 1), else_=0)), 0
                ).label("transient_count"),
            )
            .filter(*base_filters)
            .one()
        )

        totals = {
            "rate_limited_requests": int(totals_row.rate_limited_requests or 0),
            "blocked_ms": int(totals_row.blocked_ms or 0),
            "last_rate_limited_at": totals_row.last_rate_limited_at,
            "quota_exhausted_count": int(totals_row.quota_exhausted_count or 0),
            "transient_count": int(totals_row.transient_count or 0),
        }
        if breakdown_limit == 0:
            return {"totals": totals, "by_model": [], "by_session": []}

        alias = usage_alias(db, account_id)
        by_model_rows = (
            db.query(
                alias.label("model_alias"),
                ApiUsage.provider_name,
                func.count(ApiUsage.id).label("rate_limited_requests"),
                func.coalesce(func.sum(ApiUsage.rate_limit_retry_after_ms), 0).label(
                    "blocked_ms"
                ),
                func.max(ApiUsage.timestamp).label("last_rate_limited_at"),
            )
            .filter(*base_filters)
            .group_by(alias, ApiUsage.provider_name)
            .order_by(func.count(ApiUsage.id).desc())
            .limit(breakdown_limit)
            .all()
        )

        by_session_rows = (
            db.query(
                ApiUsage.runtime_session_id,
                func.max(ApiUsage.runtime_principal_name).label(
                    "runtime_principal_name"
                ),
                func.count(ApiUsage.id).label("rate_limited_requests"),
                func.coalesce(func.sum(ApiUsage.rate_limit_retry_after_ms), 0).label(
                    "blocked_ms"
                ),
                func.max(ApiUsage.timestamp).label("last_rate_limited_at"),
            )
            # Start the history walk only at sessions with matching provider
            # 429s. Their ancestors and conflicting links still span all time.
            .filter(*base_filters, _cost_visibility(account_id, base_filters, None))
            .group_by(ApiUsage.runtime_session_id)
            .order_by(func.count(ApiUsage.id).desc())
            .limit(breakdown_limit)
            .all()
        )

        return {
            "totals": totals,
            "by_model": [
                {
                    "model_alias": row.model_alias,
                    "provider_name": row.provider_name,
                    "rate_limited_requests": int(row.rate_limited_requests or 0),
                    "blocked_ms": int(row.blocked_ms or 0),
                    "last_rate_limited_at": row.last_rate_limited_at,
                }
                for row in by_model_rows
            ],
            "by_session": [
                {
                    "runtime_session_id": (
                        str(row.runtime_session_id) if row.runtime_session_id else None
                    ),
                    "runtime_principal_name": row.runtime_principal_name,
                    "rate_limited_requests": int(row.rate_limited_requests or 0),
                    "blocked_ms": int(row.blocked_ms or 0),
                    "last_rate_limited_at": row.last_rate_limited_at,
                }
                for row in by_session_rows
            ],
        }

    def latest_model_window(
        self, db: Session, *, account_id: Any, model_id: Any, provider: str, alias: str
    ) -> tuple[datetime, dict[str, Any]] | None:
        """Read the newest observation for this registration via the snapshot index."""
        row = db.execute(
            text(f"""
                SELECT timestamp, meta_data -> 'rate_limit' AS snapshot
                FROM api_usage
                WHERE account_id = :account_id AND {_RATE_LIMIT_SNAPSHOT_ROWS}
                  AND COALESCE(provider_name, '') = :provider
                  AND COALESCE(model_alias, '') = :alias
                  AND ai_model_id = :model_id
                ORDER BY timestamp DESC LIMIT 1
            """),
            {
                "account_id": str(account_id),
                "provider": provider,
                "alias": alias,
                "model_id": str(model_id),
            },
        ).first()
        return (row.timestamp, row.snapshot) if row else None

    def get_latest_rate_limit_snapshots(
        self,
        db: Session,
        *,
        account_id: str,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """Latest observed rate-limit header snapshot per provider/model.

        Returns the most recent usage row carrying a
        ``meta_data["rate_limit"]`` snapshot for each (provider, model alias)
        pair: the headroom signal as last observed from real provider
        responses, with its observation timestamp so callers can label
        staleness honestly.

        Args:
            db: Database session.
            account_id: Account whose snapshots are returned.
            limit: Maximum number of (provider, model) groups.

        Returns:
            One dict per group with the snapshot, observation timestamp,
            status code, and upstream credential type.
        """
        # A skip scan over ix_api_usage_rate_limit_snapshot: walk the
        # distinct (provider, model) pairs one index probe at a time, then
        # take each pair's newest row. A DISTINCT ON over the rows read every
        # gateway row in the account's history (#1582). Names are compared
        # coalesced, as the index stores them; NULL and '' fall in one group.
        rows = (
            db.execute(
                text(
                    f"""
                    WITH RECURSIVE pairs(provider_key, model_key) AS (
                        (SELECT COALESCE(provider_name, ''), COALESCE(model_alias, '')
                         FROM api_usage
                         WHERE account_id = :account_id AND {_RATE_LIMIT_SNAPSHOT_ROWS}
                         ORDER BY 1, 2
                         LIMIT 1)
                        UNION ALL
                        SELECT next_pair.provider_key, next_pair.model_key
                        FROM pairs
                        CROSS JOIN LATERAL (
                            SELECT COALESCE(provider_name, '') AS provider_key,
                                   COALESCE(model_alias, '') AS model_key
                            FROM api_usage
                            WHERE account_id = :account_id
                              AND {_RATE_LIMIT_SNAPSHOT_ROWS}
                              AND (COALESCE(provider_name, ''), COALESCE(model_alias, ''))
                                  > (pairs.provider_key, pairs.model_key)
                            ORDER BY 1, 2
                            LIMIT 1
                        ) AS next_pair
                    )
                    SELECT latest.provider_name, latest.model_alias,
                           latest.timestamp, latest.status_code,
                           latest.upstream_credential_type, latest.rate_limit
                    FROM (SELECT * FROM pairs ORDER BY 1, 2 LIMIT :limit) AS pair
                    CROSS JOIN LATERAL (
                        SELECT provider_name, model_alias, timestamp, status_code,
                               meta_data ->> 'upstream_credential_type'
                                   AS upstream_credential_type,
                               meta_data -> 'rate_limit' AS rate_limit
                        FROM api_usage
                        WHERE account_id = :account_id
                          AND {_RATE_LIMIT_SNAPSHOT_ROWS}
                          AND COALESCE(provider_name, '') = pair.provider_key
                          AND COALESCE(model_alias, '') = pair.model_key
                        ORDER BY timestamp DESC
                        LIMIT 1
                    ) AS latest
                    ORDER BY pair.provider_key, pair.model_key
                    """
                ),
                {"account_id": str(account_id), "limit": limit},
            )
            .mappings()
            .all()
        )
        renames = alias_renames(db, account_id)
        newest: dict[tuple[Any, Any], Any] = {}
        for row in rows:
            named = (
                row["provider_name"],
                current_alias(renames, row["model_alias"]),
            )
            if named not in newest or row["timestamp"] > newest[named]["timestamp"]:
                newest[named] = row
        return [
            {
                "provider_name": provider_name,
                "model_alias": model_alias,
                "observed_at": row["timestamp"],
                "status_code": row["status_code"],
                "upstream_credential_type": row["upstream_credential_type"],
                "rate_limit": row["rate_limit"] or {},
            }
            for (provider_name, model_alias), row in newest.items()
        ]

    def get_gateway_usage_totals_for_models(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        ai_model_ids: Sequence[str],
    ) -> dict[str, dict[str, Any]]:
        """Return recorded gateway request, token and cost totals by model."""
        if not ai_model_ids:
            return {}

        rows = (
            db.query(
                ApiUsage.ai_model_id,
                func.count(ApiUsage.id).label("request_count"),
                func.sum(ApiUsage.prompt_tokens).label("prompt_tokens"),
                func.sum(ApiUsage.completion_tokens).label("completion_tokens"),
                func.sum(ApiUsage.total_tokens).label("total_tokens"),
                _gateway_cost(complete=True),
            )
            .filter(
                ApiUsage.account_id == account_id,
                gateway_action_condition(),
                exclude_customer_overhead_condition(),
                ApiUsage.timestamp >= start_date,
                ApiUsage.timestamp < end_date,
                ApiUsage.ai_model_id.in_(list(ai_model_ids)),
            )
            .group_by(ApiUsage.ai_model_id)
            .all()
        )
        return {
            str(row.ai_model_id): {
                "request_count": int(row.request_count or 0),
                "prompt_tokens": int(row.prompt_tokens or 0),
                "completion_tokens": int(row.completion_tokens or 0),
                "total_tokens": int(row.total_tokens or 0),
                "estimated_cost": float(row.estimated_cost)
                if row.estimated_cost is not None
                else None,
            }
            for row in rows
        }

    def sum_gateway_model_cost(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        ai_model_ids: Sequence[str],
    ) -> float | None:
        """Sum recorded cost for the selected models and account window."""
        if not ai_model_ids:
            return 0.0
        total = (
            db.query(_gateway_cost(complete=True))
            .filter(
                ApiUsage.account_id == account_id,
                gateway_action_condition(),
                exclude_customer_overhead_condition(),
                ApiUsage.timestamp >= start_date,
                ApiUsage.timestamp < end_date,
                ApiUsage.ai_model_id.in_(list(ai_model_ids)),
            )
            .scalar()
        )
        return float(total) if total is not None else None

    def count_gateway_model_failures_since(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        failed_since: Mapping[str, datetime],
    ) -> dict[str, int]:
        """Count account gateway failures after each model's marker."""
        if not failed_since:
            return {}
        rows = (
            db.query(ApiUsage.ai_model_id, func.count(ApiUsage.id))
            .filter(
                ApiUsage.account_id == account_id,
                gateway_action_condition(),
                exclude_customer_overhead_condition(),
                own_failure_condition(),
                ApiUsage.timestamp >= start_date,
                ApiUsage.timestamp < end_date,
                or_(
                    *(
                        and_(
                            ApiUsage.ai_model_id == model_id,
                            ApiUsage.timestamp > moment,
                        )
                        for model_id, moment in failed_since.items()
                    )
                ),
            )
            .group_by(ApiUsage.ai_model_id)
            .all()
        )
        counts = {str(model_id): count for model_id, count in rows}
        return {model_id: counts.get(model_id, 0) for model_id in failed_since}

    def covered_models(
        self,
        db: Session,
        *,
        account_id: str,
        ai_model_ids: Sequence[str],
        start_date: datetime,
        end_date: datetime,
    ) -> Dict[str, Optional[bool]]:
        """Say which models a subscription paid for, from their newest requests.

        The per-model totals do not read ``cost_source``: it is not part of
        their covering indexes. This reads at most ``_COVERED_SAMPLE`` requests
        per model through ``ix_api_usage_account_model_ts``, so the work is
        bounded whatever the traffic.

        Args:
            db: Database session.
            account_id: Account whose usage is read.
            ai_model_ids: Models to check; pass only those with a zero total.
            start_date: Inclusive lower bound on usage timestamp.
            end_date: Exclusive upper bound on usage timestamp.

        Returns:
            Per model id: True when a subscription covered one of the requests
            read, False when none of its requests was covered, None when there
            are more requests than were read. Models without a request are
            absent.
        """
        if not ai_model_ids:
            return {}
        newest = (
            select(
                (
                    ApiUsage.cost_source.is_not_distinct_from(
                        literal_column("'subscription'")
                    )
                ).label("covered")
            )
            .where(
                ApiUsage.account_id == account_id,
                ApiUsage.ai_model_id == models.AIModel.id,
                gateway_action_condition(),
                exclude_customer_overhead_condition(),
                ApiUsage.timestamp >= start_date,
                ApiUsage.timestamp < end_date,
            )
            .order_by(ApiUsage.timestamp.desc(), ApiUsage.id.desc())
            .limit(_COVERED_SAMPLE + 1)
            .lateral()
        )
        rows = db.execute(
            select(
                models.AIModel.id,
                func.bool_or(newest.c.covered),
                func.count(),
            )
            .join(newest, literal_column("true"))
            .where(models.AIModel.id.in_(list(ai_model_ids)))
            .group_by(models.AIModel.id)
        )
        return {
            str(model): True if covered else None if read > _COVERED_SAMPLE else False
            for model, covered, read in rows
        }

    def observed_cache_shares(
        self,
        db: Session,
        *,
        account_id: uuid.UUID | str,
        ai_model_ids: Sequence[uuid.UUID | str],
        since: datetime,
    ) -> dict[str, float]:
        """Return how much of each model's input this account read from cache.

        Reads at most ``_CACHE_SHARE_SAMPLE`` of the newest requests per model,
        so the work is bounded whatever the traffic. A request whose provider
        reported nothing about caching is not counted as a miss; see
        :func:`cache_covered_condition`.

        Args:
            db: Database session.
            account_id: Account whose usage is read.
            ai_model_ids: Models to look up.
            since: Inclusive lower bound on usage timestamp.

        Returns:
            Per model id, cached input over input, from 0 to 1. Models with
            fewer than ``_CACHE_SHARE_MINIMUM`` such requests are absent.
        """
        if not ai_model_ids:
            return {}
        newest = (
            select(
                ApiUsage.prompt_tokens.label("prompt"),
                func.coalesce(ApiUsage.cache_read_tokens, 0).label("cached"),
            )
            .where(
                ApiUsage.account_id == account_id,
                ApiUsage.ai_model_id == models.AIModel.id,
                gateway_action_condition(),
                exclude_customer_overhead_condition(),
                ApiUsage.timestamp >= since,
                ApiUsage.prompt_tokens > 0,
                cache_covered_condition(),
                func.coalesce(ApiUsage.cache_read_tokens, 0).between(
                    0, ApiUsage.prompt_tokens
                ),
            )
            .order_by(ApiUsage.timestamp.desc(), ApiUsage.id.desc())
            .limit(_CACHE_SHARE_SAMPLE)
            .lateral()
        )
        rows = db.execute(
            select(
                models.AIModel.id,
                func.sum(newest.c.cached),
                func.sum(newest.c.prompt),
            )
            .join(newest, literal_column("true"))
            .where(models.AIModel.id.in_(list(ai_model_ids)))
            .group_by(models.AIModel.id)
            .having(func.count() >= _CACHE_SHARE_MINIMUM)
        )
        return {str(model): float(cached / prompt) for model, cached, prompt in rows}

    def get_gateway_usage_by_model(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        flow_id: Optional[str] = None,
        runtime_session_id: Optional[str] = None,
        runtime_principal_id: Optional[str] = None,
        flow_execution_id: Optional[str] = None,
        api_key_id: Optional[str] = None,
        ai_model_ids: Optional[Sequence[str]] = None,
        failed_since: Optional[Mapping[str, datetime]] = None,
        digest_ranking: bool = False,
        include_zero_priced_count: bool = True,
        include_failures: bool = True,
        limit: Optional[int] = 20,
        account_ids: Optional[Sequence[str]] = None,
        require_complete_cost: bool = False,
    ) -> List[Dict[str, Any]]:
        """Group gateway usage by model.

        Args:
            db: Database session.
            account_id: Account whose gateway usage is aggregated.
            account_ids: When given, aggregate over these accounts instead of
                ``account_id`` alone (account hook H8).
            start_date: Inclusive lower bound on usage timestamp.
            end_date: Exclusive upper bound on usage timestamp.
            flow_id: Restrict to a single flow.
            runtime_session_id: Restrict to a single runtime session.
            runtime_principal_id: Restrict to a single runtime principal.
            flow_execution_id: Restrict to a single flow execution.
            api_key_id: Restrict to a single API key.
            ai_model_ids: Restrict aggregation to these model ids. Applied in
                SQL, before the row limit, so callers that need a total for a
                known set of models cannot lose rows to the limit. An empty
                sequence yields no rows.
            failed_since: Optional mapping of model id to a moment to count
                failures after. The console uses it to answer "how many times
                has this failed since it was marked fixed?" The failure
                aggregate includes this count. Models absent from the
                mapping get ``0``.
            digest_ranking: Return the full-window top three named model
                identities plus a bucket row with unknown, remaining and total
                request counts, rather than the normal cost breakdown shape.
            include_zero_priced_count: Count zero-priced requests excluding
                subscriptions and client cancellations. Pass False to skip this work and return
                zero for that field when the caller does not read it.
            include_failures: Count failed requests and find the last
                successful request. Pass False to skip both reads and leave
                those fields empty when the caller only adds up cost.
            require_complete_cost: Return null for a model total if any receipt
                is unpriced, and the priced subtotal as ``priced_cost``.
                Otherwise keep the priced subtotal and report
                whether the group had any recorded price.
            limit: Maximum number of grouped rows, ordered by request count
                descending. Pass ``None`` to return every group — required by
                callers that SUM the result (e.g. spend caps), since a
                request-count-ordered truncation silently drops low-volume,
                high-cost models from the sum.

        Returns:
            One dict per (model, alias, provider) group with request counts,
            token totals, estimated cost, how many of those requests carried no
            price, how many were priced at exactly zero, how many failed, when
            the model was last called, when a request of the caller last
            succeeded or failed, and how many of the failures came after the ``failed_since`` moment for that model.
        """
        # A request with no price and a request priced at zero look identical
        # in a cost total and mean opposite things: the first is a hole in the
        # price list, the second is a deliberate (or mistaken) $0. They are
        # counted apart so the console can say which one it is.
        #
        # ``unpriced`` matches ``get_gateway_usage_summary`` exactly, so the
        # per-model counts sum to the account total the same page shows.
        unpriced_condition = and_(
            ApiUsage.estimated_cost.is_(None),
            ApiUsage.total_tokens > 0,
        )
        # Subscription traffic is recorded at $0 on purpose and is not a
        # pricing question, so "priced at zero" leaves it out. The count reads
        # ix_api_usage_customer_zero_status, which covers these rows:
        # an account that routes subscriptions through the gateway has
        # hundreds of thousands of subscription zeros and a handful of others,
        # and counting the former to subtract them cost seconds per request.
        # Literals, not parameters, so a generic prepared plan can still prove
        # the index predicate (see gateway_action_condition).
        # A cancelled stream can have estimated input but no provider usage.
        # Keep the request and its recorded cost in all other aggregates.
        zero_priced_condition = zero_price_alert_condition()
        failed_condition = own_failure_condition()
        # One OR branch per model the caller asked about, which is bounded by
        # the models on the page. Without a mapping the column is a constant,
        # so the plan is exactly what it was before this argument existed.
        if failed_since:
            failed_since_condition = and_(
                failed_condition,
                or_(
                    *[
                        and_(
                            ApiUsage.ai_model_id == model_id,
                            ApiUsage.timestamp > moment,
                        )
                        for model_id, moment in failed_since.items()
                    ]
                ),
            )
            failed_since_column = func.coalesce(
                func.sum(case((failed_since_condition, 1), else_=0)), 0
            )
        else:
            failed_since_column = literal_column("0")
        alias = usage_alias(db, account_id)
        query = db.query(
            ApiUsage.ai_model_id,
            alias.label("model_alias"),
            ApiUsage.provider_name,
            func.count(ApiUsage.id).label("request_count"),
            func.coalesce(func.sum(ApiUsage.prompt_tokens), 0).label("prompt_tokens"),
            func.coalesce(func.sum(ApiUsage.completion_tokens), 0).label(
                "completion_tokens"
            ),
            func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("total_tokens"),
            # A session can show a partial subtotal. Keep the raw NULL when
            # even a tokenless group has no price, until after recording coverage.
            _gateway_cost(complete=True)
            if require_complete_cost
            else func.sum(ApiUsage.estimated_cost).label("estimated_cost"),
            func.coalesce(func.sum(ApiUsage.estimated_cost), 0.0).label("priced_cost"),
            func.coalesce(func.sum(case((unpriced_condition, 1), else_=0)), 0).label(
                "unpriced_request_count"
            ),
            func.max(ApiUsage.timestamp).label("last_request_at"),
            *cache_split_columns(),
        ).filter(
            # Aggregate by model identity; aliases that share ai_model_id still
            # appear as separate groups when model_alias differs (intentional —
            # callers often filter/sort by the client-visible alias).
            gateway_action_condition(),
            _usage_account_clause(ApiUsage.account_id, account_id, account_ids),
            exclude_customer_overhead_condition(),
        )
        if start_date:
            query = query.filter(ApiUsage.timestamp >= start_date)
        if end_date:
            query = query.filter(ApiUsage.timestamp < end_date)
        if flow_id:
            query = query.filter(ApiUsage.flow_id == flow_id)
        if runtime_session_id and flow_execution_id:
            query = query.filter(
                or_(
                    ApiUsage.runtime_session_id == runtime_session_id,
                    and_(
                        ApiUsage.runtime_session_id.is_(None),
                        ApiUsage.flow_execution_id == flow_execution_id,
                    ),
                )
            )
        elif runtime_session_id:
            query = query.filter(ApiUsage.runtime_session_id == runtime_session_id)
        elif flow_execution_id:
            query = query.filter(ApiUsage.flow_execution_id == flow_execution_id)
        if runtime_principal_id:
            query = query.filter(ApiUsage.runtime_principal_id == runtime_principal_id)
        if api_key_id:
            query = query.filter(ApiUsage.api_key_id == api_key_id)
        if ai_model_ids is not None:
            query = query.filter(ApiUsage.ai_model_id.in_(list(ai_model_ids)))

        if digest_ranking:
            # Labels are joined once, scoped to the owning account. Preserve
            # the existing (model, alias, provider) identity for known groups.
            model_name = func.coalesce(
                func.nullif(func.trim(alias), ""),
                func.nullif(func.trim(models.AIModel.name), ""),
            )
            known = model_name.isnot(None)
            identity = case(
                (
                    known,
                    cast(
                        func.json_build_array(
                            cast(ApiUsage.ai_model_id, String),
                            alias,
                            ApiUsage.provider_name,
                        ),
                        String,
                    ),
                ),
                else_="",
            )
            grouped = (
                query.outerjoin(
                    models.AIModel,
                    and_(
                        models.AIModel.id == ApiUsage.ai_model_id,
                        models.AIModel.account_id == ApiUsage.account_id,
                    ),
                )
                .with_entities(
                    identity.label("identity"),
                    model_name.label("name"),
                    literal_column("NULL").label("agent_id"),
                    func.count(ApiUsage.id).label("request_count"),
                )
                .group_by(identity, model_name)
                .subquery()
            )
            return self._gateway_ranking(db, grouped)

        model_key = (
            ApiUsage.ai_model_id,
            alias.label("model_alias"),
            ApiUsage.provider_name,
        )
        base_query = query
        query = query.group_by(*model_key).order_by(func.count(ApiUsage.id).desc())
        if limit is not None:
            query = query.limit(limit)
        # Keep the optional aggregates on their own indexes and join only
        # their grouped results, so the totals still use their covering index.
        aggregates = []
        if include_zero_priced_count:
            aggregates.append(
                base_query.with_entities(
                    *model_key,
                    func.count().label("zero_priced_request_count"),
                    func.max(ApiUsage.timestamp).label("zero_priced_last_at"),
                )
                .filter(zero_priced_condition)
                .group_by(*model_key)
                .subquery()
            )
        if include_failures:
            aggregates.append(
                base_query.with_entities(
                    *model_key,
                    func.count(ApiUsage.id).label("failed"),
                    failed_since_column.label("failed_since"),
                    # The console uses the newest failure to resurface a
                    # dismissed attention item when another failure arrives.
                    func.max(ApiUsage.timestamp).label("last_failure_at"),
                )
                .filter(failed_condition)
                .group_by(*model_key)
                .subquery()
            )
        if aggregates:
            totals = query.subquery()
            combined = db.query(totals)
            key_names = tuple(column.key for column in model_key)
            # PostgreSQL array equality matches null elements and can use
            # a hash join when the report has many distinct model identities.
            totals_key = array([cast(totals.c[name], String) for name in key_names])
            for aggregate in aggregates:
                aggregate_key = array(
                    [cast(aggregate.c[name], String) for name in key_names]
                )
                combined = combined.outerjoin(
                    aggregate, totals_key == aggregate_key
                ).add_columns(
                    *(column for column in aggregate.c if column.key not in key_names)
                )
            rows = combined.order_by(totals.c.request_count.desc()).all()
        else:
            rows = query.all()
        # A summary that Preloop wrote does not prove that the caller's own
        # requests work. One index lookup per model, newest first, so that the
        # metadata of all the other rows is never read.
        successes: dict[Any, Any] = {}
        model_ids = {row.ai_model_id for row in rows if row.ai_model_id}
        if include_failures and model_ids:
            asked = (
                select(models.AIModel.id).where(models.AIModel.id.in_(model_ids))
            ).subquery()
            newest = (
                base_query.with_entities(ApiUsage.timestamp)
                .filter(
                    ApiUsage.ai_model_id == asked.c.id,
                    ApiUsage.status_code < literal_column("400"),
                    internal_purpose_condition().is_not(true()),
                )
                .order_by(ApiUsage.timestamp.desc())
                .limit(1)
                .correlate(asked)
                .scalar_subquery()
            )
            successes = {uid: at for uid, at in db.query(asked.c.id, newest)}
        return [
            {
                "ai_model_id": str(row.ai_model_id) if row.ai_model_id else None,
                "model_alias": row.model_alias,
                "provider_name": row.provider_name,
                "request_count": int(row.request_count or 0),
                "prompt_tokens": int(row.prompt_tokens or 0),
                "completion_tokens": int(row.completion_tokens or 0),
                "total_tokens": int(row.total_tokens or 0),
                "cost_is_known": row.estimated_cost is not None,
                "estimated_cost": float(row.estimated_cost)
                if row.estimated_cost is not None
                else (None if require_complete_cost else 0.0),
                # A complete cost hides its subtotal; name the priced part apart.
                **(
                    {"priced_cost": float(row.priced_cost)}
                    if require_complete_cost
                    else {}
                ),
                "unpriced_request_count": int(row.unpriced_request_count or 0),
                "zero_priced_request_count": int(
                    getattr(row, "zero_priced_request_count", None) or 0
                ),
                "zero_priced_last_at": getattr(row, "zero_priced_last_at", None),
                "failed_request_count": int(getattr(row, "failed", None) or 0),
                "failed_request_count_since": int(
                    getattr(row, "failed_since", None) or 0
                ),
                "last_request_at": row.last_request_at,
                "last_success_at": successes.get(row.ai_model_id),
                "last_failure_at": getattr(row, "last_failure_at", None),
                **cache_split_from_row(row),
            }
            for row in rows
        ]

    def _gateway_ranking(
        self, db: Session, grouped: Any, *, limit: Optional[int] = 3
    ) -> List[Dict[str, Any]]:
        """Return three known identities and a total-bearing unknown bucket.

        Window totals retain the entire population while the result is bounded
        to four rows. Unknown labels never occupy a known identity's slot.
        """
        known = grouped.c.name.isnot(None)
        ranked = db.query(
            grouped,
            func.row_number()
            .over(
                partition_by=known,
                order_by=(grouped.c.request_count.desc(), grouped.c.identity.asc()),
            )
            .label("rank"),
            func.sum(grouped.c.request_count).over().label("total"),
            func.sum(case((known, 0), else_=grouped.c.request_count))
            .over()
            .label("unknown"),
        ).subquery()
        rows = (
            db.query(ranked)
            .filter(
                or_(
                    and_(
                        ranked.c.name.isnot(None),
                        true() if limit is None else ranked.c.rank <= limit,
                    ),
                    and_(ranked.c.name.is_(None), ranked.c.rank == 1),
                )
            )
            .order_by(ranked.c.name.is_(None), ranked.c.rank)
            .all()
        )
        if not rows:
            return []
        entries = [
            {
                "identity": row.identity,
                "name": row.name,
                "agent_id": str(row.agent_id) if row.agent_id else None,
                "request_count": int(row.request_count),
            }
            for row in rows
            if row.name is not None
        ]
        # Same display label does not collapse distinct stable identities.
        duplicate_names = {
            entry["name"]
            for entry in entries
            if sum(other["name"] == entry["name"] for other in entries) > 1
        }
        for entry in entries:
            if entry["name"] in duplicate_names:
                entry["name"] += (
                    f" ({sha256(entry['identity'].encode()).hexdigest()[:8]})"
                )
        total = int(rows[0].total)
        unknown = int(rows[0].unknown)
        other = total - unknown - sum(entry["request_count"] for entry in entries)
        return entries + [
            {
                "identity": "",
                "name": None,
                "agent_id": None,
                "request_count": unknown,
                "other_count": other,
                "total_count": total,
            }
        ]

    def get_gateway_usage_by_agent(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        user_id: Optional[str] = None,
        limit: Optional[int] = 3,
    ) -> List[Dict[str, Any]]:
        """Rank agents over every qualifying request in the exact window.

        Direct account-owned managed principals take precedence over a
        session's managed agent, then named stored principals. Account-scoped
        scalar session resolution prevents even legacy duplicate associations
        from multiplying requests. No flow association creates an extra row.
        """
        window = and_(
            ApiUsage.account_id == account_id,
            ApiUsage.user_id == user_id if user_id is not None else true(),
            ApiUsage.action_type == literal_column("'model_gateway'"),
            exclude_customer_overhead_condition(),
            ApiUsage.timestamp >= start_date,
            ApiUsage.timestamp < end_date,
        )
        receipts, visible = spend_visibility.report_usage(account_id, window)
        # Keep hidden requests in the population, grouped separately.
        stored_identity = (
            ApiUsage.runtime_session_id,
            ApiUsage.account_id,
            ApiUsage.runtime_principal_type,
            ApiUsage.runtime_principal_id,
            ApiUsage.runtime_principal_name,
            visible.label("identifiable"),
        )
        usage = (
            db.query(*stored_identity, func.count().label("request_count"))
            .select_from(receipts)
            .filter(window)
            .group_by(*stored_identity)
            .subquery()
        )
        direct = aliased(ManagedAgent)
        session_agent = aliased(ManagedAgent)
        canonical_principal = and_(
            usage.c.runtime_principal_type == "managed_agent",
            cast(ManagedAgent.id, String) == usage.c.runtime_principal_id,
        )
        canonical_agent_id = (
            select(ManagedAgent.id)
            .where(ManagedAgent.account_id == usage.c.account_id, canonical_principal)
            .correlate(usage)
            .scalar_subquery()
        )
        source_agent_id = (
            select(ManagedAgent.id)
            .where(
                ManagedAgent.account_id == usage.c.account_id,
                ManagedAgent.session_source_type == usage.c.runtime_principal_type,
                ManagedAgent.session_source_id == usage.c.runtime_principal_id,
            )
            .correlate(usage)
            .scalar_subquery()
        )
        direct_agent_id = func.coalesce(canonical_agent_id, source_agent_id)
        session_agent_id = (
            select(ManagedAgent.id)
            .where(
                ManagedAgent.account_id == account_id,
                ManagedAgent.runtime_session_id == RuntimeSession.id,
            )
            .order_by(ManagedAgent.id)
            .limit(1)
            .correlate(RuntimeSession)
            .scalar_subquery()
        )
        managed_id = case(
            (usage.c.identifiable, func.coalesce(direct.id, session_agent.id))
        )
        usage_named = and_(
            func.nullif(func.trim(usage.c.runtime_principal_type), "").isnot(None),
            func.nullif(func.trim(usage.c.runtime_principal_id), "").isnot(None),
            func.nullif(func.trim(usage.c.runtime_principal_name), "").isnot(None),
        )
        session_named = and_(
            func.nullif(func.trim(RuntimeSession.runtime_principal_type), "").isnot(
                None
            ),
            func.nullif(func.trim(RuntimeSession.runtime_principal_id), "").isnot(None),
            func.nullif(func.trim(RuntimeSession.runtime_principal_name), "").isnot(
                None
            ),
        )
        principal_type = case(
            (usage_named, usage.c.runtime_principal_type),
            else_=RuntimeSession.runtime_principal_type,
        )
        principal_id = case(
            (usage_named, usage.c.runtime_principal_id),
            else_=RuntimeSession.runtime_principal_id,
        )
        principal_name = case(
            (usage_named, usage.c.runtime_principal_name),
            else_=RuntimeSession.runtime_principal_name,
        )
        named = and_(usage.c.identifiable, or_(usage_named, session_named))
        identity = case(
            (managed_id.isnot(None), func.concat("managed:", cast(managed_id, String))),
            (
                named,
                func.concat(
                    "principal:",
                    cast(func.json_build_array(principal_type, principal_id), String),
                ),
            ),
            else_="",
        )
        name = case(
            (
                managed_id.isnot(None),
                func.coalesce(
                    case(
                        (
                            direct.id.isnot(None),
                            func.nullif(func.trim(direct.display_name), ""),
                        ),
                        else_=func.nullif(func.trim(session_agent.display_name), ""),
                    ),
                    func.nullif(func.trim(usage.c.runtime_principal_name), ""),
                    func.nullif(func.trim(RuntimeSession.runtime_principal_name), ""),
                    "Managed agent",
                ),
            ),
            (named, principal_name),
            else_=None,
        )
        grouped = (
            db.query(
                identity.label("identity"),
                func.max(name).label("name"),
                cast(managed_id, String).label("agent_id"),
                func.sum(usage.c.request_count).label("request_count"),
            )
            .select_from(usage)
            .outerjoin(direct, direct.id == direct_agent_id)
            .outerjoin(
                RuntimeSession,
                and_(
                    RuntimeSession.id == usage.c.runtime_session_id,
                    RuntimeSession.account_id == usage.c.account_id,
                ),
            )
            .outerjoin(session_agent, session_agent.id == session_agent_id)
            .group_by(identity, managed_id)
            .subquery()
        )
        return self._gateway_ranking(db, grouped, limit=limit)

    @staticmethod
    def _cost_filters(
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        runtime_principal_id: Optional[str],
        exclude_retries: bool,
    ) -> list[Any]:
        """Match gateway totals, including null retry markers."""
        filters = [
            gateway_action_condition(),
            ApiUsage.account_id == account_id,
            exclude_customer_overhead_condition(),
            ApiUsage.timestamp >= start_date,
            ApiUsage.timestamp < end_date,
        ]
        if runtime_principal_id:
            filters.append(ApiUsage.runtime_principal_id == runtime_principal_id)
        if exclude_retries:
            filters.append(ApiUsage.is_retry.isnot(True))
        return filters

    def get_cost_comparison(self, db: Session, **filters: Any) -> float:
        """Only spend is needed for the previous range delta."""
        return float(
            db.query(func.sum(ApiUsage.estimated_cost))
            .filter(*self._cost_filters(**filters))
            .scalar()
            or 0
        )

    def get_cost_attribution(
        self,
        db: Session,
        *,
        account_id: str,
        session_scope: ModelSessionScope | None = None,
        **filters: Any,
    ) -> list[dict[str, Any]]:
        """Group the full window once, giving flows precedence over agents.

        Aggregate before joining sessions. Resolve agent identities in memory
        from a single narrow account lookup so duplicate bindings cannot
        multiply spend and run suffixes need no per-session prefix query.
        """
        # Group hidden links separately, even when they share a flow or
        # principal with visible work. Their charges still belong in Other.
        window = self._cost_filters(account_id=account_id, **filters)
        # Read the amounts and the names from the two indexes that cover them
        # (ix_api_usage_customer_flow_totals, ix_api_usage_spend_groups) and
        # join on the receipt id. One scan of the table reads a heap page per
        # receipt, and a large account has hundreds of thousands of them.
        # Neither index holds the retry flag, so that filter needs the heap:
        # read each page once then, not once for either half.
        one_scan = bool(filters.get("exclude_retries"))
        label = (ApiUsage.api_key_id, ApiUsage.runtime_principal_name)
        amounts = (
            select(
                ApiUsage.id,
                ApiUsage.flow_id,
                ApiUsage.flow_execution_id,
                ApiUsage.runtime_session_id,
                ApiUsage.runtime_principal_type,
                ApiUsage.runtime_principal_id,
                ApiUsage.prompt_tokens,
                ApiUsage.completion_tokens,
                ApiUsage.total_tokens,
                ApiUsage.estimated_cost,
                ApiUsage.cache_read_tokens,
                ApiUsage.cache_creation_tokens,
                *(label if one_scan else ()),
            )
            .where(*window)
            .subquery()
        )
        names = amounts
        source: FromClause = amounts
        if not one_scan:
            names = select(ApiUsage.id, *label).where(*window).subquery()
            source = amounts.join(names, names.c.id == amounts.c.id)
        sums = ("prompt_tokens", "completion_tokens", "total_tokens", "estimated_cost")
        # Every input of the visibility check is a slice key, so each receipt
        # of a slice has its verdict and the check runs once per slice.
        links = (
            amounts.c.flow_id,
            amounts.c.flow_execution_id,
            amounts.c.runtime_session_id,
            amounts.c.runtime_principal_type,
            amounts.c.runtime_principal_id,
            names.c.api_key_id,
        )
        slices = (
            select(
                *links,
                func.max(names.c.runtime_principal_name).label("principal_name"),
                func.count().label("request_count"),
                *(func.sum(amounts.c[key]).label(key) for key in sums),
                *cache_split_columns(amounts.c),
            )
            .select_from(source)
            .group_by(*links)
            .subquery()
        )
        identifiable = spend_visibility.slice_visibility(
            account_id, and_(*window), slices
        )
        if session_scope is not None:
            identifiable = and_(
                identifiable,
                session_scope.condition(
                    account_id,
                    session_ids=_usage_session_ids(*window),
                    usage=slices.c,
                ),
            )
        checked = select(slices, identifiable.label("identifiable")).subquery()
        identity = [
            checked.c.flow_id,
            checked.c.identifiable,
            *[
                case((checked.c.flow_id.is_(None), col)).label(col.key)
                for col in (
                    checked.c.runtime_session_id,
                    checked.c.runtime_principal_type,
                    checked.c.runtime_principal_id,
                )
            ],
        ]
        usage = (
            select(
                *identity,
                func.max(checked.c.principal_name).label("principal_name"),
                func.sum(checked.c.estimated_cost).label("estimated_cost"),
                # A sum of bigints is numeric; the counts stay integers.
                *(
                    cast(func.sum(checked.c[key]), BigInteger).label(key)
                    for key in (
                        "request_count",
                        "prompt_tokens",
                        "completion_tokens",
                        "total_tokens",
                        "cache_read_tokens",
                        "cache_write_tokens",
                        "covered_prompt_tokens",
                    )
                ),
            )
            .group_by(*identity)
            .subquery()
        )
        rows = (
            db.query(
                usage,
                Flow.name.label("flow_name"),
                RuntimeSession.session_source_id,
                RuntimeSession.runtime_principal_type.label("session_type"),
                RuntimeSession.runtime_principal_id.label("session_principal"),
                RuntimeSession.runtime_principal_name.label("session_name"),
            )
            .outerjoin(
                Flow, and_(Flow.id == usage.c.flow_id, Flow.account_id == account_id)
            )
            .outerjoin(
                RuntimeSession,
                and_(
                    RuntimeSession.id == usage.c.runtime_session_id,
                    RuntimeSession.account_id == account_id,
                ),
            )
        )
        agents = (
            db.query(
                ManagedAgent.id,
                ManagedAgent.display_name,
                ManagedAgent.runtime_session_id,
                ManagedAgent.session_source_type,
                ManagedAgent.session_source_id,
            )
            .filter(ManagedAgent.account_id == account_id)
            .order_by(ManagedAgent.id)
        )
        bound: dict[Any, Any] = {}
        bases: dict[str, Any] = {}
        principals: dict[tuple[str, str], Any] = {}
        for agent in agents:
            if agent.runtime_session_id:
                bound.setdefault(agent.runtime_session_id, agent)
            if agent.session_source_id:
                bases.setdefault(agent.session_source_id, agent)
                principals[agent.session_source_type, agent.session_source_id] = agent
            principals["managed_agent", str(agent.id)] = agent
        groups: dict[str, dict[str, Any]] = {}
        for row in rows:
            agent_id = None
            flow_id = str(row.flow_id) if row.flow_id else None
            if not row.identifiable:
                # The account still paid for these requests. Fold only their
                # attribution into the existing group without a resource link.
                flow_id = None
                key, name = "other", "Other"
            elif flow_id:
                key, name = f"flow:{flow_id}", row.flow_name or flow_id
            else:
                agent = bound.get(row.runtime_session_id)
                source = row.session_source_id or ""
                if not agent and source:
                    agent = bases.get(source)
                    for i in range(len(source) - 1, 0, -1):
                        if agent:
                            break
                        if source[i] in ":-":
                            agent = bases.get(source[:i])
                kind = row.session_type or row.runtime_principal_type
                pid = row.session_principal or row.runtime_principal_id
                label = row.session_name or row.principal_name
                agent = agent or principals.get((kind, pid))
                if agent:
                    agent_id = str(agent.id)
                    key, name = f"agent:{agent_id}", agent.display_name or agent_id
                elif kind and pid and label:
                    key, name = f"principal:{json.dumps([kind, pid])}", label
                else:
                    key, name = "other", "Other"
            group = groups.setdefault(
                key, dict(key=key, name=name, agent_id=agent_id, flow_id=flow_id)
            )
            for field in (
                *sums,
                "request_count",
                "cache_read_tokens",
                "cache_write_tokens",
                "covered_prompt_tokens",
            ):
                group[field] = group.get(field, 0) + (getattr(row, field) or 0)
        for group in groups.values():
            group.update(cache_split_from_row(SimpleNamespace(**group)))
        return list(groups.values())

    def get_gateway_usage_by_flow(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        runtime_principal_id: Optional[str] = None,
        limit: Optional[int] = 20,
        attributed_flows_only: bool = False,
    ) -> List[Dict[str, Any]]:
        """Group gateway usage by flow.

        Pass ``limit=None`` for complete account totals; the default only
        returns the busiest flows and is appropriate for top-flow lists.
        With attributed_flows_only, omit the unassigned group.
        """

        from .spend_visibility import ordinary_usage as identifiable_usage

        # Restrict candidate sessions to the same customer window. Their
        # ancestors and conflicting evidence still use unrestricted history.
        window = [
            gateway_action_condition(),
            ApiUsage.account_id == account_id,
            exclude_customer_overhead_condition(),
        ]
        if attributed_flows_only:
            # Inventory has no unassigned row. Narrow only the candidates,
            # never the all-age evidence used to authorize their sessions.
            window.append(ApiUsage.flow_id.is_not(None))
        if start_date:
            window.append(ApiUsage.timestamp >= start_date)
        if end_date:
            window.append(ApiUsage.timestamp < end_date)
        if runtime_principal_id:
            window.append(ApiUsage.runtime_principal_id == runtime_principal_id)

        base_query = db.query(
            ApiUsage.flow_id,
            Flow.name.label("flow_name"),
            func.count(ApiUsage.id).label("request_count"),
            func.coalesce(func.sum(ApiUsage.prompt_tokens), 0).label("prompt_tokens"),
            func.coalesce(func.sum(ApiUsage.completion_tokens), 0).label(
                "completion_tokens"
            ),
            func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("total_tokens"),
            func.coalesce(func.sum(ApiUsage.estimated_cost), 0.0).label(
                "estimated_cost"
            ),
            *cache_split_columns(),
        )
        visible: ColumnElement[bool]
        if limit is None and attributed_flows_only:
            # Named flows touch a subset of the account's sessions. Probe
            # each distinct ancestor by id, using its full receipt history.
            # That check includes the linked receipt itself. Only a receipt
            # with no session needs its own key lookup and direct checks.
            approved = spend_visibility.ordinary_sessions(
                account_id, _usage_session_ids(*window), scope_history=True
            )
            visible = case(
                (
                    ApiUsage.runtime_session_id.is_(None),
                    spend_visibility._direct(account_id, ApiUsage, lookup_key=True),
                ),
                else_=ApiUsage.runtime_session_id.in_(approved),
            )
        elif limit is None:
            receipts, visible = spend_visibility.report_usage(account_id, and_(*window))
            base_query = base_query.select_from(receipts)
        else:
            visible = identifiable_usage(account_id, and_(*window), lookup_key=True)
        rows = (
            base_query.outerjoin(Flow, ApiUsage.flow_id == Flow.id)
            .filter(*window, visible)
            .group_by(ApiUsage.flow_id, Flow.name)
            .order_by(func.count(ApiUsage.id).desc())
            .limit(limit)
            .all()
        )
        return [
            {
                "flow_id": str(row.flow_id) if row.flow_id else None,
                "flow_name": row.flow_name,
                "request_count": int(row.request_count or 0),
                "prompt_tokens": int(row.prompt_tokens or 0),
                "completion_tokens": int(row.completion_tokens or 0),
                "total_tokens": int(row.total_tokens or 0),
                "estimated_cost": float(row.estimated_cost or 0.0),
                **cache_split_from_row(row),
            }
            for row in rows
        ]

    def model_review_cost(
        self,
        db: Session,
        *,
        account_id: str,
        model_id: str,
        start: datetime,
        end: datetime,
        visible_flow_ids: Sequence[uuid.UUID] | None = None,
    ) -> tuple[int, float | None]:
        """Average this model's recorded cost per bound review run in the window.

        Count distinct runs, not requests. A missing rate makes the estimate
        unknown even if other requests in the same review were priced.
        """
        row = (
            db.query(
                func.count(func.distinct(ApiUsage.flow_execution_id)),
                func.sum(ApiUsage.estimated_cost),
                func.count(ApiUsage.id).filter(
                    ApiUsage.estimated_cost.is_(None), ApiUsage.total_tokens > 0
                ),
            )
            .join(FlowExecution, FlowExecution.id == ApiUsage.flow_execution_id)
            .join(Flow, Flow.id == FlowExecution.flow_id)
            .filter(
                ApiUsage.account_id == account_id,
                Flow.account_id == account_id,
                ApiUsage.ai_model_id == model_id,
                ApiUsage.action_type == "model_gateway",
                ApiUsage.timestamp >= start,
                ApiUsage.timestamp < end,
                func.jsonb_typeof(FlowExecution.ci_review_binding) == "object",
                ordinary_usage(account_id),
                Flow.id.in_(visible_flow_ids)
                if visible_flow_ids is not None
                else true(),
                exclude_customer_overhead_condition(),
            )
            .one()
        )
        count = int(row[0])
        return count, float(row[1]) / count if count and row[1] is not None and not row[
            2
        ] else None

    def get_gateway_usage_by_execution(
        self,
        db: Session,
        *,
        account_id: str,
        flow_id: str,
        start_date: datetime,
        end_date: datetime,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        """Group gateway usage by flow execution."""
        rows = (
            db.query(
                ApiUsage.flow_execution_id,
                func.count(ApiUsage.id).label("request_count"),
                func.coalesce(func.sum(ApiUsage.prompt_tokens), 0).label(
                    "prompt_tokens"
                ),
                func.coalesce(func.sum(ApiUsage.completion_tokens), 0).label(
                    "completion_tokens"
                ),
                func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("total_tokens"),
                func.coalesce(func.sum(ApiUsage.estimated_cost), 0.0).label(
                    "estimated_cost"
                ),
                func.max(ApiUsage.timestamp).label("last_request_at"),
                *cache_split_columns(),
            )
            .filter(
                ApiUsage.action_type == "model_gateway",
                ApiUsage.account_id == account_id,
                exclude_customer_overhead_condition(),
                ordinary_usage(account_id),
                ApiUsage.flow_id == flow_id,
                ApiUsage.timestamp >= start_date,
                ApiUsage.timestamp < end_date,
            )
            .group_by(ApiUsage.flow_execution_id)
            .order_by(func.max(ApiUsage.timestamp).desc())
            .limit(limit)
            .all()
        )
        return [
            {
                "flow_execution_id": (
                    str(row.flow_execution_id) if row.flow_execution_id else None
                ),
                "request_count": int(row.request_count or 0),
                "prompt_tokens": int(row.prompt_tokens or 0),
                "completion_tokens": int(row.completion_tokens or 0),
                "total_tokens": int(row.total_tokens or 0),
                "estimated_cost": float(row.estimated_cost or 0.0),
                "last_request_at": row.last_request_at,
                **cache_split_from_row(row),
            }
            for row in rows
        ]

    @staticmethod
    def _session_usage_conditions(
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        ai_model_id: Optional[str] = None,
        api_key_id: Optional[str] = None,
        runtime_principal_id: Optional[str] = None,
        session_scope: ModelSessionScope | None = None,
        session_ids: set[uuid.UUID] | None = None,
    ) -> list[Any]:
        """Row filter shared by the session aggregate and its key scan."""
        conditions = [
            gateway_action_condition(),
            ApiUsage.account_id == account_id,
            exclude_customer_overhead_condition(),
            or_(
                ApiUsage.runtime_session_id.isnot(None),
                ApiUsage.flow_execution_id.isnot(None),
            ),
            ApiUsage.timestamp >= start_date,
            ApiUsage.timestamp < end_date,
        ]
        if ai_model_id:
            conditions.append(ApiUsage.ai_model_id == ai_model_id)
        if api_key_id:
            conditions.append(ApiUsage.api_key_id == api_key_id)
        if runtime_principal_id:
            conditions.append(ApiUsage.runtime_principal_id == runtime_principal_id)
        conditions.append(
            _cost_visibility(
                account_id, conditions, session_scope, session_ids=session_ids
            )
        )
        return conditions

    #: Rows fetched per round trip while walking usage newest first.
    _SESSION_KEY_SCAN_BATCH = 2000

    #: Bound Python work when a few busy sessions fill the whole window.
    _SESSION_KEY_SCAN_MAX_ROWS = 20000

    def _recent_session_keys(
        self,
        db: Session,
        *,
        limit: int,
        **filters: Any,
    ) -> list[tuple[Any, Any]]:
        """Return the ``limit`` most recently active session/execution pairs.

        Walks matching rows newest first (``ix_api_usage_customer_session_keys``
        serves the order) and stops once ``limit`` distinct
        ``(runtime_session_id, flow_execution_id)`` pairs are seen, plus any
        pair tied with the last one on timestamp. Both pair columns are keys
        of the session breakdown, so a breakdown group whose newest request
        ranks in the top ``limit`` always belongs to one of these pairs.
        If the bounded walk cannot finish, group in SQL instead of streaming
        an entire busy account's history into Python.

        Args:
            db: Database session.
            limit: Number of distinct pairs wanted.
            **filters: Arguments for :meth:`_session_usage_conditions`.

        Returns:
            Pairs in recency order.
        """
        keys: dict[tuple[Any, Any], None] = {}
        cutoff: Optional[datetime] = None
        rows = (
            db.query(
                ApiUsage.runtime_session_id,
                ApiUsage.flow_execution_id,
                ApiUsage.timestamp,
            )
            .filter(*self._session_usage_conditions(**filters))
            .order_by(ApiUsage.timestamp.desc())
            .limit(self._SESSION_KEY_SCAN_MAX_ROWS)
            .yield_per(self._SESSION_KEY_SCAN_BATCH)
        )
        scanned = 0
        for session_id, execution_id, timestamp in rows:
            scanned += 1
            if cutoff is not None and timestamp < cutoff:
                return list(keys)
            keys.setdefault((session_id, execution_id), None)
            if cutoff is None and len(keys) >= limit:
                cutoff = timestamp
        if scanned < self._SESSION_KEY_SCAN_MAX_ROWS:
            return list(keys)
        # With fewer than `limit` active sessions, the recency walk otherwise
        # transfers every request in the window to Python. Aggregate in SQL
        # once the bounded walk cannot finish. WITH TIES preserves every pair
        # at the cutoff so the final model slices still compete on count.
        latest = func.max(ApiUsage.timestamp)
        grouped = (
            select(ApiUsage.runtime_session_id, ApiUsage.flow_execution_id)
            .where(*self._session_usage_conditions(**filters))
            .group_by(ApiUsage.runtime_session_id, ApiUsage.flow_execution_id)
            .order_by(latest.desc())
            .fetch(limit, with_ties=True)
        )
        return [(row[0], row[1]) for row in db.execute(grouped).all()]

    #: Deepest session rank served by walking rows newest first; past it one
    #: grouped query is cheaper than streaming that many rows into Python.
    _SESSION_PAGE_WALK_MAX = 2000

    def _session_keys_page(
        self,
        db: Session,
        *,
        offset: int,
        limit: int,
        **filters: Any,
    ) -> list[tuple[Any, Any]]:
        """Session/execution pairs ranked ``offset`` to ``offset + limit``.

        Ranked by each pair's latest request, newest first. Early pages walk
        rows newest first and stop as soon as the page is complete; deep
        pages group the window once in SQL.

        Args:
            db: Database session.
            offset: Pairs to skip.
            limit: Pairs wanted.
            **filters: Arguments for :meth:`_session_usage_conditions`.

        Returns:
            Pairs in recency order.
        """
        if offset + limit <= self._SESSION_PAGE_WALK_MAX:
            keys = self._recent_session_keys(db, limit=offset + limit, **filters)
            return keys[offset : offset + limit]
        latest = func.max(ApiUsage.timestamp)
        rows = (
            db.query(ApiUsage.runtime_session_id, ApiUsage.flow_execution_id)
            .filter(*self._session_usage_conditions(**filters))
            .group_by(ApiUsage.runtime_session_id, ApiUsage.flow_execution_id)
            .order_by(
                latest.desc(),
                ApiUsage.runtime_session_id,
                ApiUsage.flow_execution_id,
            )
            .offset(offset)
            .limit(limit)
            .all()
        )
        return [(row[0], row[1]) for row in rows]

    def count_gateway_sessions(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        ai_model_id: Optional[str] = None,
        api_key_id: Optional[str] = None,
        runtime_principal_id: Optional[str] = None,
        session_scope: ModelSessionScope | None = None,
    ) -> int:
        """Distinct session/execution pairs the session breakdown pages over."""
        pairs = (
            db.query(ApiUsage.runtime_session_id, ApiUsage.flow_execution_id)
            .filter(
                *self._session_usage_conditions(
                    account_id=account_id,
                    start_date=start_date,
                    end_date=end_date,
                    ai_model_id=ai_model_id,
                    api_key_id=api_key_id,
                    runtime_principal_id=runtime_principal_id,
                    session_scope=session_scope,
                )
            )
            .distinct()
            .subquery("gateway_session_pairs")
        )
        return int(db.query(func.count()).select_from(pairs).scalar() or 0)

    def _session_usage_aggregate(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        ai_model_id: Optional[str] = None,
        api_key_id: Optional[str] = None,
        runtime_principal_id: Optional[str] = None,
        session_keys: Optional[Sequence[tuple[Any, Any]]] = None,
        require_complete_cost: bool = False,
        session_scope: ModelSessionScope | None = None,
    ) -> Any:
        """Aggregate gateway rows by session and model, before descriptive joins.

        The group key is the identity stored on ``api_usage``: runtime session,
        model, flow, flow execution, and the usage-row principal. Session
        names and agent labels are not part of this pass. Replay-validation
        rows are excluded. Rows with neither a runtime session nor a flow
        execution are excluded, matching the session breakdown.

        Args:
            db: Database session.
            account_id: Account whose gateway usage is aggregated.
            start_date: Inclusive lower bound on usage timestamp.
            end_date: Exclusive upper bound on usage timestamp.
            ai_model_id: Restrict to one durable model.
            api_key_id: Restrict to one API key.
            runtime_principal_id: Restrict to one runtime principal on the
                usage row (the same filter the breakdown applied before).
            session_scope: Reader's access to linked work.
            session_keys: When given, only rows whose
                ``(runtime_session_id, flow_execution_id)`` pair is listed
                are aggregated. Every row of a listed pair is included, so
                the sums stay exact.

        Returns:
            A subquery of one row per identity group with summed tokens, cost,
            request count, and the latest timestamp.
        """
        session_ids = (
            {key[0] for key in session_keys if key[0] is not None}
            if session_keys is not None
            else None
        )
        alias = usage_alias(db, account_id)
        aggregated = db.query(
            ApiUsage.runtime_session_id.label("runtime_session_id"),
            ApiUsage.ai_model_id.label("ai_model_id"),
            alias.label("model_alias"),
            ApiUsage.provider_name.label("provider_name"),
            ApiUsage.flow_execution_id.label("flow_execution_id"),
            ApiUsage.flow_id.label("flow_id"),
            ApiUsage.runtime_principal_type.label("usage_principal_type"),
            ApiUsage.runtime_principal_id.label("usage_principal_id"),
            ApiUsage.runtime_principal_name.label("usage_principal_name"),
            func.count(ApiUsage.id).label("request_count"),
            func.coalesce(func.sum(ApiUsage.prompt_tokens), 0).label("prompt_tokens"),
            func.coalesce(func.sum(ApiUsage.completion_tokens), 0).label(
                "completion_tokens"
            ),
            func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("total_tokens"),
            _gateway_cost(complete=require_complete_cost),
            func.max(ApiUsage.timestamp).label("last_request_at"),
            *cache_split_columns(),
        ).filter(
            *self._session_usage_conditions(
                account_id=account_id,
                start_date=start_date,
                end_date=end_date,
                ai_model_id=ai_model_id,
                api_key_id=api_key_id,
                runtime_principal_id=runtime_principal_id,
                session_scope=session_scope,
                session_ids=session_ids,
            )
        )
        if session_keys is not None and session_ids is not None:
            execution_ids = {key[1] for key in session_keys if key[1] is not None}
            # The two IN lists let the planner use the per-column indexes;
            # the pair test then drops rows of a listed session that belong
            # to an execution pair which is not listed (and vice versa).
            aggregated = aggregated.filter(
                or_(
                    ApiUsage.runtime_session_id.in_(session_ids),
                    ApiUsage.flow_execution_id.in_(execution_ids),
                ),
                or_(
                    *(
                        and_(
                            (
                                ApiUsage.runtime_session_id == session_id
                                if session_id is not None
                                else ApiUsage.runtime_session_id.is_(None)
                            ),
                            (
                                ApiUsage.flow_execution_id == execution_id
                                if execution_id is not None
                                else ApiUsage.flow_execution_id.is_(None)
                            ),
                        )
                        for session_id, execution_id in session_keys
                    ),
                    false(),
                ),
            )
        return aggregated.group_by(
            ApiUsage.runtime_session_id,
            ApiUsage.ai_model_id,
            alias,
            ApiUsage.provider_name,
            ApiUsage.flow_execution_id,
            ApiUsage.flow_id,
            ApiUsage.runtime_principal_type,
            ApiUsage.runtime_principal_id,
            ApiUsage.runtime_principal_name,
        ).subquery("gateway_usage_by_session_agg")

    def get_gateway_usage_by_session(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        ai_model_id: Optional[str] = None,
        api_key_id: Optional[str] = None,
        runtime_principal_id: Optional[str] = None,
        limit: int = 20,
        session_offset: Optional[int] = None,
        require_complete_cost: bool = False,
        session_scope: ModelSessionScope | None = None,
    ) -> List[Dict[str, Any]]:
        """Group recent execution-backed gateway usage into session slices.

        Raw usage is aggregated by session and model first. Session name,
        agent, flow, and principal labels are joined onto that aggregate.
        ``limit`` applies only after the full aggregation.

        With ``session_offset`` set, the call pages by session instead: it
        returns every model slice of the ``limit`` sessions (runtime session
        and flow execution pairs) that rank ``session_offset`` onward by
        their latest request, so a page never cuts a session in half and
        :meth:`count_gateway_sessions` is the exact total to page against.
        """
        filters: dict[str, Any] = {
            "account_id": account_id,
            "start_date": start_date,
            "end_date": end_date,
            "ai_model_id": ai_model_id,
            "api_key_id": api_key_id,
            "runtime_principal_id": runtime_principal_id,
            "session_scope": session_scope,
        }
        # Aggregate only the sessions that can make the cut. Ranking every
        # session in the window first cost seconds on busy accounts (#1582).
        paged = session_offset is not None
        if paged:
            session_keys = self._session_keys_page(
                db, offset=session_offset or 0, limit=limit, **filters
            )
        else:
            session_keys = self._recent_session_keys(db, limit=limit, **filters)
        if not session_keys:
            return []
        aggregated = self._session_usage_aggregate(
            db,
            session_keys=session_keys,
            require_complete_cost=require_complete_cost,
            **filters,
        )
        legacy_session_source_type = case(
            (aggregated.c.flow_execution_id.isnot(None), "flow_execution"),
            else_=None,
        )
        legacy_session_source_id = cast(aggregated.c.flow_execution_id, String)
        session_source_type = func.coalesce(
            RuntimeSession.session_source_type, legacy_session_source_type
        )
        session_source_id = func.coalesce(
            RuntimeSession.session_source_id, legacy_session_source_id
        )
        resolved_runtime_principal_type = func.coalesce(
            RuntimeSession.runtime_principal_type, aggregated.c.usage_principal_type
        )
        resolved_runtime_principal_id = func.coalesce(
            RuntimeSession.runtime_principal_id, aggregated.c.usage_principal_id
        )
        resolved_runtime_principal_name = func.coalesce(
            RuntimeSession.runtime_principal_name, aggregated.c.usage_principal_name
        )
        # Rank on narrow identity keys first, then hydrate only the rows that
        # survive ``limit``. Titles, summaries and display names are
        # functionally dependent on the keys (runtime session, flow, flow
        # execution, managed agent), so leaving them out of the grouping
        # keeps the result identical while the sort that feeds the
        # aggregate no longer drags kilobyte-wide text through a spill to
        # disk for every session group in the window.
        request_count = func.coalesce(func.sum(aggregated.c.request_count), 0)
        last_request_at = func.max(aggregated.c.last_request_at)
        ranked = (
            db.query(
                aggregated.c.ai_model_id.label("ai_model_id"),
                RuntimeSession.id.label("runtime_session_id"),
                aggregated.c.flow_execution_id.label("flow_execution_id"),
                aggregated.c.flow_id.label("flow_id"),
                aggregated.c.model_alias.label("model_alias"),
                aggregated.c.provider_name.label("provider_name"),
                ManagedAgent.id.label("agent_id"),
                session_source_type.label("session_source_type"),
                session_source_id.label("session_source_id"),
                resolved_runtime_principal_type.label("runtime_principal_type"),
                resolved_runtime_principal_id.label("runtime_principal_id"),
                resolved_runtime_principal_name.label("runtime_principal_name"),
                request_count.label("request_count"),
                func.coalesce(func.sum(aggregated.c.prompt_tokens), 0).label(
                    "prompt_tokens"
                ),
                func.coalesce(func.sum(aggregated.c.completion_tokens), 0).label(
                    "completion_tokens"
                ),
                func.coalesce(func.sum(aggregated.c.total_tokens), 0).label(
                    "total_tokens"
                ),
                _gateway_cost(
                    complete=require_complete_cost, column=aggregated.c.estimated_cost
                ),
                last_request_at.label("last_request_at"),
                func.coalesce(func.sum(aggregated.c.cache_read_tokens), 0).label(
                    "cache_read_tokens"
                ),
                func.coalesce(func.sum(aggregated.c.cache_write_tokens), 0).label(
                    "cache_write_tokens"
                ),
                func.coalesce(func.sum(aggregated.c.covered_prompt_tokens), 0).label(
                    "covered_prompt_tokens"
                ),
            )
            .select_from(aggregated)
            .outerjoin(
                RuntimeSession, aggregated.c.runtime_session_id == RuntimeSession.id
            )
            .outerjoin(
                ManagedAgent,
                and_(
                    ManagedAgent.runtime_session_id == RuntimeSession.id,
                    ManagedAgent.account_id == account_id,
                ),
            )
            .group_by(
                aggregated.c.ai_model_id,
                RuntimeSession.id,
                aggregated.c.flow_execution_id,
                aggregated.c.flow_id,
                aggregated.c.model_alias,
                aggregated.c.provider_name,
                ManagedAgent.id,
                session_source_type,
                session_source_id,
                resolved_runtime_principal_type,
                resolved_runtime_principal_id,
                resolved_runtime_principal_name,
            )
            .order_by(last_request_at.desc(), request_count.desc())
            # A session page keeps every slice of its sessions.
            .limit(None if paged else limit)
            .subquery("gateway_usage_by_session_top")
        )
        ranked_session = aliased(RuntimeSession)
        ranked_execution = aliased(FlowExecution)
        ranked_agent = aliased(ManagedAgent)
        rows = (
            db.query(
                ranked,
                ranked_session.title.label("session_title"),
                ranked_session.summary.label("session_summary"),
                ranked_agent.display_name.label("agent_name"),
                Flow.name.label("flow_name"),
                func.coalesce(
                    ranked_session.session_reference,
                    ranked_execution.agent_session_reference,
                ).label("session_reference"),
            )
            .select_from(ranked)
            .outerjoin(ranked_session, ranked.c.runtime_session_id == ranked_session.id)
            .outerjoin(Flow, ranked.c.flow_id == Flow.id)
            .outerjoin(
                ranked_execution, ranked.c.flow_execution_id == ranked_execution.id
            )
            .outerjoin(ranked_agent, ranked.c.agent_id == ranked_agent.id)
            .order_by(ranked.c.last_request_at.desc(), ranked.c.request_count.desc())
            .all()
        )
        result: list[dict[str, Any]] = [
            {
                "ai_model_id": str(row.ai_model_id) if row.ai_model_id else None,
                "runtime_session_id": (
                    str(row.runtime_session_id) if row.runtime_session_id else None
                ),
                "session_source_type": row.session_source_type,
                "session_source_id": row.session_source_id,
                "title": row.session_title,
                "session_summary": row.session_summary,
                "runtime_principal_type": row.runtime_principal_type,
                "runtime_principal_id": row.runtime_principal_id,
                "runtime_principal_name": row.runtime_principal_name,
                "agent_id": str(row.agent_id) if row.agent_id else None,
                "agent_name": row.agent_name,
                "flow_execution_id": (
                    str(row.flow_execution_id) if row.flow_execution_id else None
                ),
                "flow_id": str(row.flow_id) if row.flow_id else None,
                "flow_name": row.flow_name,
                "session_reference": row.session_reference,
                "model_alias": row.model_alias,
                "provider_name": row.provider_name,
                "request_count": int(row.request_count or 0),
                "prompt_tokens": int(row.prompt_tokens or 0),
                "completion_tokens": int(row.completion_tokens or 0),
                "total_tokens": int(row.total_tokens or 0),
                "estimated_cost": float(row.estimated_cost)
                if row.estimated_cost is not None
                else None,
                "last_request_at": row.last_request_at,
                **cache_split_from_row(row),
            }
            for row in rows
        ]
        self._resolve_missing_session_agents(db, account_id=account_id, rows=result)
        self._attach_claude_seats(
            db,
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            rows=result,
        )
        return result

    @staticmethod
    def _attach_claude_seats(
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        rows: list[dict[str, Any]],
    ) -> None:
        """Name the Claude seat whose own subscription funded each session.

        A seat routed through a connected Claude organization authenticates
        with the connection's binding key, so its session otherwise reads as
        API key traffic. The seat's email is on each usage row it made.
        ``claude_seat_email`` is set on every row, None for other sessions.

        Args:
            db: Database session.
            account_id: Account the rows belong to.
            start_date: Inclusive lower bound of the window.
            end_date: Exclusive upper bound of the window.
            rows: Session rows from :meth:`get_gateway_usage_by_session`.
        """
        session_ids = {
            row["runtime_session_id"] for row in rows if row["runtime_session_id"]
        }
        seats: dict[str, Optional[str]] = {}
        if session_ids:
            seat_rows = (
                db.query(
                    ApiUsage.runtime_session_id,
                    func.max(
                        ApiUsage.meta_data["gateway_subject_email"].as_string()
                    ).label("email"),
                )
                .filter(
                    ApiUsage.account_id == account_id,
                    ApiUsage.action_type == literal_column("'model_gateway'"),
                    ApiUsage.runtime_session_id.in_(session_ids),
                    ApiUsage.timestamp >= start_date,
                    ApiUsage.timestamp < end_date,
                    ApiUsage.meta_data["auth_method"].as_string() == "claude_seat",
                )
                .group_by(ApiUsage.runtime_session_id)
                .all()
            )
            seats = {str(r.runtime_session_id): r.email for r in seat_rows}
        for row in rows:
            row["claude_seat_email"] = seats.get(row["runtime_session_id"] or "")

    @staticmethod
    def _resolve_missing_session_agents(
        db: Session,
        *,
        account_id: str,
        rows: list[dict[str, Any]],
    ) -> None:
        """Backfill agent_id/agent_name for per-run sessions in place.

        The SQL join links a managed agent by its single bound
        ``runtime_session_id``, but an agent has many per-run sessions whose
        ``session_source_id`` is the agent's base source id plus a run suffix
        (``<base>:<id>`` or ``<base>-<timestamp|uuid>``). This matches each
        still-unresolved row to the managed agent whose base source id the
        session's source id starts with (longest match wins), so grouping-by-
        agent surfaces every session under its agent rather than under "Other".

        Args:
            db: Database session.
            account_id: Owning account id.
            rows: Session usage rows to enrich in place.
        """
        pending = [
            row
            for row in rows
            if not row.get("agent_id") and row.get("session_source_id")
        ]
        if not pending:
            return
        agents = (
            db.query(
                ManagedAgent.id,
                ManagedAgent.display_name,
                ManagedAgent.session_source_id,
            )
            .filter(
                ManagedAgent.account_id == account_id,
                ManagedAgent.session_source_id.isnot(None),
            )
            .all()
        )
        # Longest base source id first so a more specific agent wins.
        agents = sorted(
            agents, key=lambda a: len(a.session_source_id or ""), reverse=True
        )
        for row in pending:
            source_id = row["session_source_id"]
            for agent in agents:
                base = agent.session_source_id
                if (
                    source_id == base
                    or source_id.startswith(f"{base}:")
                    or source_id.startswith(f"{base}-")
                ):
                    row["agent_id"] = str(agent.id)
                    row["agent_name"] = agent.display_name
                    break

    def get_gateway_usage_timeseries(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        flow_id: Optional[str] = None,
        ai_model_id: Optional[str] = None,
        api_key_id: Optional[str] = None,
        runtime_principal_id: Optional[str] = None,
        account_ids: Optional[Sequence[str]] = None,
        granularity: str = "day",
        require_complete_cost: bool = False,
    ) -> List[Dict[str, Any]]:
        """Group gateway usage by UTC day (or hour / ISO week / month).

        ``granularity`` is ``hour``, ``day``, ``week`` (Monday start) or
        ``month``; each bucket's ``date`` is the bucket start (a full ISO
        timestamp for ``hour``, ``YYYY-MM-DD`` otherwise).

        ``account_ids``, when given, aggregates over those accounts instead of
        ``account_id`` alone (account hook H8).

        The day bucket is aggregated in a materialized CTE with no
        ``ORDER BY``. Materializing stops the planner from pulling the
        aggregate up under the outer sort, which otherwise sorts every usage
        row. The outer query sorts only the day buckets.
        """
        if granularity not in ("hour", "day", "week", "month"):
            raise ValueError(f"Unsupported granularity: {granularity}")
        bucket = func.date_trunc(granularity, ApiUsage.timestamp)
        grouped = db.query(
            bucket.label("bucket"),
            func.count(ApiUsage.id).label("request_count"),
            func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("total_tokens"),
            func.coalesce(func.sum(ApiUsage.prompt_tokens), 0).label("input_tokens"),
            func.coalesce(func.sum(ApiUsage.completion_tokens), 0).label(
                "output_tokens"
            ),
            _gateway_cost(complete=require_complete_cost),
            *cache_split_columns(),
        ).filter(
            gateway_action_condition(),
            _usage_account_clause(ApiUsage.account_id, account_id, account_ids),
            exclude_customer_overhead_condition(),
            ApiUsage.timestamp >= start_date,
            ApiUsage.timestamp < end_date,
        )
        if flow_id:
            grouped = grouped.filter(ApiUsage.flow_id == flow_id)
        if ai_model_id:
            grouped = grouped.filter(ApiUsage.ai_model_id == ai_model_id)
        if api_key_id:
            grouped = grouped.filter(ApiUsage.api_key_id == api_key_id)
        if runtime_principal_id:
            grouped = grouped.filter(
                ApiUsage.runtime_principal_id == runtime_principal_id
            )
        aggregated = (
            grouped.group_by(bucket)
            .cte(f"gateway_usage_by_{granularity}")
            .prefix_with("MATERIALIZED")
        )
        rows = db.query(aggregated).order_by(aggregated.c.bucket.asc()).all()
        return [
            {
                "date": (
                    row.bucket.strftime("%Y-%m-%dT%H:00:00Z")
                    if granularity == "hour"
                    else row.bucket.date().isoformat()
                ),
                "request_count": int(row.request_count or 0),
                "total_tokens": int(row.total_tokens or 0),
                "input_tokens": int(row.input_tokens or 0),
                "output_tokens": int(row.output_tokens or 0),
                "cache_read_tokens": int(row.cache_read_tokens or 0),
                "cache_write_tokens": int(row.cache_write_tokens or 0),
                "estimated_cost": float(row.estimated_cost)
                if row.estimated_cost is not None
                else None,
            }
            for row in rows
        ]

    def get_models_used_for_executions(
        self,
        db: Session,
        execution_ids: Sequence[Any],
        *,
        account_id: Optional[Any] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        """Return the model aliases that served each execution, most used first.

        The console shows "which model ran this" on the executions list and on
        the execution page. The answer lives in the gateway usage rows, which
        attach to an execution two ways, both of which must be counted:

        * ``api_usage.flow_execution_id`` — the direct attribution the metrics
          endpoint and the cost rollup already use.
        * ``api_usage.runtime_session_id`` pointing at the runtime session the
          execution owns (``session_source_type='flow_execution'`` and
          ``session_source_id`` = the execution id). Agents that call the
          gateway through a session reference that way, and those rows carry
          no ``flow_execution_id``.

        One query for the whole page (never one per row): callers pass every
        execution id they are about to render and index the result by id.
        Replay-validation traffic is excluded exactly as everywhere else, and
        rows with no ``model_alias`` are skipped rather than reported as an
        unnamed model.

        Args:
            db: Database session.
            execution_ids: Execution ids to aggregate (str or UUID).
            account_id: The account that owns the executions. Optional, but
                callers that know it should pass it: it bounds the runtime
                session lookup to that account's sessions and lets it use
                the account/source unique index.

        Returns:
            ``{execution_id: [{"model_alias", "provider_name",
            "request_count"}, ...]}`` ordered by request count descending then
            alias, for the executions that have any named gateway usage.
            Executions with none are absent from the mapping.
        """
        ids = [str(execution_id) for execution_id in execution_ids if execution_id]
        if not ids:
            return {}
        uuid_ids: List[uuid.UUID] = []
        for execution_id in ids:
            try:
                uuid_ids.append(uuid.UUID(execution_id))
            except ValueError:
                continue

        # The two attributions are read as two index-driven branches, each
        # grouped on its own, and only then merged. Matching
        # ``coalesce(cast(flow_execution_id), <session source id>)`` against
        # the page's ids, as this used to, cannot use any index: every list
        # request read every gateway row of every account (issue #1197).
        def _gateway_rows(*conditions: Any) -> List[Any]:
            return [
                *conditions,
                ApiUsage.action_type == "model_gateway",
                ApiUsage.model_alias.isnot(None),
                exclude_customer_overhead_condition(),
            ]

        # Branch 1, direct attribution: ``ix_api_usage_flow_execution_id``.
        alias = usage_alias(db, account_id)
        direct = (
            select(
                cast(ApiUsage.flow_execution_id, String).label("execution_id"),
                alias.label("model_alias"),
                func.max(ApiUsage.provider_name).label("provider_name"),
                func.count(ApiUsage.id).label("request_count"),
            )
            .where(*_gateway_rows(ApiUsage.flow_execution_id.in_(uuid_ids)))
            .group_by(ApiUsage.flow_execution_id, alias)
        )

        # Branch 2, rows with no flow_execution_id whose runtime session was
        # created for the execution (a row that has a flow_execution_id
        # belongs to branch 1 only, the precedence the coalesce gave it). The
        # sessions are found by source (``uq_runtime_session_account_source``
        # when the account is known), then each session's usage through
        # ``ix_api_usage_runtime_session_id``. The per-session aggregate is a
        # LATERAL subquery on purpose: a plain join lets the planner hash the
        # handful of sessions against a sequential scan of api_usage, because
        # long interactive sessions make the per-session row estimate large.
        per_session = (
            select(
                alias.label("model_alias"),
                func.max(ApiUsage.provider_name).label("provider_name"),
                func.count(ApiUsage.id).label("request_count"),
            )
            .where(
                *_gateway_rows(
                    ApiUsage.runtime_session_id == RuntimeSession.id,
                    ApiUsage.flow_execution_id.is_(None),
                )
            )
            .group_by(alias)
            .lateral("per_session")
        )
        session_filters = [
            RuntimeSession.session_source_type == "flow_execution",
            RuntimeSession.session_source_id.in_(ids),
        ]
        if account_id is not None:
            session_filters.insert(0, RuntimeSession.account_id == account_id)
        via_session = (
            select(
                RuntimeSession.session_source_id.label("execution_id"),
                per_session.c.model_alias,
                per_session.c.provider_name,
                per_session.c.request_count,
            )
            .select_from(RuntimeSession)
            .join(per_session, true())
            .where(*session_filters)
        )
        attributed = union_all(direct, via_session).subquery("attributed")
        request_count = func.sum(attributed.c.request_count)

        rows = db.execute(
            select(
                attributed.c.execution_id,
                attributed.c.model_alias,
                func.max(attributed.c.provider_name).label("provider_name"),
                request_count.label("request_count"),
            )
            .group_by(attributed.c.execution_id, attributed.c.model_alias)
            .order_by(
                attributed.c.execution_id,
                request_count.desc(),
                attributed.c.model_alias.asc(),
            )
        ).all()

        models_by_execution: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            models_by_execution.setdefault(str(row.execution_id), []).append(
                {
                    "model_alias": row.model_alias,
                    "provider_name": row.provider_name,
                    "request_count": int(row.request_count or 0),
                }
            )
        return models_by_execution

    def find_model_call_timeout_evidence(
        self,
        db: Session,
        *,
        execution_id: uuid.UUID,
        account_id: uuid.UUID | None,
        idle_seconds: int,
    ) -> tuple[float, int] | None:
        """Find the longest model call that can explain an execution timeout.

        A call the run recovered from explains nothing: only calls after the
        last successful one within the bound can have used up the deadline.

        Args:
            db: Database session.
            execution_id: Owning execution, matched directly or by session source.
            account_id: Owning account, part of the unique session source key.
            idle_seconds: Effective stream idle bound for the execution.

        Returns:
            Duration in seconds and HTTP status of the longest qualifying call,
            or None when no non-cancelled call exceeded the bound or returned a
            5xx, or a successful call followed each of them.
        """
        unhealthy = or_(
            ApiUsage.duration > idle_seconds,
            ApiUsage.status_code.between(500, 599),
        )
        candidates = select(
            ApiUsage.duration,
            ApiUsage.status_code,
            ApiUsage.timestamp,
            unhealthy.label("unhealthy"),
        ).where(
            gateway_action_condition(),
            exclude_customer_overhead_condition(),
            # Stopping the agent can itself produce a client cancellation.
            ApiUsage.status_code != 499,
            or_(unhealthy, ApiUsage.status_code < 400),
        )
        # Keep each branch keyed by an indexed API usage foreign key. Explicit
        # execution attribution takes precedence over the session source.
        direct = candidates.where(ApiUsage.flow_execution_id == execution_id)
        session_id = (
            select(RuntimeSession.id)
            .where(
                RuntimeSession.account_id == account_id,
                RuntimeSession.session_source_type == "flow_execution",
                RuntimeSession.session_source_id == str(execution_id),
            )
            .scalar_subquery()
        )
        via_session = candidates.where(
            ApiUsage.flow_execution_id.is_(None),
            ApiUsage.runtime_session_id == session_id,
        )
        attributed = union_all(direct, via_session).cte("attributed")
        # The row is written when the call ends, so its time orders outcomes.
        recovered_at = (
            select(func.max(attributed.c.timestamp))
            .where(attributed.c.unhealthy.is_(False))
            .scalar_subquery()
        )
        row = db.execute(
            select(attributed.c.duration, attributed.c.status_code)
            .where(
                attributed.c.unhealthy.is_(True),
                or_(recovered_at.is_(None), attributed.c.timestamp > recovered_at),
            )
            .order_by(attributed.c.duration.desc(), attributed.c.status_code.desc())
            .limit(1)
        ).first()
        return (row.duration, row.status_code) if row is not None else None

    def execution_routing_page(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        execution_id: uuid.UUID,
        skip: int,
        limit: int,
    ) -> tuple[dict[str, int], list[dict[str, Any]]]:
        """Aggregate metadata and read a bounded page for an authorized run.

        Explicit execution attribution wins. Keep both paths indexable and
        include session summaries without replay or governance traffic.
        """
        if not 1 <= limit <= 50 or skip < 0:
            raise ValueError("Invalid routing receipt page")
        usage = models.ApiUsage
        meta = usage.meta_data
        retries = meta["upstream_retries"]
        retry_count = case(
            (
                and_(
                    func.jsonb_typeof(retries) == "number",
                    retries.astext.op("~")("^[0-9]{1,9}$"),
                ),
                cast(retries.astext, Integer),
            )
        )
        candidates = select(
            usage.id,
            usage.timestamp,
            usage.is_retry,
            usage.status_code,
            retry_count.label("upstream_retries"),
            meta["purpose"].astext.label("purpose"),
        ).where(
            usage.account_id == account_id,
            gateway_action_condition(),
            exclude_customer_overhead_condition(),
        )
        session_id = (
            select(RuntimeSession.id)
            .where(
                RuntimeSession.account_id == account_id,
                RuntimeSession.session_source_type == "flow_execution",
                RuntimeSession.session_source_id == str(execution_id),
            )
            .scalar_subquery()
        )
        attributed = union_all(
            candidates.where(usage.flow_execution_id == execution_id),
            candidates.where(
                usage.flow_execution_id.is_(None),
                usage.runtime_session_id == session_id,
            ),
        ).subquery()
        rows = attributed.c
        totals = (
            db.execute(
                select(
                    func.count().label("total"),
                    func.count()
                    .filter(rows.purpose == "session_summary")
                    .label("session_summaries"),
                    func.count()
                    .filter(own_failure_condition(rows.status_code, rows.purpose))
                    .label("errors"),
                    func.count()
                    .filter(rows.is_retry.is_(True))
                    .label("client_retries"),
                    func.coalesce(func.sum(rows.upstream_retries), 0).label(
                        "upstream_retries"
                    ),
                ).select_from(attributed)
            )
            .mappings()
            .one()
        )
        page = (
            select(attributed)
            .order_by(rows.timestamp, rows.id)
            .offset(skip)
            .limit(limit)
            .subquery()
        )
        # Do not hydrate ApiUsage or transfer its metadata document. Only the
        # requested page needs routing details, never request/response data.
        query = (
            select(
                page,
                usage.provider_name,
                usage.model_alias,
                usage.upstream_request_id,
                meta["requested_model"].label("requested_model"),
                meta["upstream_provider"].label("upstream_provider"),
                meta["gateway_attempt"].label("gateway_attempt"),
                meta["gateway_request_id"].label("gateway_request_id"),
                meta["transport_attempts"].label("transport_attempts"),
                meta["upstream_parameters"]["model"].label("model"),
                meta["upstream_parameters"]["store"].label("store"),
                meta["upstream_parameters"]["provider"].label("preferences"),
                meta["route_snapshot"].label("snapshot"),
            )
            .join_from(page, usage, usage.id == page.c.id)
            .where(usage.account_id == account_id)
            .order_by(page.c.timestamp, page.c.id)
        )
        return dict(totals), [dict(row) for row in db.execute(query).mappings()]

    def review_request_facts(
        self, db: Session, *, execution_id: Any, account_id: Any
    ) -> list[dict[str, Any]]:
        """Read only non-content request facts for one authorized execution.

        Args:
            db: Database session.
            execution_id: Execution already authorized by the caller.
            account_id: Authenticated account, enforced again in the query.

        Returns:
            Recorded requests in completion order, without payloads or identities.
        """
        from preloop.models import models

        usage = models.ApiUsage
        rows = (
            db.query(
                usage.duration,
                usage.provider_name,
                usage.is_retry,
                usage.error_class,
                usage.meta_data["upstream_parameters"].label("upstream_parameters"),
                usage.meta_data["upstream_provider"].astext.label("upstream_provider"),
                usage.meta_data["upstream_retries"].label("upstream_retries"),
                usage.meta_data["first_response_at"].label("first_response_at"),
                usage.meta_data["finish_reason"].astext.label("finish_reason"),
            )
            .filter(
                usage.account_id == account_id,
                usage.flow_execution_id == execution_id,
                usage.action_type == "model_gateway",
                exclude_customer_overhead_condition(),
            )
            .order_by(usage.timestamp, usage.id)
            .all()
        )
        return [dict(row._mapping) for row in rows]

    def get_execution_spend_by_model(
        self,
        db: Session,
        *,
        account_id: uuid.UUID,
        execution_ids: Sequence[uuid.UUID],
    ) -> Sequence[Any]:
        """Total the calls that used tokens in a set of executions, per model.

        Args:
            db: Database session.
            account_id: Account that owns the executions.
            execution_ids: Executions to read, for example of one conversation.

        Returns:
            Rows with ``ai_model_id``, ``requests``, ``cost`` (None when no call
            has one) and ``unpriced``, the calls a trusted sum leaves out.
        """
        if not execution_ids:
            return []
        return db.execute(
            select(
                ApiUsage.ai_model_id,
                func.count().label("requests"),
                func.sum(ApiUsage.estimated_cost).label("cost"),
                func.count().filter(missing_price_condition()).label("unpriced"),
            )
            .where(
                ApiUsage.account_id == account_id,
                ApiUsage.flow_execution_id.in_(execution_ids),
                ApiUsage.action_type == "model_gateway",
                ApiUsage.total_tokens > 0,
                exclude_customer_overhead_condition(),
            )
            .group_by(ApiUsage.ai_model_id)
        ).all()

    def get_gateway_usage_for_execution(
        self,
        db: Session,
        execution_id: str,
    ) -> Dict[str, Any]:
        """Return explicit gateway usage totals for an execution when available.

        ``estimated_cost`` is deliberately NOT coalesced to ``0.0``: a NULL
        cost means "we could not price this", which is different from "this
        was free". When no request could be priced the cost stays ``None`` and
        callers render the token volume instead (see ``unpriced_tokens``).

        Args:
            db: Database session.
            execution_id: Owning flow execution id.

        Returns:
            Usage totals including ``estimated_cost`` (``None`` when nothing
            was priceable), ``cost_is_partial`` when priced and unpriced rows
            are mixed, and the unpriced request/token volume.
        """
        unpriced_condition = unpriced_execution_condition()
        # Subscription (OAuth) rows record $0 spend and keep the catalog
        # price of the same tokens in meta_data.api_equivalent_cost. That
        # estimate is what a USD ceiling can compare for such runs.
        subscription_condition = and_(
            ApiUsage.cost_source == "subscription",
            ApiUsage.total_tokens > 0,
        )
        equivalent = ApiUsage.meta_data["api_equivalent_cost"]
        has_equivalent = func.jsonb_typeof(equivalent) == "number"
        row = (
            db.query(
                func.count(ApiUsage.id).label("api_requests"),
                func.coalesce(func.sum(ApiUsage.prompt_tokens), 0).label(
                    "prompt_tokens"
                ),
                func.coalesce(func.sum(ApiUsage.completion_tokens), 0).label(
                    "completion_tokens"
                ),
                func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("total_tokens"),
                # Left un-coalesced on purpose: NULL means "unknown", not zero.
                func.sum(ApiUsage.estimated_cost).label("estimated_cost"),
                func.count(ApiUsage.estimated_cost).label("priced_requests"),
                func.count(ApiUsage.id)
                .filter(unpriced_condition)
                .label("unpriced_requests"),
                func.coalesce(
                    func.sum(ApiUsage.total_tokens).filter(unpriced_condition), 0
                ).label("unpriced_tokens"),
                func.coalesce(
                    func.sum(ApiUsage.prompt_tokens).filter(unpriced_condition), 0
                ).label("unpriced_prompt_tokens"),
                func.coalesce(
                    func.sum(ApiUsage.completion_tokens).filter(unpriced_condition), 0
                ).label("unpriced_completion_tokens"),
                func.count(ApiUsage.id)
                .filter(subscription_condition)
                .label("subscription_requests"),
                func.count(ApiUsage.id)
                .filter(subscription_condition, has_equivalent)
                .label("subscription_estimated_requests"),
                func.sum(cast(equivalent.astext, Float))
                .filter(subscription_condition, has_equivalent)
                .label("api_equivalent_cost"),
                *cache_split_columns(),
            )
            .filter(
                ApiUsage.action_type == "model_gateway",
                ApiUsage.flow_execution_id == execution_id,
                exclude_customer_overhead_condition(),
            )
            .first()
        )
        if row is None:
            return {
                "api_requests": 0,
                "token_usage": {
                    "total_tokens": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    **EMPTY_CACHE_SPLIT,
                },
                "estimated_cost": 0.0,
                "has_pricing": False,
                "cost_is_partial": False,
                "unpriced_requests": 0,
                "unpriced_tokens": 0,
                "unpriced_prompt_tokens": 0,
                "unpriced_completion_tokens": 0,
                "subscription_requests": 0,
                "subscription_unestimated_requests": 0,
                "api_equivalent_cost": None,
            }

        priced_requests = int(row.priced_requests or 0)
        subscription_requests = int(row.subscription_requests or 0)
        raw_equivalent = row.api_equivalent_cost
        unpriced_requests = int(row.unpriced_requests or 0)
        raw_cost = row.estimated_cost
        return {
            "api_requests": int(row.api_requests or 0),
            "token_usage": {
                "total_tokens": int(row.total_tokens or 0),
                "input_tokens": int(row.prompt_tokens or 0),
                "output_tokens": int(row.completion_tokens or 0),
                **cache_split_from_row(row),
            },
            "estimated_cost": (
                round(float(raw_cost), 6) if raw_cost is not None else None
            ),
            "has_pricing": priced_requests > 0,
            # True when a real cost exists but excludes unpriced traffic, so
            # callers can label the number as incomplete rather than final.
            "cost_is_partial": priced_requests > 0 and unpriced_requests > 0,
            "unpriced_requests": unpriced_requests,
            "unpriced_tokens": int(row.unpriced_tokens or 0),
            "unpriced_prompt_tokens": int(row.unpriced_prompt_tokens or 0),
            "unpriced_completion_tokens": int(row.unpriced_completion_tokens or 0),
            # Subscription-covered requests record $0 spend. The catalog
            # estimate of the same tokens (an estimate, not a charge) is
            # summed separately; None when no such request had a price.
            "subscription_requests": subscription_requests,
            "subscription_unestimated_requests": subscription_requests
            - int(row.subscription_estimated_requests or 0),
            "api_equivalent_cost": (
                round(float(raw_equivalent), 6) if raw_equivalent is not None else None
            ),
        }

    def count_by_execution_timeframe(
        self,
        db: Session,
        execution: Any,
    ) -> int:
        """Count API requests made during execution timeframe."""
        from preloop.models import models

        # Imported rows (host-exec hooks, subscription seat usage) are linked
        # to the execution for display but are not API requests.
        explicit_count = (
            db.query(ApiUsage)
            .filter(
                ApiUsage.flow_execution_id == execution.id,
                or_(
                    ApiUsage.action_type.is_(None),
                    ApiUsage.action_type != self.IMPORTED_USAGE_ACTION_TYPE,
                ),
            )
            .count()
        )
        if explicit_count:
            return explicit_count

        if not execution.start_time:
            return 0

        # Get the flow and its owner
        flow = db.query(models.Flow).filter(models.Flow.id == execution.flow_id).first()

        if not flow or not flow.account_id:
            return 0

        # Get the first user in the account (the one who owns the API key)
        account = (
            db.query(models.Account)
            .filter(models.Account.id == flow.account_id)
            .first()
        )

        if not account or not account.users:
            return 0

        # Get API usage for the execution timeframe (gateway traffic only).
        query = db.query(ApiUsage).filter(
            ApiUsage.user_id.in_([u.id for u in account.users]),
            ApiUsage.action_type == "model_gateway",
            ApiUsage.timestamp >= execution.start_time,
        )

        if execution.end_time:
            query = query.filter(ApiUsage.timestamp <= execution.end_time)

        return query.count()

    def _governance_spend_query(
        self, db: Session, *, account_id: str, start: datetime
    ) -> Any:
        """Select the small indexed governance subset, including reservations."""
        return db.query(self.model).filter(
            self.model.account_id == account_id,
            self.model.timestamp >= start,
            # Keep the partial-index predicate and expression key literal so
            # PostgreSQL can use it even with a generic prepared statement plan.
            text(
                "api_usage.action_type = 'model_gateway' AND "
                "(api_usage.meta_data ->> 'purpose') IN "
                "('governance_session_digest', 'governance_review') AND "
                "(api_usage.meta_data ->> 'funding') = 'platform'"
            ),
        )

    def snapshot_governance_spend(
        self, db: Session, *, account_id: str, start: datetime
    ) -> GovernanceSpendSnapshot:
        """Read weekly spend before taking the account admission lock.

        Retain row costs rather than a wall-clock cutoff: inserts may carry old
        usage timestamps or commit after admission starts. Settlements may change
        an existing reservation in either direction.
        """
        costs = (
            self._governance_spend_query(db, account_id=account_id, start=start)
            .with_entities(
                func.jsonb_object_agg(
                    cast(self.model.id, String),
                    func.coalesce(self.model.estimated_cost, 0.0),
                ),
            )
            .scalar()
        )
        costs = costs or {}
        return GovernanceSpendSnapshot(
            account_id, start, costs, math.fsum(costs.values())
        )

    def governance_spend_since_snapshot(
        self, db: Session, *, snapshot: GovernanceSpendSnapshot
    ) -> float:
        """Apply only inserted or changed costs under the account admission lock.

        PostgreSQL READ COMMITTED supplies a fresh statement snapshot after the
        lock wait. Costs that have not changed remain in the baseline. Removed or
        reclassified historical rows can only leave a conservative overestimate;
        admission never depends on concurrent retention reducing spend.
        """
        rows = (
            self._governance_spend_query(
                db, account_id=snapshot.account_id, start=snapshot.start
            )
            .with_entities(self.model.id, self.model.estimated_cost)
            .filter(
                text(
                    "COALESCE(api_usage.estimated_cost, 0) IS DISTINCT FROM "
                    "((CAST(:governance_costs AS jsonb) ->> api_usage.id::text)"
                    "::double precision)"
                ).bindparams(governance_costs=json.dumps(snapshot.costs))
            )
            .all()
        )
        return snapshot.total + sum(
            (cost or 0.0) - snapshot.costs.get(str(identifier), 0.0)
            for identifier, cost in rows
        )

    def get_gateway_spend(
        self,
        db: Session,
        *,
        account_id: str,
        start: datetime,
        flow_id: Optional[str] = None,
        api_key_id: Optional[str] = None,
        runtime_principal_id: Optional[str] = None,
        model_alias: Optional[str] = None,
        purpose: Optional[str] = None,
        funding: Optional[str] = None,
        account_ids: Optional[Sequence[str]] = None,
    ) -> float:
        """Sum estimated gateway spend for an account since a timestamp.

        Args:
            db: Database session.
            account_id: Owning account id.
            account_ids: When given, sum over these accounts instead of
                ``account_id`` alone (account hook H8).
            start: Inclusive lower bound on ``timestamp``.
            flow_id: Optional flow id filter.
            api_key_id: Optional API key id filter.
            runtime_principal_id: Optional runtime principal filter.
            model_alias: Optional gateway model alias filter.
            purpose: Optional ``meta_data.purpose`` filter.
            funding: Optional ``platform`` or ``account`` analysis funding filter.

        Returns:
            Total estimated gateway spend in USD (``0.0`` when none).
        """
        if purpose is not None and purpose not in GATEWAY_USAGE_PURPOSES:
            raise ValueError(f"Invalid gateway usage purpose: {purpose!r}")
        if funding is not None and funding not in GATEWAY_USAGE_FUNDING:
            raise ValueError(f"Invalid gateway usage funding: {funding!r}")
        query = db.query(
            func.coalesce(func.sum(self.model.estimated_cost), 0.0)
        ).filter(
            self.model.action_type == "model_gateway",
            _usage_account_clause(self.model.account_id, account_id, account_ids),
            self.model.timestamp >= start,
        )
        if flow_id:
            query = query.filter(self.model.flow_id == flow_id)
        if api_key_id:
            query = query.filter(self.model.api_key_id == api_key_id)
        if runtime_principal_id:
            query = query.filter(
                self.model.runtime_principal_id == runtime_principal_id
            )
        if model_alias:
            query = query.filter(
                usage_alias_is(db, account_ids or account_id, model_alias)
            )
        if purpose:
            query = query.filter(self.model.meta_data["purpose"].astext == purpose)
        else:
            # Generic (untargeted) spend reads reflect the account's real
            # agent traffic; replay-validation runs are excluded like in the
            # usage aggregations above. Purpose-targeted reads (e.g. the
            # optimizer's daily cap) are unaffected.
            query = query.filter(exclude_customer_overhead_condition())
        if funding is not None:
            query = query.filter(self.model.meta_data["funding"].astext == funding)
        return float(query.scalar() or 0.0)

    def list_gateway_tool_usage_in_window(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        start: datetime,
        end: datetime,
        limit: int = 5000,
    ) -> List[Any]:
        """Project the fields needed for tool schema costs, newest first.

        Keep the existing half-open window and row limit. Selecting only the
        tools_meta subtree prevents unrelated request/response metadata from
        being transferred and decoded for thousands of reporting rows.

        Args:
            db: Database session.
            account_id: Owning account id.
            start: Inclusive window start.
            end: Exclusive window end.
            limit: Maximum number of rows to return.

        Returns:
            Lightweight rows containing pricing, principal and tool metadata.
        """
        return (
            db.query(
                self.model.ai_model_id,
                self.model.model_alias,
                self.model.prompt_tokens,
                self.model.estimated_cost,
                self.model.cost_source,
                self.model.runtime_principal_id,
                self.model.runtime_principal_name,
                self.model.runtime_principal_type,
                func.jsonb_build_object(
                    "tools_meta", self.model.meta_data["tools_meta"]
                ).label("meta_data"),
            )
            .filter(
                self.model.action_type == "model_gateway",
                self.model.account_id == account_id,
                self.model.timestamp >= start,
                self.model.timestamp < end,
            )
            .order_by(self.model.timestamp.desc())
            .limit(limit)
            .all()
        )

    def export_gateway_rows(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        start: datetime,
        end: datetime,
        limit: int,
    ) -> List[Dict[str, Any]]:
        """Read bounded usage facts without loading content-bearing metadata."""
        row = self.model
        rows = (
            db.query(
                row.id,
                row.timestamp,
                row.model_alias,
                row.provider_name,
                row.upstream_request_id,
                row.status_code,
                row.prompt_tokens,
                row.completion_tokens,
                row.total_tokens,
                row.estimated_cost,
                row.meta_data["upstream_provider"].astext.label("upstream_provider"),
                row.meta_data["upstream_parameters"].label("upstream_parameters"),
                row.meta_data["gateway_request_id"].label("gateway_request_id"),
                row.meta_data["transport_attempts"].label("transport_attempts"),
                row.meta_data["route_snapshot"]["private_review"].label(
                    "private_review"
                ),
                row.meta_data["route_snapshot"]["credential_ref"].label(
                    "credential_reference"
                ),
            )
            .filter(
                row.account_id == account_id,
                row.action_type == "model_gateway",
                row.timestamp >= start,
                row.timestamp < end,
            )
            .order_by(row.timestamp.desc(), row.id.desc())
            .limit(limit)
            .all()
        )
        return [dict(item._mapping) for item in rows]

    def list_gateway_rows_in_window(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        start: datetime,
        end: datetime,
        limit: int = 5000,
    ) -> List[ApiUsage]:
        """List full model-gateway ``ApiUsage`` rows in a half-open window.

        In-tree reporting and the Enterprise tool-cost detector use
        :meth:`list_gateway_tool_usage_in_window`, which projects
        ``tools_meta`` without transferring request/response payloads.
        This wide reader remains for callers that still need complete rows.

        Args:
            db: Database session.
            account_id: Owning account id.
            start: Inclusive window start.
            end: Exclusive window end.
            limit: Maximum number of rows to return (newest first).

        Returns:
            Matching gateway usage rows ordered newest-first.
        """
        return (
            db.query(self.model)
            .filter(
                self.model.action_type == "model_gateway",
                self.model.account_id == account_id,
                self.model.timestamp >= start,
                self.model.timestamp < end,
            )
            .order_by(self.model.timestamp.desc())
            .limit(limit)
            .all()
        )

    def count_successful_gateway_calls_for_session(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        runtime_session_id: Union[uuid.UUID, str],
    ) -> int:
        """Count persisted successful calls for flow and non-flow sessions.

        Usage rows exist before optional summary refresh. Flow calls are not
        mirrored into RuntimeSessionActivity, so that store cannot drive a
        shared summary cadence. Internal-purpose rows (the summary and title
        calls themselves) are not agent traffic and do not move the cadence.
        """
        purpose = self.model.meta_data.op("->>")(literal_column("'purpose'"))
        return (
            db.query(self.model)
            .filter(
                self.model.action_type == "model_gateway",
                self.model.account_id == account_id,
                self.model.runtime_session_id == runtime_session_id,
                self.model.status_code >= 200,
                self.model.status_code < 300,
                or_(purpose.is_(None), purpose.notin_(sorted(GATEWAY_USAGE_PURPOSES))),
            )
            .count()
        )

    def list_execution_ids_for_session(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        runtime_session_id: Union[uuid.UUID, str],
        limit: int = 25,
    ) -> List[uuid.UUID]:
        """List the flow executions attributed to one runtime session.

        A runtime session carries the governed calls a run makes, and that
        usage is the only link between a session and the execution behind it.
        Newest first and bounded: the callers of this (note scoping, #637)
        want the runs a session is or was recently carrying, not its history.

        Args:
            db: Database session.
            account_id: Account scope. A session id alone must not cross it.
            runtime_session_id: The session to look under.
            limit: Most recent distinct executions to return.

        Returns:
            Distinct ``flow_execution_id`` values, newest usage first.
        """
        rows = (
            db.query(
                self.model.flow_execution_id,
                func.max(self.model.timestamp).label("last_seen"),
            )
            .filter(
                self.model.account_id == account_id,
                self.model.runtime_session_id == runtime_session_id,
                self.model.flow_execution_id.isnot(None),
            )
            .group_by(self.model.flow_execution_id)
            .order_by(func.max(self.model.timestamp).desc())
            .limit(limit)
            .all()
        )
        return [row.flow_execution_id for row in rows]

    def list_session_request_rows(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        runtime_session_id: Union[uuid.UUID, str],
        start_date: Optional[datetime] = None,
        limit: int = 100,
        offset: int = 0,
        failed_only: bool = False,
        event_ids: Optional[List[str]] = None,
    ) -> List[ApiUsage]:
        """List per-request gateway usage rows for one runtime session.

        Returns full ``ApiUsage`` rows (one per gateway request) so the
        front-end timeline can be built from real per-request data instead of
        the sparse captured gateway events. Rows are ordered oldest-first so
        callers can present a stable chronological stream.

        Args:
            db: Database session.
            account_id: Owning account id.
            runtime_session_id: Runtime session whose requests to list.
            limit: Maximum number of rows to return.
            offset: Number of rows to skip (pagination).
            failed_only: When True, restrict to failures of the session's own
                requests.
            event_ids: Optional explicit ``ApiUsage`` ids to restrict to.

        Returns:
            Matching gateway usage rows ordered oldest-first.
        """
        query = db.query(self.model).filter(
            self.model.action_type == "model_gateway",
            self.model.account_id == account_id,
            self.model.runtime_session_id == runtime_session_id,
            self.model.timestamp >= start_date if start_date is not None else True,
        )
        if failed_only:
            query = query.filter(own_failure_condition())
        if event_ids is not None:
            query = query.filter(self.model.id.in_(event_ids))
        return (
            query.order_by(self.model.timestamp.asc(), self.model.id.asc())
            .limit(limit)
            .offset(offset)
            .all()
        )

    def list_session_request_keys(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        runtime_session_id: Union[uuid.UUID, str],
        after: Optional[tuple[datetime, uuid.UUID]] = None,
        limit: int = 1000,
    ) -> List[SimpleNamespace]:
        """List ``(id, timestamp)`` of a session's real gateway requests.

        Column-projected so callers can index a whole session history without
        loading ``meta_data``. Internal analysis purposes are excluded, and rows
        keep the oldest-first order of :meth:`list_session_request_rows`.

        Args:
            db: Database session.
            account_id: Owning account id.
            runtime_session_id: Runtime session whose requests to list.
            after: Exclusive ``(timestamp, id)`` keyset cursor.
            limit: Maximum number of rows to return.

        Returns:
            Namespaces with ``id`` and ``timestamp``, oldest first.
        """
        purpose = self.model.meta_data.op("->>")(literal_column("'purpose'"))
        query = db.query(self.model.id, self.model.timestamp).filter(
            self.model.action_type == "model_gateway",
            self.model.account_id == account_id,
            self.model.runtime_session_id == runtime_session_id,
            or_(purpose.is_(None), purpose.notin_(sorted(GATEWAY_USAGE_PURPOSES))),
        )
        if after is not None:
            query = query.filter(
                tuple_(self.model.timestamp, self.model.id) > tuple_(*after)
            )
        rows = (
            query.order_by(self.model.timestamp.asc(), self.model.id.asc())
            .limit(limit)
            .all()
        )
        return [SimpleNamespace(id=row.id, timestamp=row.timestamp) for row in rows]

    def list_session_context_measurements(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        runtime_session_id: Union[uuid.UUID, str],
        start_date: datetime,
        end_date: datetime,
        after: Optional[tuple[datetime, uuid.UUID]] = None,
        limit: int = 1000,
    ) -> List[SimpleNamespace]:
        """Page real request model/token fields within ``[start_date, end_date)``.

        Project scalar columns only: weekly context measurements do not need
        request payloads. Filter internal analysis in SQL and use the same
        timestamp/id ordering as the session history index.
        """
        purpose = self.model.meta_data.op("->>")(literal_column("'purpose'"))
        query = db.query(
            self.model.id,
            self.model.timestamp,
            self.model.ai_model_id,
            self.model.model_alias,
            self.model.provider_name,
            self.model.prompt_tokens,
        ).filter(
            self.model.action_type == "model_gateway",
            self.model.account_id == account_id,
            self.model.runtime_session_id == runtime_session_id,
            self.model.timestamp >= start_date,
            self.model.timestamp < end_date,
            or_(purpose.is_(None), purpose.notin_(sorted(GATEWAY_USAGE_PURPOSES))),
        )
        if after is not None:
            query = query.filter(
                tuple_(self.model.timestamp, self.model.id) > tuple_(*after)
            )
        rows = (
            query.order_by(self.model.timestamp.asc(), self.model.id.asc())
            .limit(limit)
            .all()
        )
        return [SimpleNamespace(**row._mapping) for row in rows]

    # Hard cap on cache-rollup rows per session. Even a very long-lived agent
    # session stays well under this; the cap only guards against a pathological
    # session flooding the API pod's memory. Hitting it is logged because the
    # resulting summary silently under-counts the session.
    SESSION_CACHE_ROWS_LIMIT = 50_000

    def list_session_cache_rows(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        runtime_session_id: Union[uuid.UUID, str],
        start_date: Optional[datetime] = None,
    ) -> List[SimpleNamespace]:
        """List the cache-accounting columns for every request in a session.

        Deliberately column-projected rather than a full ORM load: the session
        cache rollup covers ALL requests (it must not change as the UI pages),
        and full rows carry ``meta_data`` with capped-but-still-large request
        and response bodies. Only ``meta_data['usage_details']`` is pulled from
        the JSONB, which is the sole part cache accounting reads.

        Rows are capped at :attr:`SESSION_CACHE_ROWS_LIMIT` as a memory guard;
        exceeding it logs a warning because the rollup then under-counts.

        Args:
            db: Database session.
            account_id: Owning account id.
            runtime_session_id: Runtime session to summarize.

        Returns:
            Lightweight namespaces shaped like ``ApiUsage`` rows for the fields
            :mod:`preloop.services.cache_accounting` consumes.
        """
        rows = (
            db.query(
                self.model.prompt_tokens,
                self.model.cache_read_tokens,
                self.model.cache_creation_tokens,
                self.model.model_alias,
                self.model.provider_name,
                self.model.usage_source,
                self.model.meta_data["usage_details"].label("usage_details"),
            )
            .filter(
                exclude_customer_overhead_condition(),
                self.model.action_type == "model_gateway",
                self.model.account_id == account_id,
                self.model.runtime_session_id == runtime_session_id,
                self.model.timestamp >= start_date if start_date is not None else True,
            )
            .limit(self.SESSION_CACHE_ROWS_LIMIT + 1)
            .all()
        )
        if len(rows) > self.SESSION_CACHE_ROWS_LIMIT:
            rows = rows[: self.SESSION_CACHE_ROWS_LIMIT]
            logger.warning(
                "Session cache rollup truncated at %d rows for runtime session "
                "%s (account %s); the cache summary under-counts this session.",
                self.SESSION_CACHE_ROWS_LIMIT,
                runtime_session_id,
                account_id,
            )
        return [
            SimpleNamespace(
                prompt_tokens=row.prompt_tokens,
                cache_read_tokens=row.cache_read_tokens,
                cache_creation_tokens=row.cache_creation_tokens,
                model_alias=row.model_alias,
                provider_name=row.provider_name,
                usage_source=row.usage_source,
                meta_data={"usage_details": row.usage_details}
                if row.usage_details is not None
                else None,
            )
            for row in rows
        ]

    def count_session_request_rows(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        runtime_session_id: Union[uuid.UUID, str],
        start_date: Optional[datetime] = None,
        failed_only: bool = False,
        event_ids: Optional[List[str]] = None,
    ) -> int:
        """Count per-request gateway usage rows for one runtime session.

        Args:
            db: Database session.
            account_id: Owning account id.
            runtime_session_id: Runtime session whose requests to count.
            failed_only: When True, count only failures of the session's own
                requests.
            event_ids: Optional explicit ``ApiUsage`` ids to restrict to.

        Returns:
            Number of matching gateway usage rows.
        """
        query = db.query(func.count(self.model.id)).filter(
            self.model.action_type == "model_gateway",
            self.model.account_id == account_id,
            self.model.runtime_session_id == runtime_session_id,
            self.model.timestamp >= start_date if start_date is not None else True,
        )
        if failed_only:
            query = query.filter(own_failure_condition())
        if event_ids is not None:
            query = query.filter(self.model.id.in_(event_ids))
        return int(query.scalar() or 0)

    def get_runtime_principal_gateway_averages(
        self,
        db: Session,
        *,
        account_id: str,
        runtime_principal_id: str,
        start: datetime,
        end: Optional[datetime] = None,
        exclude_runtime_session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Aggregate per-request gateway usage averages for one principal.

        Used to capture a baseline before an optimization action is applied
        and to measure the realized outcome afterwards.

        Args:
            db: Database session.
            account_id: Owning account id.
            runtime_principal_id: Runtime principal to aggregate for.
            start: Inclusive window start.
            end: Optional inclusive window end.
            exclude_runtime_session_id: Optional session to exclude (e.g. the
                session the action was applied from).

        Returns:
            Dict with ``requests``, ``avg_total_tokens_per_request``, and
            ``avg_cost_per_request``; zeros when no requests matched.
        """
        query = db.query(
            func.count(ApiUsage.id).label("requests"),
            func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("total_tokens"),
            func.coalesce(func.sum(ApiUsage.estimated_cost), 0.0).label("total_cost"),
        ).filter(
            ApiUsage.action_type == "model_gateway",
            ApiUsage.account_id == account_id,
            exclude_customer_overhead_condition(),
            ApiUsage.runtime_principal_id == runtime_principal_id,
            ApiUsage.timestamp >= start,
        )
        if end is not None:
            query = query.filter(ApiUsage.timestamp <= end)
        if exclude_runtime_session_id:
            query = query.filter(
                or_(
                    ApiUsage.runtime_session_id.is_(None),
                    ApiUsage.runtime_session_id != exclude_runtime_session_id,
                )
            )
        row = query.first()
        requests = int(row.requests or 0) if row else 0
        total_tokens = int(row.total_tokens or 0) if row else 0
        total_cost = float(row.total_cost or 0.0) if row else 0.0
        return {
            "requests": requests,
            "avg_total_tokens_per_request": (
                round(total_tokens / requests, 2) if requests else 0.0
            ),
            "avg_cost_per_request": (
                round(total_cost / requests, 6) if requests else 0.0
            ),
        }

    def get_dashboard_usage_stats(
        self, db: Session, *, account_id: str, since: datetime
    ) -> Dict[str, Any]:
        """Aggregate high-level API usage metrics for dashboard telemetry."""
        row = (
            db.query(
                func.sum(self.model.estimated_cost).label("estimated_cost"),
                func.count(self.model.id).label("total_calls"),
                func.sum(case((self.model.status_code < 400, 1), else_=0)).label(
                    "success_calls"
                ),
            )
            .filter(
                self.model.account_id == account_id,
                self.model.timestamp >= since,
            )
            .first()
        )
        return {
            "estimated_cost": float(row.estimated_cost or 0.0) if row else 0.0,
            "total_calls": int(row.total_calls or 0) if row else 0,
            "success_calls": int(row.success_calls or 0) if row else 0,
        }

    def get_gateway_usage_by_api_key(
        self,
        db: Session,
        *,
        api_key_id: str,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """Get recent gateway usage for an API key."""
        rows = (
            db.query(
                ApiUsage.account_id,
                ApiUsage.ai_model_id,
                ApiUsage.model_alias,
                ApiUsage.provider_name,
                ApiUsage.runtime_principal_name,
                ApiUsage.runtime_principal_id,
                ApiUsage.status_code,
                ApiUsage.prompt_tokens,
                ApiUsage.completion_tokens,
                ApiUsage.total_tokens,
                ApiUsage.estimated_cost,
                ApiUsage.timestamp,
            )
            .filter(
                ApiUsage.api_key_id == api_key_id,
                ApiUsage.action_type == "model_gateway",
            )
            .order_by(ApiUsage.timestamp.desc())
            .limit(limit)
            .all()
        )
        renames = alias_renames(db, {row.account_id for row in rows}) if rows else []
        return [
            {
                "ai_model_id": str(row.ai_model_id) if row.ai_model_id else None,
                "model_alias": current_alias(renames, row.model_alias, row.ai_model_id),
                "provider_name": row.provider_name,
                "agent_name": row.runtime_principal_name,
                "agent_id": row.runtime_principal_id,
                "status_code": row.status_code,
                "prompt_tokens": int(row.prompt_tokens or 0),
                "completion_tokens": int(row.completion_tokens or 0),
                "total_tokens": int(row.total_tokens or 0),
                "estimated_cost": float(row.estimated_cost or 0.0),
                "timestamp": row.timestamp,
            }
            for row in rows
        ]

    def get_model_call_stats_for_api_keys(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        api_key_ids: Sequence[Union[uuid.UUID, str]],
        recent_start: datetime,
    ) -> Dict[uuid.UUID, tuple[Optional[datetime], int]]:
        """Aggregate last and recent model calls for owned keys in one read.

        Args:
            db: Database session.
            account_id: Authorized account owning the keys.
            api_key_ids: Already selected key IDs; foreign-account IDs are ignored.
            recent_start: Inclusive lower bound for the recent call count.

        Returns:
            Last call timestamp and recent count for each key with model calls.
            Missing keys have no calls. Legacy usage without an account can be
            attributed through its owned key, but explicitly foreign rows cannot.
        """
        if not api_key_ids:
            return {}
        rows = (
            db.query(
                ApiUsage.api_key_id,
                func.max(ApiUsage.timestamp).label("last_call_at"),
                func.count(ApiUsage.id)
                .filter(ApiUsage.timestamp >= recent_start)
                .label("recent_call_count"),
            )
            .join(ApiKey, ApiUsage.api_key_id == ApiKey.id)
            .filter(
                ApiKey.account_id == account_id,
                ApiKey.id.in_(api_key_ids),
                or_(
                    ApiUsage.account_id == account_id,
                    ApiUsage.account_id.is_(None),
                ),
                ApiUsage.action_type == "model_gateway",
            )
            .group_by(ApiUsage.api_key_id)
            .all()
        )
        return {
            row.api_key_id: (row.last_call_at, int(row.recent_call_count or 0))
            for row in rows
        }

    def get_last_model_call_timestamp(
        self, db: Session, api_key_id: str
    ) -> Optional[datetime]:
        """Get the most recent timestamp of a model gateway call by this API key."""
        return (
            db.query(func.max(ApiUsage.timestamp))
            .filter(
                ApiUsage.api_key_id == api_key_id,
                ApiUsage.action_type == "model_gateway",
            )
            .scalar()
        )

    def get_recent_model_calls_count(
        self, db: Session, api_key_id: str, recent_start: datetime
    ) -> int:
        """Get the count of model gateway calls made by this API key since recent_start."""
        return (
            db.query(func.count(ApiUsage.id))
            .filter(
                ApiUsage.api_key_id == api_key_id,
                ApiUsage.action_type == "model_gateway",
                ApiUsage.timestamp >= recent_start,
            )
            .scalar()
            or 0
        )

    def get_accounting_health_counters(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        start: datetime,
    ) -> Dict[str, int]:
        """Return raw counters for the gateway accounting self-check.

        One aggregation query over the account's model-gateway rows since
        ``start`` (replay-validation traffic excluded), using conditional
        sums so the health checks can be computed without extra round-trips.

        Args:
            db: Database session.
            account_id: Owning account id.
            start: Inclusive window start.

        Returns:
            Dict of integer counters:
            - ``total_rows``: all gateway rows in the window.
            - ``success_rows``: rows with ``status_code < 400``.
            - ``streaming_rows``: successful rows whose
              ``meta_data.endpoint_kind`` ends in ``_stream``.
            - ``streaming_rows_with_tokens``: streaming rows with
              ``total_tokens > 0``.
            - ``priceable_rows``: successful rows with ``total_tokens > 0``.
            - ``priced_rows``: priceable rows with a stored cost (or
              subscription-covered, which counts as priced).
            - ``unpriced_source_rows``: rows tagged ``cost_source='unpriced'``.
            - ``usage_source_rows``: successful rows with a ``usage_source``.
            - ``provider_usage_rows``: successful rows with
              ``usage_source='provider'``.
        """
        endpoint_kind = ApiUsage.meta_data["endpoint_kind"].astext
        is_success = ApiUsage.status_code < 400
        is_streaming = and_(is_success, endpoint_kind.like("%\\_stream", escape="\\"))
        is_priceable = and_(is_success, ApiUsage.total_tokens > 0)
        is_priced = or_(
            ApiUsage.estimated_cost.isnot(None),
            ApiUsage.cost_source == "subscription",
        )

        def _count_when(condition: Any) -> Any:
            return func.coalesce(func.sum(case((condition, 1), else_=0)), 0)

        row = (
            db.query(
                func.count(ApiUsage.id).label("total_rows"),
                _count_when(is_success).label("success_rows"),
                _count_when(is_streaming).label("streaming_rows"),
                _count_when(and_(is_streaming, ApiUsage.total_tokens > 0)).label(
                    "streaming_rows_with_tokens"
                ),
                _count_when(is_priceable).label("priceable_rows"),
                _count_when(and_(is_priceable, is_priced)).label("priced_rows"),
                _count_when(ApiUsage.cost_source == "unpriced").label(
                    "unpriced_source_rows"
                ),
                _count_when(and_(is_success, ApiUsage.usage_source.isnot(None))).label(
                    "usage_source_rows"
                ),
                _count_when(
                    and_(is_success, ApiUsage.usage_source == "provider")
                ).label("provider_usage_rows"),
            )
            .filter(
                ApiUsage.action_type == "model_gateway",
                ApiUsage.account_id == account_id,
                exclude_customer_overhead_condition(),
                ApiUsage.timestamp >= start,
            )
            .one_or_none()
        )
        if row is None:
            return {
                "total_rows": 0,
                "success_rows": 0,
                "streaming_rows": 0,
                "streaming_rows_with_tokens": 0,
                "priceable_rows": 0,
                "priced_rows": 0,
                "unpriced_source_rows": 0,
                "usage_source_rows": 0,
                "provider_usage_rows": 0,
            }
        return {
            "total_rows": int(row.total_rows or 0),
            "success_rows": int(row.success_rows or 0),
            "streaming_rows": int(row.streaming_rows or 0),
            "streaming_rows_with_tokens": int(row.streaming_rows_with_tokens or 0),
            "priceable_rows": int(row.priceable_rows or 0),
            "priced_rows": int(row.priced_rows or 0),
            "unpriced_source_rows": int(row.unpriced_source_rows or 0),
            "usage_source_rows": int(row.usage_source_rows or 0),
            "provider_usage_rows": int(row.provider_usage_rows or 0),
        }

    def list_top_sessions_by_cache_write(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        start: datetime,
        end: datetime,
        limit: int = 5,
    ) -> List[Dict[str, Any]]:
        """Return the sessions that wrote the most prompt-cache tokens.

        Used by the weekly digest to bound idle-expiry analysis to a handful
        of sessions instead of walking every transcript.

        Args:
            db: Database session.
            account_id: Owning account id.
            start: Inclusive window start.
            end: Exclusive window end.
            limit: Maximum sessions to return.

        Returns:
            Dicts with ``runtime_session_id``, ``runtime_principal_name``,
            and ``cache_write_tokens``, highest write first.
        """
        window = and_(
            ApiUsage.action_type == "model_gateway",
            ApiUsage.account_id == account_id,
            ApiUsage.runtime_session_id.isnot(None),
            ApiUsage.cache_creation_tokens > 0,
            exclude_customer_overhead_condition(),
            ApiUsage.timestamp >= start,
            ApiUsage.timestamp < end,
        )
        sessions = spend_visibility.report_sessions(account_id, window).subquery()
        rows = (
            db.query(
                ApiUsage.runtime_session_id,
                func.max(ApiUsage.runtime_principal_name).label(
                    "runtime_principal_name"
                ),
                func.coalesce(func.sum(ApiUsage.cache_creation_tokens), 0).label(
                    "cache_write_tokens"
                ),
            )
            .join(sessions, sessions.c.origin == ApiUsage.runtime_session_id)
            .filter(window)
            .group_by(ApiUsage.runtime_session_id)
            .order_by(func.sum(ApiUsage.cache_creation_tokens).desc())
            .limit(limit)
            .all()
        )
        return [
            {
                "runtime_session_id": str(row.runtime_session_id),
                "runtime_principal_name": row.runtime_principal_name,
                "cache_write_tokens": int(row.cache_write_tokens or 0),
            }
            for row in rows
        ]

    def get_subscription_absorbed_cost(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        start: datetime,
        end: datetime,
    ) -> float:
        """Sum API-equivalent cost absorbed by subscriptions in a window.

        Subscription-covered gateway calls are logged with
        ``cost_source='subscription'`` and carry the cost the same call would
        have incurred on pay-per-use API pricing in
        ``meta_data.api_equivalent_cost``. Summing that field measures the
        spend the account's subscriptions absorbed. Replay-validation traffic
        is excluded like the other user-facing aggregations.

        Args:
            db: Database session.
            account_id: Owning account id.
            start: Inclusive window start.
            end: Exclusive window end.

        Returns:
            Total absorbed cost in USD (``0.0`` when none).
        """
        # Single source for the API-equivalent sum (#1401): the summary's
        # jsonb_typeof guard keeps legacy non-numeric values out of the cast.
        return self.get_subscription_usage_summary(
            db, account_id=account_id, start=start, end=end
        )["api_equivalent_cost"]

    def get_subscription_usage_summary(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        start: Optional[datetime],
        end: Optional[datetime],
        runtime_principal_id: Optional[str] = None,
        exclude_retries: bool = False,
        runtime_session_id: Optional[Union[uuid.UUID, str]] = None,
    ) -> Dict[str, Any]:
        """Summarize subscription-covered gateway workload in a window (#1401).

        Subscription rows (``cost_source='subscription'``) record $0 marginal
        spend; the API-equivalent figure in ``meta_data.api_equivalent_cost``
        is a catalog ESTIMATE of what the same calls would cost on
        pay-per-use pricing, not a billed amount. ``coverage_rows`` counts the
        rows that carry that estimate, so callers can report how much of the
        workload the estimate covers.

        Args:
            db: Database session.
            account_id: Owning account id.
            start: Inclusive window start; None leaves it open.
            end: Exclusive window end; None leaves it open.
            runtime_principal_id: Optional managed-agent principal filter.
            exclude_retries: Drop rows marked as retries.
            runtime_session_id: Optional runtime session filter, for the
                per-session estimate (#2592).

        Returns:
            Dict with ``request_count``, ``prompt_tokens``,
            ``completion_tokens``, ``total_tokens``, ``coverage_rows`` and
            ``api_equivalent_cost`` (sum over covered rows).
        """
        # Requests store large documents in meta_data, and PostgreSQL reads and
        # decompresses the whole document again for each expression on it.
        # Appending an empty object returns the document already read; OFFSET 0
        # keeps the planner from copying that expression into each use below.
        # A scalar becomes an array, on which both key lookups give NULL, as
        # they did on the scalar.
        query = select(
            ApiUsage.prompt_tokens,
            ApiUsage.completion_tokens,
            ApiUsage.total_tokens,
            ApiUsage.meta_data.op("||", return_type=JSONB)(
                literal_column("'{}'::jsonb", JSONB)
            ).label("document"),
        ).where(
            gateway_action_condition(),
            ApiUsage.account_id == account_id,
            # Keep the sparse subscription index eligible in prepared plans.
            ApiUsage.cost_source == literal_column("'subscription'"),
        )
        if start is not None:
            query = query.where(ApiUsage.timestamp >= start)
        if end is not None:
            query = query.where(ApiUsage.timestamp < end)
        if runtime_session_id is not None:
            query = query.where(ApiUsage.runtime_session_id == runtime_session_id)
        if runtime_principal_id:
            query = query.where(ApiUsage.runtime_principal_id == runtime_principal_id)
        if exclude_retries:
            query = query.where(
                or_(ApiUsage.is_retry.is_(None), ApiUsage.is_retry.is_(False))
            )
        rows = query.offset(literal_column("0")).subquery()
        equivalent = rows.c.document["api_equivalent_cost"]
        # jsonb_typeof guards the float cast against legacy non-numeric
        # values and treats JSON null as missing.
        is_covered = func.jsonb_typeof(equivalent) == "number"
        row = db.execute(
            select(
                func.count().label("request_count"),
                func.sum(rows.c.prompt_tokens).label("prompt_tokens"),
                func.sum(rows.c.completion_tokens).label("completion_tokens"),
                func.sum(rows.c.total_tokens).label("total_tokens"),
                func.count().filter(is_covered).label("coverage_rows"),
                func.sum(case((is_covered, cast(equivalent.astext, Float)))).label(
                    "api_equivalent_cost"
                ),
            ).where(
                exclude_customer_overhead_condition(
                    rows.c.document.op("->>")(literal_column("'purpose'"))
                )
            )
        ).one()
        return {
            "request_count": int(row.request_count or 0),
            "prompt_tokens": int(row.prompt_tokens or 0),
            "completion_tokens": int(row.completion_tokens or 0),
            "total_tokens": int(row.total_tokens or 0),
            "coverage_rows": int(row.coverage_rows or 0),
            "api_equivalent_cost": float(row.api_equivalent_cost or 0.0),
        }

    def owner_flow_subscription_usage(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        ai_model_id: Union[uuid.UUID, str],
        start: datetime,
        end: datetime,
    ) -> Dict[str, Any]:
        """Sum one subscription model's usage by its owner's flows.

        Rows are those the gateway tagged ``meta_data.subscription_use =
        "owner_flow"``: a hosted flow execution served through the owner
        opt-in. Spend is $0 by the subscription cost model; the
        API-equivalent figure is an estimate.

        Args:
            db: Database session.
            account_id: Owning account id.
            ai_model_id: Subscription model row.
            start: Inclusive window start.
            end: Exclusive window end.

        Returns:
            Dict with ``request_count``, ``total_tokens``, ``execution_count``
            and ``api_equivalent_cost``.
        """
        equivalent = ApiUsage.meta_data["api_equivalent_cost"]
        is_covered = func.jsonb_typeof(equivalent) == "number"
        row = (
            db.query(
                func.count(ApiUsage.id).label("request_count"),
                func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("total_tokens"),
                func.count(func.distinct(ApiUsage.flow_execution_id)).label(
                    "execution_count"
                ),
                func.coalesce(
                    func.sum(
                        case((is_covered, cast(equivalent.astext, Float)), else_=None)
                    ),
                    0.0,
                ).label("api_equivalent_cost"),
            )
            .filter(
                ApiUsage.account_id == account_id,
                ApiUsage.ai_model_id == ai_model_id,
                ApiUsage.meta_data["subscription_use"].astext == "owner_flow",
                ApiUsage.timestamp >= start,
                ApiUsage.timestamp < end,
            )
            .one()
        )
        return {
            "request_count": int(row.request_count or 0),
            "total_tokens": int(row.total_tokens or 0),
            "execution_count": int(row.execution_count or 0),
            "api_equivalent_cost": float(row.api_equivalent_cost or 0.0),
        }

    def list_token_detail_rows(
        self,
        db: Session,
        *,
        account_id: Union[uuid.UUID, str],
        start: datetime,
        limit: int = 2000,
    ) -> List[Any]:
        """Return recent gateway rows whose raw usage carries cache/reasoning detail.

        Used by the accounting health check to compare the retained provider
        payload with the normalized ``cache_read_tokens``,
        ``cache_creation_tokens`` and ``reasoning_tokens`` columns. Bounded
        by ``limit`` (newest first) so the check stays cheap.

        Args:
            db: Database session.
            account_id: Owning account id.
            start: Inclusive window start.
            limit: Maximum rows returned.

        Returns:
            Rows with ``usage_details`` and the three normalized columns.
        """
        usage_details = ApiUsage.meta_data["usage_details"]
        return (
            db.query(
                usage_details.label("usage_details"),
                ApiUsage.cache_read_tokens,
                ApiUsage.cache_creation_tokens,
                ApiUsage.reasoning_tokens,
            )
            .filter(
                ApiUsage.action_type == "model_gateway",
                ApiUsage.account_id == account_id,
                exclude_customer_overhead_condition(),
                ApiUsage.timestamp >= start,
                or_(
                    usage_details.has_key("prompt_tokens_details"),
                    usage_details.has_key("completion_tokens_details"),
                    usage_details.has_key("input_tokens_details"),
                    usage_details.has_key("output_tokens_details"),
                    usage_details.has_key("cache_read_input_tokens"),
                    usage_details.has_key("cache_creation_input_tokens"),
                ),
            )
            .order_by(ApiUsage.timestamp.desc())
            .limit(max(int(limit), 0))
            .all()
        )

    # ------------------------------------------------------------------
    # Imported (observed) usage — spend the gateway cannot see (issue #123)
    # ------------------------------------------------------------------
    #
    # Imported rows use ``action_type='imported_usage'`` so every gateway
    # aggregation above (summaries, budgets, spend caps, accounting health),
    # which filters on ``action_type == 'model_gateway'``, is structurally
    # unable to mix imported spend into gateway-metered spend. Budget-bucket
    # accumulation is deliberately NOT performed for imported rows.

    IMPORTED_USAGE_ACTION_TYPE = "imported_usage"

    #: Unique partial index enforcing per-account fingerprint dedupe in the DB.
    IMPORTED_FINGERPRINT_INDEX = "ix_api_usage_imported_fingerprint_uniq"

    def _imported_fingerprint_exists(
        self, db: Session, *, account_id: str, import_fingerprint: str
    ) -> bool:
        """Return True when the account already has a row with this fingerprint.

        This is a fast-path check only; the authoritative guard is the
        unique partial index ``ix_api_usage_imported_fingerprint_uniq``,
        which closes the check-then-insert race under concurrent imports.
        """
        exists = (
            db.query(ApiUsage.id)
            .filter(
                ApiUsage.account_id == account_id,
                ApiUsage.action_type == self.IMPORTED_USAGE_ACTION_TYPE,
                ApiUsage.meta_data["import_fingerprint"].astext == import_fingerprint,
            )
            .first()
        )
        return exists is not None

    def get_imported_row_by_fingerprint(
        self, db: Session, *, account_id: str, import_fingerprint: str
    ) -> Optional[ApiUsage]:
        """Return the account's imported row with this fingerprint, if any.

        Used by the push-ingest path to flag conflicting replays: the
        stored row's ``meta_data.ingest_content_hash`` is compared with the
        incoming record's payload hash (first write wins either way).
        """
        return (
            db.query(ApiUsage)
            .filter(
                ApiUsage.account_id == account_id,
                ApiUsage.action_type == self.IMPORTED_USAGE_ACTION_TYPE,
                ApiUsage.meta_data["import_fingerprint"].astext == import_fingerprint,
            )
            .first()
        )

    def get_imported_rows_by_fingerprints(
        self,
        db: Session,
        *,
        account_id: str,
        fingerprints: Sequence[str],
    ) -> Dict[str, ApiUsage]:
        """Return imported rows keyed by fingerprint for a batch lookup.

        Used by push-ingest to replace per-record existence SELECTs with one
        ``IN`` query. Missing fingerprints are omitted from the result.
        """
        unique = list(dict.fromkeys(fp for fp in fingerprints if fp))
        if not unique:
            return {}
        rows = (
            db.query(ApiUsage)
            .filter(
                ApiUsage.account_id == account_id,
                ApiUsage.action_type == self.IMPORTED_USAGE_ACTION_TYPE,
                ApiUsage.meta_data["import_fingerprint"].astext.in_(unique),
            )
            .all()
        )
        found: Dict[str, ApiUsage] = {}
        for row in rows:
            fingerprint = (row.meta_data or {}).get("import_fingerprint")
            if isinstance(fingerprint, str):
                found[fingerprint] = row
        return found

    def link_imported_rows_to_flow_execution(
        self,
        db: Session,
        *,
        account_id: Any,
        providers: List[str],
        conversation_id: str,
        flow_id: Any,
        flow_execution_id: Any,
    ) -> int:
        """Attach hook rows of one host CLI session to its flow execution.

        Rows the hook pushed without an execution id (an older CLI, or a
        hook the operator configured by hand) are linked when the runner
        reports the session id at completion. Rows already linked keep
        their execution.

        Args:
            db: Database session (not committed).
            account_id: Owning account id.
            providers: Ingest source labels of the harness.
            conversation_id: CLI session id the runner reported.
            flow_id: Flow of the execution.
            flow_execution_id: Execution to link to.

        Returns:
            Number of rows linked.
        """
        if not conversation_id or not providers:
            return 0
        return (
            db.query(ApiUsage)
            .filter(
                ApiUsage.account_id == account_id,
                ApiUsage.action_type == self.IMPORTED_USAGE_ACTION_TYPE,
                ApiUsage.provider_name.in_(list(providers)),
                ApiUsage.conversation_id == conversation_id,
                ApiUsage.flow_execution_id.is_(None),
            )
            .update(
                {
                    ApiUsage.flow_id: flow_id,
                    ApiUsage.flow_execution_id: flow_execution_id,
                },
                synchronize_session=False,
            )
        )

    def list_imported_rows_for_flow_execution(
        self,
        db: Session,
        *,
        account_id: Any,
        flow_execution_id: Any,
        limit: int = 2000,
    ) -> List[ApiUsage]:
        """Imported (non-gateway) rows linked to one flow execution.

        Args:
            db: Database session.
            account_id: Owning account id.
            flow_execution_id: Execution id.
            limit: Maximum rows returned, oldest first.

        Returns:
            Imported usage rows ordered by timestamp.
        """
        return (
            db.query(ApiUsage)
            .filter(
                ApiUsage.account_id == account_id,
                ApiUsage.flow_execution_id == flow_execution_id,
                ApiUsage.action_type == self.IMPORTED_USAGE_ACTION_TYPE,
            )
            .order_by(ApiUsage.timestamp.asc(), ApiUsage.id.asc())
            .limit(limit)
            .all()
        )

    def log_imported_usage_event(
        self,
        db: Session,
        *,
        account_id: str,
        user_id: Optional[str] = None,
        timestamp: datetime,
        model_alias: Optional[str],
        source: str,
        prompt_tokens: Optional[int] = None,
        completion_tokens: Optional[int] = None,
        total_tokens: Optional[int] = None,
        cache_read_tokens: Optional[int] = None,
        cache_creation_tokens: Optional[int] = None,
        cost_usd: Optional[float] = None,
        cost_source: Optional[str] = None,
        cost_basis: Optional[str] = None,
        conversation_id: Optional[str] = None,
        parent_conversation_id: Optional[str] = None,
        message_count: Optional[int] = None,
        tool_call_count: Optional[int] = None,
        runtime_principal_type: Optional[str] = None,
        runtime_principal_id: Optional[str] = None,
        runtime_principal_name: Optional[str] = None,
        runtime_session_id: Optional[Any] = None,
        flow_id: Optional[Any] = None,
        flow_execution_id: Optional[Any] = None,
        import_fingerprint: Optional[str] = None,
        meta_data: Optional[Dict[str, Any]] = None,
        endpoint: Optional[str] = None,
        skip_fingerprint_lookup: bool = False,
        commit: bool = True,
    ) -> Optional[ApiUsage]:
        """Record one imported usage event in the cost ledger.

        Args:
            db: Database session.
            account_id: Owning account id.
            user_id: Importing user's id, for audit.
            timestamp: When the usage occurred at the source vendor.
            model_alias: Source-reported model name (e.g. ``composer``);
                NULL for lifecycle events pushed without one.
            source: Origin label (e.g. ``cursor``); stored in
                ``meta_data.import_source``.
            prompt_tokens: Input tokens reported by the source.
            completion_tokens: Output tokens reported by the source.
            total_tokens: Total tokens; derived from prompt+completion when
                absent.
            cache_read_tokens: Cache-read tokens reported by the source.
            cache_creation_tokens: Cache-write tokens reported by the source.
            cost_usd: Amount stored in ``estimated_cost``: the source
                vendor's charge, or a catalog estimate for hook-derived
                records that carry tokens but no billed amount.
            cost_source: Provenance of ``cost_usd``. Defaults to
                ``imported`` when an amount is present (the vendor charged
                it); usage ingest passes the pricing service's source
                (``catalog``) for estimated amounts.
            cost_basis: ``estimated`` or ``reconciled``; reconciled rows
                supersede estimated rows with the same (account, source,
                conversation_id) in imported-cost sums. NULL rows never
                participate in supersession.
            conversation_id: Source-side conversation the record belongs to.
            parent_conversation_id: Conversation it was spawned from, for
                worker->parent rollup.
            message_count: Conversation message count (growth tripwire).
            tool_call_count: Conversation tool-call count (growth tripwire).
            runtime_principal_type: Managed-agent principal type attribution.
            runtime_principal_id: Managed-agent principal id attribution.
            runtime_principal_name: Managed-agent display name attribution.
            runtime_session_id: Runtime session the record's conversation
                was registered as, so the row shows up in that session's
                usage like gateway rows do.
            flow_id: Flow the usage belongs to, for host-exec flow runs.
            flow_execution_id: Flow execution the usage belongs to. Set only
                after the caller verified the execution is a host-exec run of
                this account.
            import_fingerprint: Stable dedupe key; when a row with the same
                fingerprint already exists for the account, the event is
                skipped and ``None`` is returned (re-importing the same CSV
                must not double-count spend). Enforced by the unique partial
                index ``ix_api_usage_imported_fingerprint_uniq``, so two
                concurrent imports of the same event cannot both land.
            meta_data: Extra keys merged into the stored ``meta_data``.
            endpoint: Ledger endpoint label. Defaults to
                ``/usage/import/{source}`` (CSV/JSON import). Push-ingest
                passes ``/usage/ingest/{source}``.
            skip_fingerprint_lookup: When True, skip the fast-path SELECT
                (the caller already bulk-loaded existing fingerprints). The
                unique index remains the concurrent-insert guard.
            commit: When False, flush only so callers can batch commits.

        Returns:
            The created row, or ``None`` when skipped as a duplicate.
        """
        if (
            import_fingerprint
            and not skip_fingerprint_lookup
            and self._imported_fingerprint_exists(
                db, account_id=account_id, import_fingerprint=import_fingerprint
            )
        ):
            return None

        if total_tokens is None and (
            prompt_tokens is not None or completion_tokens is not None
        ):
            total_tokens = (prompt_tokens or 0) + (completion_tokens or 0)

        merged_meta: Dict[str, Any] = dict(meta_data or {})
        merged_meta["import_source"] = source
        if import_fingerprint:
            merged_meta["import_fingerprint"] = import_fingerprint

        db_obj = ApiUsage(
            user_id=user_id,
            account_id=account_id,
            endpoint=endpoint or f"/usage/import/{source}",
            method="POST",
            status_code=200,
            duration=0.0,
            action_type=self.IMPORTED_USAGE_ACTION_TYPE,
            model_alias=model_alias,
            provider_name=source,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_creation_tokens,
            estimated_cost=cost_usd,
            currency="USD" if cost_usd is not None else None,
            cost_source=(cost_source or ("imported" if cost_usd is not None else None)),
            cost_basis=cost_basis,
            conversation_id=conversation_id,
            parent_conversation_id=parent_conversation_id,
            message_count=message_count,
            tool_call_count=tool_call_count,
            usage_source="imported",
            runtime_principal_type=runtime_principal_type,
            runtime_principal_id=runtime_principal_id,
            runtime_principal_name=runtime_principal_name,
            runtime_session_id=runtime_session_id,
            flow_id=flow_id,
            flow_execution_id=flow_execution_id,
            meta_data=merged_meta,
            timestamp=timestamp,
        )
        # Insert inside a savepoint so a unique-index violation (a concurrent
        # import of the same event committed between the fast-path check and
        # this insert) skips just this row and leaves the batch usable.
        try:
            with db.begin_nested():
                db.add(db_obj)
                db.flush()
        except IntegrityError as exc:
            if self.IMPORTED_FINGERPRINT_INDEX not in str(exc.orig):
                raise
            return None
        if commit:
            db.commit()
            db.refresh(db_obj)
        return db_obj

    def priced_import_bases(
        self,
        db: Session,
        *,
        account_id: str,
        source: str,
        conversation_ids: set[str],
    ) -> set[tuple[str, str]]:
        """Return ``(conversation_id, cost_basis)`` pairs already priced.

        A billing export and a hook describe the same conversation twice. The
        caller counts whichever arrived first.
        """
        if not conversation_ids:
            return set()
        rows = db.execute(
            select(ApiUsage.conversation_id, ApiUsage.cost_basis)
            .where(
                ApiUsage.account_id == account_id,
                ApiUsage.action_type == self.IMPORTED_USAGE_ACTION_TYPE,
                ApiUsage.provider_name == source,
                ApiUsage.conversation_id.in_(conversation_ids),
                ApiUsage.cost_basis.is_not(None),
                ApiUsage.estimated_cost > 0,
            )
            .distinct()
        )
        return {(row.conversation_id, row.cost_basis) for row in rows}

    def pushed_usage_days(
        self,
        db: Session,
        *,
        account_id: str,
        source: str,
        runtime_principal_id: str,
        start: datetime,
        end: datetime,
    ) -> set[date]:
        """Return the UTC days on which a hook priced this agent's usage.

        Pushed records carry a ``cost_basis``; file imports do not. Whole days
        are returned because a hook stamps a call when it reports it, so its
        time never equals the one in a billing export.

        Args:
            db: Database session.
            account_id: Owning account id.
            source: Usage source, such as ``cursor``.
            runtime_principal_id: Agent the usage belongs to.
            start: Earliest imported event, naive UTC.
            end: Latest imported event, naive UTC.

        Returns:
            The covered days between the days of ``start`` and ``end``.
        """
        day = func.date(ApiUsage.timestamp)
        return set(
            db.scalars(
                select(day)
                .where(
                    ApiUsage.account_id == account_id,
                    ApiUsage.action_type == self.IMPORTED_USAGE_ACTION_TYPE,
                    ApiUsage.provider_name == source,
                    ApiUsage.runtime_principal_id == runtime_principal_id,
                    ApiUsage.cost_basis.is_not(None),
                    ApiUsage.estimated_cost > 0,
                    ApiUsage.timestamp >= datetime.combine(start.date(), time.min),
                    ApiUsage.timestamp
                    < datetime.combine(end.date() + timedelta(days=1), time.min),
                )
                .distinct()
            )
        )

    def _imported_cost_sum(
        self, *, account_id: str, start_date: datetime, end_date: datetime
    ):
        """SUM of imported cost with reconciled-over-estimated precedence.

        A ``cost_basis='reconciled'`` row (billing export) supersedes ALL
        ``cost_basis='estimated'`` rows (hook/transcript-derived) with the
        same (account, provider_name, conversation_id) **in the queried
        window**: superseded rows contribute $0, so the two bases are never
        summed for one scope. The reconciliation key set is bounded to
        ``start_date <= timestamp < end_date`` so a reconciled row outside
        the window cannot zero in-window estimates while contributing $0
        itself. Rows without a conversation_id or with a NULL cost_basis
        (legacy/CSV imports) never participate.
        """
        reconciled = aliased(ApiUsage)
        superseded = and_(
            ApiUsage.cost_basis == "estimated",
            ApiUsage.conversation_id.isnot(None),
            # Build the reconciliation key set once per account/window. A
            # correlated EXISTS probes the same conversation for every event
            # (quadratic work for long conversations with no reconciliation).
            tuple_(ApiUsage.provider_name, ApiUsage.conversation_id).in_(
                select(reconciled.provider_name, reconciled.conversation_id).where(
                    reconciled.account_id == account_id,
                    reconciled.action_type == self.IMPORTED_USAGE_ACTION_TYPE,
                    reconciled.cost_basis == "reconciled",
                    reconciled.provider_name.isnot(None),
                    reconciled.conversation_id.isnot(None),
                    reconciled.timestamp >= start_date,
                    reconciled.timestamp < end_date,
                )
            ),
        )
        return func.coalesce(
            func.sum(
                case(
                    (superseded, 0.0),
                    else_=func.coalesce(ApiUsage.estimated_cost, 0.0),
                )
            ),
            0.0,
        )

    def has_imported_usage(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        runtime_principal_id: Optional[str] = None,
    ) -> bool:
        """Probe for an imported event without calculating reconciled costs."""
        query = db.query(literal_column("1")).filter(
            ApiUsage.action_type == self.IMPORTED_USAGE_ACTION_TYPE,
            ApiUsage.account_id == account_id,
            ApiUsage.timestamp >= start_date,
            ApiUsage.timestamp < end_date,
        )
        if runtime_principal_id:
            query = query.filter(ApiUsage.runtime_principal_id == runtime_principal_id)
        return query.first() is not None

    def get_imported_usage_summary(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        runtime_principal_id: Optional[str] = None,
        source: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Aggregate imported usage totals for an account in a window.

        ``imported_cost`` applies reconciled-over-estimated precedence (see
        :meth:`_imported_cost_sum`); event/token totals count all rows.
        Supersession is bounded to this same window.

        Args:
            db: Database session.
            account_id: Account whose imported usage is aggregated.
            start_date: Inclusive lower bound on event timestamp.
            end_date: Exclusive upper bound on event timestamp.
            runtime_principal_id: Restrict to one managed-agent principal.
            source: Restrict to one import source label (e.g. ``cursor``).

        Returns:
            Dict with ``event_count``, ``total_tokens``, ``imported_cost``.
        """
        query = db.query(
            func.count(ApiUsage.id).label("event_count"),
            func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("total_tokens"),
            self._imported_cost_sum(
                account_id=account_id, start_date=start_date, end_date=end_date
            ).label("imported_cost"),
        ).filter(
            ApiUsage.action_type == self.IMPORTED_USAGE_ACTION_TYPE,
            ApiUsage.account_id == account_id,
            ApiUsage.timestamp >= start_date,
            ApiUsage.timestamp < end_date,
        )
        if runtime_principal_id:
            query = query.filter(ApiUsage.runtime_principal_id == runtime_principal_id)
        if source:
            query = query.filter(ApiUsage.meta_data["import_source"].astext == source)
        row = query.one()
        return {
            "event_count": int(row.event_count or 0),
            "total_tokens": int(row.total_tokens or 0),
            "imported_cost": float(row.imported_cost or 0.0),
        }

    def get_imported_usage_by_model(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        runtime_principal_id: Optional[str] = None,
        source: Optional[str] = None,
        limit: Optional[int] = 20,
    ) -> List[Dict[str, Any]]:
        """Group imported usage by source-reported model.

        ``imported_cost`` applies reconciled-over-estimated precedence (see
        :meth:`_imported_cost_sum`); event/token totals count all rows.
        Supersession is bounded to this same window.

        Args:
            db: Database session.
            account_id: Account whose imported usage is aggregated.
            start_date: Inclusive lower bound on event timestamp.
            end_date: Exclusive upper bound on event timestamp.
            runtime_principal_id: Restrict to one managed-agent principal.
            source: Restrict to one import source label.
            limit: Maximum grouped rows, ordered by event count descending.

        Returns:
            One dict per (model, source) group with counts, tokens, cost.
        """
        import_source = ApiUsage.meta_data["import_source"].astext
        alias = usage_alias(db, account_id)
        query = db.query(
            alias.label("model_alias"),
            import_source.label("source"),
            func.count(ApiUsage.id).label("request_count"),
            func.coalesce(func.sum(ApiUsage.total_tokens), 0).label("total_tokens"),
            self._imported_cost_sum(
                account_id=account_id, start_date=start_date, end_date=end_date
            ).label("imported_cost"),
            func.max(ApiUsage.timestamp).label("last_event_at"),
        ).filter(
            ApiUsage.action_type == self.IMPORTED_USAGE_ACTION_TYPE,
            ApiUsage.account_id == account_id,
            ApiUsage.timestamp >= start_date,
            ApiUsage.timestamp < end_date,
        )
        if runtime_principal_id:
            query = query.filter(ApiUsage.runtime_principal_id == runtime_principal_id)
        if source:
            query = query.filter(import_source == source)
        query = query.group_by(alias, import_source).order_by(
            func.count(ApiUsage.id).desc()
        )
        if limit is not None:
            query = query.limit(limit)
        return [
            {
                "model_alias": row.model_alias,
                "source": row.source,
                "request_count": int(row.request_count or 0),
                "total_tokens": int(row.total_tokens or 0),
                "imported_cost": float(row.imported_cost or 0.0),
                "last_event_at": row.last_event_at,
            }
            for row in query.all()
        ]

    def _hidden_imported_conversations(
        self,
        account_id: str,
        session_scope: ModelSessionScope,
        window: ColumnElement[bool],
    ) -> Select[Any]:
        """Find source keys that would identify work outside the reader's scope.

        A legacy receipt can lack the session foreign key while sharing the
        same conversation as a linked receipt. Either receipt, or a child
        naming its parent, can fall in a different window or principal filter.
        Push ingest also maps (source, conversation) directly to a session.
        """
        source = func.coalesce(ApiUsage.meta_data["import_source"].astext, "")
        # Bound the keys, never the evidence. A parent may only occur as a
        # reference in this window. Repeated references must not multiply rows.
        current = (
            select(
                source.label("source"),
                ApiUsage.conversation_id,
                ApiUsage.parent_conversation_id,
            )
            .where(window)
            .cte()
        )
        candidates = (
            select(current.c.source, current.c.conversation_id)
            .union(
                select(current.c.source, current.c.parent_conversation_id).where(
                    current.c.parent_conversation_id.is_not(None)
                )
            )
            .cte()
        )
        matches = and_(
            ApiUsage.account_id == account_id,
            ApiUsage.action_type == self.IMPORTED_USAGE_ACTION_TYPE,
            ApiUsage.conversation_id.is_not(None),
            tuple_(source, ApiUsage.conversation_id).in_(select(candidates)),
        )
        session = RuntimeSession
        sources = (
            select(session.id, session.session_source_type, session.session_source_id)
            .where(
                session.account_id == account_id,
                tuple_(session.session_source_type, session.session_source_id).in_(
                    select(candidates)
                ),
            )
            .cte()
        )
        # A source match need not have a receipt FK. Resolve the union once,
        # including all ancestors, and use it for both kinds of link.
        selected = _usage_session_ids(matches).union(select(sources.c.id)).cte()
        session_ids = select(selected.c.runtime_session_id)
        ordinary = spend_visibility.ordinary_sessions(
            account_id, session_ids, scope_history=True
        )
        visible = session_ids.where(
            selected.c.runtime_session_id.in_(ordinary),
            session_scope._session_condition(
                account_id, selected.c.runtime_session_id, session_ids
            ),
        ).cte()
        visible_ids = select(visible.c.runtime_session_id)
        # Keep the direct half of ordinary_usage and legacy execution checks
        # on each receipt. A dangling reference can yield SQL NULL.
        hidden = select(
            source.label("source"), ApiUsage.conversation_id.label("conversation")
        ).where(
            matches,
            and_(
                spend_visibility._direct(account_id, ApiUsage),
                session_scope._execution_condition(account_id),
                or_(
                    ApiUsage.runtime_session_id.is_(None),
                    ApiUsage.runtime_session_id.in_(visible_ids),
                ),
            ).is_not(true()),
        )
        keys = hidden.union(
            select(sources.c.session_source_type, sources.c.session_source_id).where(
                sources.c.id.not_in(visible_ids)
            )
        ).cte()
        return select(keys.c.source, keys.c.conversation)

    def get_imported_usage_by_conversation(
        self,
        db: Session,
        *,
        account_id: str,
        start_date: datetime,
        end_date: datetime,
        runtime_principal_id: Optional[str] = None,
        source: Optional[str] = None,
        limit: Optional[int] = 200,
        session_scope: ModelSessionScope | None = None,
    ) -> List[Dict[str, Any]]:
        """Group imported usage by source-side conversation for thread rollup.

        Powers the console's per-conversation rollup: rows sharing a
        ``conversation_id`` collapse to one entry, and the caller nests
        entries whose ``parent_conversation_id`` matches another entry
        (subagent workers billed on separate conversations under their
        parent thread).

        Honesty contract (design-partner rail):
          * ``estimated_cost`` sums ONLY ``cost_basis='estimated'`` rows and
            ``reconciled_cost`` sums ONLY ``cost_basis='reconciled'`` rows.
            The two bases are never combined into one number here; display
            layers must keep them separate too. No supersession is applied:
            both bases are surfaced side by side per conversation.
          * A sum with no contributing rows is ``None`` ("not reported"),
            never coerced to 0/0.0. Same for ``total_tokens``.
          * Rows with a NULL ``cost_basis`` cannot occur with a
            conversation_id today (only push-ingest writes conversation ids
            and it always sets a basis); defensively, such cost would be
            excluded from both sums rather than silently classified.

        Rows without a ``conversation_id`` (CSV/JSON batch imports) are not
        part of any conversation and are excluded.

        Args:
            db: Database session.
            account_id: Account whose imported usage is aggregated.
            start_date: Inclusive lower bound on event timestamp.
            end_date: Exclusive upper bound on event timestamp.
            runtime_principal_id: Restrict to one managed-agent principal.
            source: Restrict to one import source label.
            limit: Maximum grouped rows, newest activity first.
            session_scope: Access to linked work, including parent conversations.

        Returns:
            One dict per (conversation_id, source) group, ordered by last
            event descending. ``parent_conversation_id`` is the group's
            maximum non-null value (records of one conversation are expected
            to agree on their parent; MAX is a deterministic tie-break).
        """
        import_source = ApiUsage.meta_data["import_source"].astext
        window = and_(
            ApiUsage.action_type == self.IMPORTED_USAGE_ACTION_TYPE,
            ApiUsage.account_id == account_id,
            ApiUsage.conversation_id.is_not(None),
            ApiUsage.timestamp >= start_date,
            ApiUsage.timestamp < end_date,
        )
        if runtime_principal_id:
            window = and_(window, ApiUsage.runtime_principal_id == runtime_principal_id)
        if source:
            window = and_(window, import_source == source)
        parent: SQLColumnExpression[str | None] = ApiUsage.parent_conversation_id
        if session_scope is None:
            visible = _cost_visibility(account_id, [window], None)
        else:
            hidden = self._hidden_imported_conversations(
                account_id, session_scope, window
            )
            source_key = func.coalesce(import_source, "")
            visible = tuple_(source_key, ApiUsage.conversation_id).not_in(hidden)
            parent = case((tuple_(source_key, parent).in_(hidden), None), else_=parent)
        estimated_sum = func.sum(
            case(
                (ApiUsage.cost_basis == "estimated", ApiUsage.estimated_cost),
                else_=None,
            )
        )
        reconciled_sum = func.sum(
            case(
                (ApiUsage.cost_basis == "reconciled", ApiUsage.estimated_cost),
                else_=None,
            )
        )
        query = db.query(
            ApiUsage.conversation_id,
            func.max(parent).label("parent_conversation_id"),
            import_source.label("source"),
            # One conversation is one runtime session (push ingest links
            # every row to it) attributed to one managed agent; MAX picks the
            # value deterministically if old rows predate the link.
            func.max(cast(ApiUsage.runtime_session_id, String)).label(
                "runtime_session_id"
            ),
            func.max(ApiUsage.runtime_principal_type).label("runtime_principal_type"),
            func.max(ApiUsage.runtime_principal_id).label("runtime_principal_id"),
            func.max(ApiUsage.runtime_principal_name).label("runtime_principal_name"),
            func.max(ApiUsage.model_alias).label("model"),
            func.min(ApiUsage.timestamp).label("first_event_at"),
            func.count(ApiUsage.id).label("event_count"),
            # No COALESCE on purpose: NULL means "not reported", not zero.
            func.sum(ApiUsage.total_tokens).label("total_tokens"),
            estimated_sum.label("estimated_cost"),
            reconciled_sum.label("reconciled_cost"),
            func.max(ApiUsage.timestamp).label("last_event_at"),
        ).filter(window, visible)
        query = query.group_by(ApiUsage.conversation_id, import_source).order_by(
            func.max(ApiUsage.timestamp).desc()
        )
        if limit is not None:
            query = query.limit(limit)
        rows = query.all()
        session_ids = {row.runtime_session_id for row in rows if row.runtime_session_id}
        titles: Dict[str, Optional[str]] = {}
        if session_ids:
            titles = {
                str(session_id): title
                for session_id, title in db.query(
                    models.RuntimeSession.id, models.RuntimeSession.title
                ).filter(
                    models.RuntimeSession.account_id == account_id,
                    models.RuntimeSession.id.in_(session_ids),
                )
            }
        principals = {
            (row.runtime_principal_type, row.runtime_principal_id)
            for row in rows
            if row.runtime_principal_type and row.runtime_principal_id
        }
        agent_ids: Dict[tuple, str] = {}
        if principals:
            agent_ids = {
                (agent.session_source_type, agent.session_source_id): str(agent.id)
                for agent in db.query(
                    models.ManagedAgent.id,
                    models.ManagedAgent.session_source_type,
                    models.ManagedAgent.session_source_id,
                ).filter(
                    models.ManagedAgent.account_id == account_id,
                    models.ManagedAgent.session_source_id.in_(
                        {principal_id for _, principal_id in principals}
                    ),
                )
            }
        return [
            {
                "conversation_id": row.conversation_id,
                "session_id": row.conversation_id,
                "runtime_session_id": row.runtime_session_id,
                "session_title": (
                    titles.get(row.runtime_session_id)
                    if row.runtime_session_id
                    else None
                )
                or imported_session_title(
                    source=row.source,
                    model=row.model,
                    agent_name=row.runtime_principal_name,
                    started_at=row.first_event_at,
                ),
                "session_title_generated": not (
                    row.runtime_session_id and titles.get(row.runtime_session_id)
                ),
                "agent_id": agent_ids.get(
                    (row.runtime_principal_type, row.runtime_principal_id)
                ),
                "agent_name": row.runtime_principal_name,
                "model": row.model,
                "first_event_at": row.first_event_at,
                "parent_conversation_id": row.parent_conversation_id,
                "source": row.source,
                "event_count": int(row.event_count or 0),
                "total_tokens": (
                    int(row.total_tokens) if row.total_tokens is not None else None
                ),
                "estimated_cost": (
                    float(row.estimated_cost)
                    if row.estimated_cost is not None
                    else None
                ),
                "reconciled_cost": (
                    float(row.reconciled_cost)
                    if row.reconciled_cost is not None
                    else None
                ),
                "last_event_at": row.last_event_at,
            }
            for row in rows
        ]


def imported_session_title(
    *,
    source: Optional[str],
    model: Optional[str],
    agent_name: Optional[str],
    started_at: Optional[datetime],
) -> str:
    """A deterministic title for an imported session that carried none.

    Built only from what the import stored (source, model, agent and start
    time), so two sessions can be told apart without any model call. The
    opt-in AI title path still runs for untitled sessions on the Sessions
    page, because this fallback is computed at read time and never stored.

    Args:
        source: Import source label, for example ``claude_code``.
        model: Model the session's first rows named, if any.
        agent_name: Managed agent the rows were attributed to.
        started_at: Timestamp of the session's first imported row (UTC).

    Returns:
        For example ``Claude Code session on claude-sonnet-4, Nov 7 14:05 UTC``.
    """
    label = (source or agent_name or "Imported").replace("_", " ").replace("-", " ")
    label = " ".join(
        word if word[:1].isupper() else word.capitalize() for word in label.split()
    )
    parts = [f"{label} session"]
    if model:
        parts.append(f"on {model}")
    title = " ".join(parts)
    if started_at is not None:
        title += f", {started_at:%b} {started_at.day} {started_at:%H:%M} UTC"
    return title[:255]


crud_api_usage = CRUDApiUsage(ApiUsage)
