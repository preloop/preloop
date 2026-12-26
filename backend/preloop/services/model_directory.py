"""Public, scoped model directory. Only projected values leave the server."""

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import hashlib
import json
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.api_usage import zero_cost
from preloop.schemas.ai_model import AIModelAliasFailure
from preloop.schemas.ai_model_pricing import AIModelPricingResponse
from preloop.schemas.resource_share import SharedResourceRead
from preloop.services.ai_model_pricing import provider_label
from preloop.services.local_model_pricing import uses_local_inference
from preloop.services.model_pricing import _get_configured_pricing
from preloop.services.model_runtime_resolver import effective_gateway_alias


# Sort columns whose values come from the measured window.
USAGE_SORTS = frozenset(
    {
        "health",
        "tokens",
        "cost",
        "requests",
        "sessions",
        "last_request",
        "failures",
    }
)


class DirectoryRow(BaseModel):
    """One visible registration or one closed connection group."""

    id: str
    name: str
    provider: str
    provider_id: str = ""
    connection: str
    ownership: str
    kind: str = "llm"
    identifier: str = ""
    alias: str | None = None
    default: bool = False
    health: str = "Pending"
    price: str = "none"
    quote: bool = False
    # How the connection is reached, never its address: tells apart two
    # connections of one provider without exposing a masked endpoint.
    route: str = ""
    configured: int = 0
    credentials: str = "Missing"
    models: int = 1
    failures: int = 0
    # On a model: this period's requests that had no price. On a connection:
    # its models without a price.
    unpriced: int = 0
    # Whether the model has no price now, so its next request costs nothing in
    # spend and budgets. The one meaning of "without a price" on Models.
    needs_price: bool = False
    requests: int | None = None
    tokens: int | None = None
    cost: float | None = None
    # The priced part of a cost that is not fully known. Never the total.
    known_cost: float | None = None
    # Why the cost is zero although there were requests: a subscription covered
    # them, or there were too many to check. None: a real zero, or not zero.
    zero_cost: Literal["covered", "unclear"] | None = None
    cost_withheld: bool = False
    last_request: datetime | None = None
    last_failure: datetime | None = None
    alias_failures: list[AIModelAliasFailure] = Field(default_factory=list)
    verified: datetime | None = None
    sessions: int | None = None
    rotatable: bool = False
    reusable: bool = False


class DirectoryPage(BaseModel):
    """One stable page, without count work on the client."""

    items: list[DirectoryRow]
    period_start: datetime
    period_end: datetime
    next_cursor: str | None
    usage_available: bool
    cost_withheld: bool


class DirectoryCount(BaseModel):
    """Independent facets and totals for the selected window."""

    matched: int
    total: int
    unpriced: int
    # Models that have a price now but had requests without one in this period,
    # such as after an alias was renamed. Spend counts these. None: withheld.
    unpriced_use: int | None = None
    health: dict[str, int]
    providers: list[str]
    requests: int | None
    tokens: int | None
    cost: float | None
    known_cost: float | None = None
    prior_cost: float | None
    zero_cost: Literal["covered", "unclear"] | None = None
    cost_withheld: bool


def can_view_directory_cost(db: Session, user: models.User) -> bool:
    """Check both grants for spend aggregated across the whole account."""
    from preloop.plugins.account_hooks import AuthorizationContext, authorize
    from preloop.services.member_scope import own_work_user_id
    from preloop.utils.permissions import user_holds_permission

    context = AuthorizationContext(account_id=user.account_id, db=db, user=user)
    return (
        user.is_active
        and user_holds_permission(db, user, "view_cost")
        and authorize(context, "view_cost").allowed
        and own_work_user_id(db, user) is None
    )


def _digest(*parts: Any) -> str:
    """Bind opaque continuations to a visible predicate without embedding endpoints."""
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()[:32]


def is_zero_cost(usage: dict[str, Any]) -> bool:
    """Match a total of exactly zero over at least one request."""
    return (
        bool(usage.get("request_count"))
        and not usage.get("unpriced_request_count")
        and usage.get("estimated_cost") == 0
    )


def _price_source(model: models.AIModel, rate: AIModelPricingResponse) -> str:
    """Tell a price somebody set on the model from the zero of a local model."""
    if (
        rate.source == "model_config"
        and _get_configured_pricing(model) is None
        and uses_local_inference(model)
    ):
        return "local"
    return rate.source


