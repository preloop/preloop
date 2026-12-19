"""Per-reader projections for runtime session responses."""

from typing import Any

from fastapi import Response
from sqlalchemy.orm import Session

from preloop.api.auth.permissions import has_permission
from preloop.models import models
from preloop.models.crud.gateway_usage_search_document import without_model_charges
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.schemas.gateway_usage import AccountRuntimeSessionListResponse
from preloop.services.agent_visibility import agent_fact_allowed
from preloop.services.execution_visibility import (
    _BUDGET_AMOUNTS,
    _ENVELOPES,
    _RESULT_METERING,
    _TOKEN_FIELDS,
)
from preloop.utils.permissions import ensure_permission_in_oss


def can_view_session_cost(db: Session, user: models.User) -> bool:
    """Check price access separately from the grant to read session activity."""
    return agent_fact_allowed(db, user, "view_cost")


# Session readers keep authorized token counts. Execution readers also remove
# the counters, so their full result projection cannot be applied here.
_USAGE = {
    "usage",
    "usage_details",
    "usage_metadata",
    "usageMetadata",
    "token_usage",
    "resume_totals",
    "provider_usage",
}
_AMOUNTS = (
    _RESULT_METERING
    - _TOKEN_FIELDS
    - _USAGE
    - {"preloop.ai/tokens", "token_metadata", "usage_warnings", "premium_requests"}
) | {"unpriced_tokens"}
_FIELDS = _ENVELOPES | _USAGE | {"budget", "response_payload"}


def _without_charges(value: Any, field: str = "") -> Any:
    """Traverse known provider envelopes, leaving captured application data intact."""
    if isinstance(value, list):
        return [_without_charges(item, field) for item in value]
    if not isinstance(value, dict):
        return value
    metered = field in _USAGE and not _TOKEN_FIELDS.isdisjoint(value)
    public = {}
    for key, item in value.items():
        if key in _AMOUNTS or (metered and key.endswith("_usd")):
            continue
        if field in {"budget", "execution_limits"} and key in _BUDGET_AMOUNTS:
            continue
        if key in _FIELDS:
            public[key] = _without_charges(item, key)
        elif metered and key.endswith("_tokens_details"):
            public[key] = _without_charges(item, "usage")
        else:
            public[key] = item
    return public


def private_session_response(response: Response) -> None:
    """Keep per-reader data out of HTTP caches."""
    response.headers["Cache-Control"] = "private, no-store"


def require_session_reader(db: Session, user: models.User, response: Response) -> bool:
    """Enforce the session grant and return the independent cost decision.

    The route checks account authorization for session access. Cover the
    role resolver fallback when the installed decorator is disabled, then
    check both the grant and account authorization for prices.
    """
    ensure_permission_in_oss(db, user, "view_runtime_sessions")
    private_session_response(response)
    return can_view_session_cost(db, user)


def can_search_session_content(db: Session, user: models.User) -> bool:
    """Check the current content grant and account policy independently of cost."""
    permission = "search_session_content"
    return (
        has_permission(user, permission, db)
        and authorize(
            AuthorizationContext(account_id=user.account_id, db=db, user=user),
            permission,
        ).allowed
    )


def include_opening_prompts(db: Session, user: models.User, query: str | None) -> bool:
    """Keep normal browsing previews, but gate matching and previews on a term."""
    return not (query or "").strip() or can_search_session_content(db, user)


def project_session_list(
    page: AccountRuntimeSessionListResponse, *, can_view_cost: bool
) -> AccountRuntimeSessionListResponse:
    """Project after scope, family hydration and optimization enrichment."""
    projected = page.model_copy()
    projected.cost_withheld = not can_view_cost
    projected.items = [
        item.with_cost_visibility(can_view_cost=can_view_cost) for item in page.items
    ]
    projected.related_sessions = [
        item.with_cost_visibility(can_view_cost=can_view_cost)
        for item in page.related_sessions
    ]
    return projected


def _visible_metering(metadata: dict[str, Any]) -> dict[str, Any]:
    """Retain operational flags and provenance without rates or prior charges."""
    public: dict[str, Any] = without_model_charges(_without_charges(metadata))
    public.pop("previous_estimated_cost", None)
    lookup = metadata.get("provider_cost_lookup")
    if isinstance(lookup, dict):
        public["provider_cost_lookup"] = {
            key: value
            for key, value in lookup.items()
            if key not in {"total_cost", "upstream_inference_cost"}
        }
    budget = metadata.get("budget")
    if isinstance(budget, dict):
        public["budget"] = {
            key: budget[key]
            for key in (
                "hard_limit_exceeded",
                "soft_limit_exceeded",
                "pricing_available",
                "enforcement_reason",
            )
            if key in budget
        }
    snapshot = metadata.get("pricing_snapshot")
    if isinstance(snapshot, dict):
        provenance = {
            key: snapshot[key]
            for key in (
                "provider",
                "model",
                "currency",
                "region",
                "source",
                "revision",
                "policy_version",
                "source_url",
                "source_verified_at",
                "verified_at",
                "effective_from",
                "cache_effective_from",
                "expires_at",
                "observed_at",
                "rate_band",
                "time_band",
                "timestamp_basis",
                "stale",
                "local_inference",
                "peak_hours_utc",
                "peak_weekdays",
                "estimate_limitations",
            )
            if key in snapshot
        }
        if provenance:
            public["pricing_snapshot"] = provenance
    return public


def gateway_metadata(
    metadata: dict[str, Any], *, can_view_cost: bool
) -> dict[str, Any]:
    """Project metering envelopes without walking user messages or tool inputs."""
    if can_view_cost or not metadata:
        return metadata
    public = _visible_metering(metadata)
    nested = metadata.get("meta_data")
    if isinstance(nested, dict):
        public["meta_data"] = _visible_metering(nested)
    # The gateway also copies token detail blocks to the top level.
    for field in (
        "prompt_tokens_details",
        "completion_tokens_details",
        "input_tokens_details",
        "output_tokens_details",
    ):
        value = metadata.get(field)
        if isinstance(value, dict):
            visible = _without_charges({"usage": value})["usage"]
            public[field] = without_model_charges(visible)
    return public