def registration(
    model: models.AIModel,
    *,
    default_kinds: set[str],
    rate: AIModelPricingResponse,
    usage: dict[str, Any] | None,
    sessions: int | None,
    covered: bool | None = False,
) -> DirectoryRow:
    """Describe routing and observed usage without exposing a credential or URL.

    ``covered`` answers for a zero cost only: whether a subscription paid, or
    None when that could not be checked for every request.
    """
    owned = model.account_id is not None
    ownership = "Account" if owned else "Built-in"
    provider = provider_label(model.provider_name)
    if provider == "this endpoint":
        provider = "Custom endpoint"
    status = model.credentials_status if owned else None
    configured = owned and bool(model.credentials_secret_id)
    credentials = (
        "Managed"
        if not owned
        else "Repair"
        if status == "error"
        else "Stored"
        if configured
        else "Ambient"
        if model.credential_type == "ambient_provider"
        else "Missing"
    )
    facts = usage or {}
    failures = facts.get("failed_request_count", 0)
    requests = facts.get("request_count", 0)
    verified = facts.get("last_success_at")
    last_failure = facts.get("last_failure_at")
    # A model that answered after its last failure works now. How many requests
    # failed in the window is its own figure and stays on the row.
    failing = last_failure is not None and (verified is None or last_failure > verified)
    health = (
        "Failing"
        if failing or status == "error"
        else "Healthy"
        if verified
        else "Pending"
    )
    return DirectoryRow(
        id=str(model.id),
        name=model.name,
        provider=provider,
        provider_id=model.provider_name,
        connection=_digest(
            model.account_id,
            model.provider_name,
            model.api_endpoint,
            model.runner_id,
            (model.meta_data or {}).get("provider_runtime"),
            ownership,
        ),
        ownership=ownership,
        kind=model.model_kind or "llm",
        alias=effective_gateway_alias(model),
        identifier=model.model_identifier,
        default=bool(model.is_default)
        and (owned or model.model_kind not in default_kinds),
        health=health,
        failures=failures,
        price=_price_source(model, rate),
        needs_price=rate.source == "none",
        quote=owned and rate.fetch_supported,
        route="Through a runner"
        if model.runner_id
        else "Custom address"
        if model.api_endpoint
        else "Provider address",
        configured=int(configured),
        credentials=credentials,
        rotatable=configured
        and model.credential_type == "api_key"
        and model.provider_name != "bedrock",
        reusable=model.provider_name not in {"bedrock", "azure"}
        and configured
        and status == "active"
        and model.credential_type == "api_key",
        unpriced=facts.get("unpriced_request_count", 0),
        requests=requests if usage is not None else None,
        tokens=facts.get("total_tokens", 0) if usage is not None else None,
        cost=facts.get("estimated_cost", 0)
        if usage is not None
        and not facts.get("unpriced_request_count")
        and (requests or rate.source != "none")
        else None,
        known_cost=facts.get("priced_cost", 0) if usage is not None else None,
        zero_cost=zero_cost(covered) if is_zero_cost(facts) else None,
        last_request=facts.get("last_request_at"),
        last_failure=facts.get("last_failure_at"),
        verified=verified,
        sessions=sessions,
    )


def acknowledged(
    failures: Sequence[AIModelAliasFailure],
    dismissals: Mapping[str, models.AttentionDismissal],
) -> bool:
    """Tell whether somebody already answered every failure of a model.

    The rule of the Inbox and of the model page: a dismissal holds for an alias
    until it fails again after the failure the dismissal was made for.

    Args:
        failures: The aliases of one model that failed in the period.
        dismissals: The account's dismissals in force, by item id.

    Returns:
        True when no alias has a failure newer than its dismissal.
    """

    def answered(group: AIModelAliasFailure) -> bool:
        found = dismissals.get(f"model:{group.alias}")
        if found is None:
            return False
        if found.fingerprint == "*":
            return True
        try:
            until = datetime.fromisoformat(found.fingerprint.removeprefix("last:"))
        except ValueError:
            return False
        return _aware(group.last_failure_at) <= _aware(until)

    return bool(failures) and all(answered(group) for group in failures)


def _aware(value: datetime) -> datetime:
    """Stored times are naive UTC; a fingerprint can carry an offset."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def shared_registration(row: SharedResourceRead) -> DirectoryRow:
    """Keep the recipient's read-only projection separate from local connections."""
    provider = provider_label(row.provider)
    return DirectoryRow(
        id=str(row.id),
        name=row.name,
        provider=provider,
        ownership="Shared",
        identifier=row.identifier or "",
        credentials="Managed",
        health="Unknown",
        connection=_digest("shared", row.id),
        price="shared" if row.price else "none",
        needs_price=not row.price,
    )


def _groups(rows: list[DirectoryRow]) -> list[DirectoryRow]:
    """Group by provider and routing context, never by one representative key."""
    groups: dict[str, list[DirectoryRow]] = defaultdict(list)
    for row in rows:
        groups[row.connection].append(row)
    result = []
    for key, members in groups.items():
        first = members[0]
        states = {m.health for m in members}
        credentials = {m.credentials for m in members}
        result.append(
            DirectoryRow(
                id=key,
                connection=key,
                provider=first.provider,
                name=first.provider,
                models=len(members),
                ownership=first.ownership,
                cost_withheld=any(m.cost_withheld for m in members),
                health=next(
                    s
                    for s in (
                        "Failing",
                        "Acknowledged",
                        "Pending",
                        "Unknown",
                        "Healthy",
                    )
                    if s in states
                ),
                credentials=first.credentials if len(credentials) == 1 else "Mixed",
                configured=sum(m.configured for m in members),
                failures=sum(m.health == "Failing" for m in members),
                quote=any(m.quote for m in members),
                price=first.price if len({m.price for m in members}) == 1 else "mixed",
                route=first.route,
                needs_price=any(m.needs_price for m in members),
                unpriced=sum(m.needs_price for m in members),
                verified=max((m.verified for m in members if m.verified), default=None),
                last_failure=max(
                    (m.last_failure for m in members if m.last_failure), default=None
                ),
            )
        )
    return result


def directory(
    rows: list[DirectoryRow],
    *,
    group: bool,
    q: str,
    provider: str,
    connection: str,
    health: str,
    credential: str,
    gateway: str,
    reusable: bool,
    unpriced: bool,
    default_only: bool,
    sort: str,
    scope: str,
    cursor: str | None,
    count_only: bool,
    limit: int,
    period_start: datetime,
    period_end: datetime,
    usage_available: bool,
    prior_cost: float | None,
    can_view_cost: bool,
) -> DirectoryPage | DirectoryCount:
    """Apply the same scoped predicate to counts, groups and stable continuations."""
    if not can_view_cost:
        for row in rows:
            row.cost = row.known_cost = row.zero_cost = None
            row.cost_withheld = True
    query = q.casefold().strip()
    selected = [
        row
        for row in rows
        if (not connection or row.connection == connection)
        and (not provider or row.provider == provider)
        and (not health or row.health == health)
        and (not gateway or bool(row.alias) == (gateway == "enabled"))
        and (not reusable or row.reusable)
        and (not credential or row.credentials == credential)
        and (not default_only or row.default)
        and (not unpriced or row.needs_price)
        and (
            not query
            or query
            in " ".join(
                (row.name, row.provider, row.alias or "", row.identifier)
            ).casefold()
        )
    ]
    visible = _groups(selected) if group else selected
    if count_only:
        measured = [r for r in selected if r.requests is not None]
        reasons = {r.zero_cost for r in measured}
        spent = any(r.cost or r.known_cost for r in measured)
        return DirectoryCount(
            matched=len(visible),
            total=len({r.connection for r in rows}) if group else len(rows),
            providers=sorted({r.provider for r in rows}),
            health=dict(Counter(r.health for r in visible)),
            unpriced=sum(r.needs_price for r in selected),
            unpriced_use=sum(r.unpriced > 0 and not r.needs_price for r in selected)
            if can_view_cost and usage_available
            else None,
            requests=sum(r.requests or 0 for r in measured)
            if usage_available
            else None,
            tokens=sum(r.tokens or 0 for r in measured) if usage_available else None,
            cost=sum(r.cost or 0 for r in measured)
            if can_view_cost
            and usage_available
            and all(r.cost is not None or not r.requests for r in measured)
            else None,
            known_cost=sum(r.known_cost or 0 for r in measured)
            if can_view_cost and usage_available
            else None,
            prior_cost=prior_cost
            if can_view_cost and len(rows) == len(selected)
            else None,
            zero_cost=None
            if spent
            else "covered"
            if "covered" in reasons
            else "unclear"
            if "unclear" in reasons
            else None,
            cost_withheld=not can_view_cost,
        )
    field = sort.removeprefix("-")
    if field not in {
        "name",
        "provider",
        "health",
        "price",
        "tokens",
        "cost",
        "models",
        "credentials",
        "quote",
        "requests",
        "sessions",
        "last_request",
        "failures",
        "kind",
    }:
        raise HTTPException(422, "Choose a listed sort column.")

    def order(row: DirectoryRow) -> tuple[bool, Any, str]:
        value = getattr(row, field)
        return (
            value is None,
            value.casefold() if isinstance(value, str) else value,
            row.id,
        )

    visible.sort(key=order, reverse=sort.startswith("-"))
    predicate = _digest(
        scope,
        group,
        query,
        provider,
        connection,
        health,
        credential,
        gateway,
        reusable,
        unpriced,
        default_only,
        sort,
    )
    start = 0
    if cursor:
        for index, row in enumerate(visible):
            if _digest(predicate, row.id) == cursor:
                start = index + 1
                break
        else:
            raise HTTPException(409, "The model list changed. Refresh and try again.")
    items = visible[start : start + limit]
    return DirectoryPage(
        items=items,
        period_start=period_start,
        period_end=period_end,
        usage_available=usage_available,
        cost_withheld=not can_view_cost,
        next_cursor=_digest(predicate, items[-1].id)
        if start + limit < len(visible)
        else None,
    )
