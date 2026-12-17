"""Per-reader cost projections for execution responses and stored events."""

from collections.abc import Sequence
from typing import Any

from sqlalchemy.orm import Session

from preloop.api.auth.permissions import has_permission
from preloop.models import models, schemas
from preloop.models.models.flow_execution import STOP_COVERAGE_KEY
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.services.execution_event_cost import (
    without_execution_cost,
    without_result_cost,
)


def can_view_execution_cost(db: Session, user: models.User) -> bool:
    """Check the current membership and account policy independently of run access."""
    context = AuthorizationContext(account_id=user.account_id, db=db, user=user)
    return (
        has_permission(user, "view_cost", db)
        and authorize(context, "view_cost").allowed
    )


def _without_stop_cost(details: dict[str, Any]) -> dict[str, Any]:
    """Retain the stop decision, child identities and outcomes."""
    coverage = details.get(STOP_COVERAGE_KEY)
    if not isinstance(coverage, dict):
        return details
    coverage = coverage.copy()
    coverage.pop("own_cost_usd", None)
    coverage.pop("tree_cost_usd", None)
    if isinstance(coverage.get("children"), list):
        coverage["children"] = [
            {key: value for key, value in child.items() if key != "cost_usd"}
            for child in coverage["children"]
            if isinstance(child, dict)
        ]
    return {**details, STOP_COVERAGE_KEY: coverage}


def withhold_execution_cost(
    row: schemas.FlowExecutionListResponse | schemas.FlowExecutionResponse,
) -> None:
    """Remove spend from a validated response without editing the stored execution.

    Args:
        row: A single reader's projection, including any resume chain.
    """
    row.cost_withheld = True
    row.estimated_cost = None
    row.cost_priced_at = None
    if row.resume_totals:
        row.resume_totals = row.resume_totals.model_copy(
            update={"estimated_cost": None}
        )
    if not isinstance(row, schemas.FlowExecutionResponse):
        return
    if row.result:
        row.result = without_result_cost(row.result)
    if not row.trigger_event_details:
        return
    details = _without_stop_cost(row.trigger_event_details.copy())
    row.trigger_event_details = details
    if "_children" not in details:
        return
    # The orchestrator includes the generated table in the resumed prompt too.
    table = details.pop("_children_prompt", None)
    if isinstance(table, str) and table and row.resolved_input_prompt:
        row.resolved_input_prompt = row.resolved_input_prompt.replace(
            table[:8000], "[Child usage withheld]"
        )
    payload = details.get("payload")
    if isinstance(payload, dict) and isinstance(payload.get("children"), dict):
        children = payload["children"].copy()
        details["payload"] = {**payload, "children": children}
        for key, child in children.items():
            if isinstance(child, dict) and isinstance(child.get("metadata"), dict):
                metadata = child["metadata"].copy()
                metadata.pop("preloop.ai/cost", None)
                children[key] = {**child, "metadata": metadata}


def project_group_cost(
    rows: Sequence[schemas.FlowExecutionListResponse], *, allowed: bool
) -> float | None:
    """Project batch or subtree rows and return the sum of reported amounts.

    An empty subtree costs zero. A nonempty one with no reported cost has
    no known total. Mixed groups keep their existing priced subtotal.
    """
    if not allowed:
        for row in rows:
            withhold_execution_cost(row)
        return None
    amounts = [row.estimated_cost for row in rows if row.estimated_cost is not None]
    return None if rows and not amounts else round(sum(amounts, 0.0), 4)


def without_metric_cost(metrics: dict[str, Any]) -> dict[str, Any]:
    """Preserve counters and nonmonetary ceilings on the mixed metrics reader."""
    public = {
        key: metrics[key] for key in ("tool_calls", "api_requests", "token_usage")
    }
    for section in ("limits", "limit_sources", "limit_status"):
        public[section] = {
            key: value
            for key, value in metrics[section].items()
            if key in {"max_total_tokens", "max_turns", "total_tokens", "turns"}
        }
    return {**public, "estimated_cost": None, "cost_withheld": True}


_COST_FIELDS = {
    "estimated_cost",
    "estimated_cost_usd",
    "api_equivalent_cost",
    "api_equivalent_cost_usd",
    "cost",
    "cost_usd",
    "cost_is_partial",
    "pricing_available",
    "has_pricing",
    "cost_priced_at",
    "budget",
    "budget_used",
    "cost_details",
}
# Restrict recursion to metering envelopes. Tool inputs and user content can
# legitimately contain unrelated fields named "cost".
_ENVELOPES = {
    "response",
    "stream_events",
    "result",
    "message",
    "delta",
    "data",
    "usage",
    "token_usage",
    "usage_details",
    "usage_metadata",
    "usageMetadata",
}


def _without_charge(value: Any) -> Any:
    """Project provider usage and stream chunks without losing token counts."""
    if isinstance(value, list):
        return [_without_charge(item) for item in value]
    if not isinstance(value, dict):
        return value
    return {
        key: _without_charge(item) if key in _ENVELOPES else item
        for key, item in value.items()
        if key not in _COST_FIELDS
    }


def without_event_cost(event: dict[str, Any]) -> dict[str, Any]:
    """Keep the original event sequence and nonmonetary activity."""
    kind = event.get("type")
    if kind == "status_update":
        return without_execution_cost(event)
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return event
    if kind in {
        "model_gateway_call",
        "token_usage_update",
        "budget_update",
        "budget_health_updated",
    }:
        return {**event, "payload": _without_charge(payload)}
    if kind == "milestone" and payload.get("milestone") == "tree_stopped":
        public = _without_stop_cost(payload.copy())
        message = public.get("message")
        if isinstance(message, str):
            public["message"] = message.partition("; tree cost ")[0]
        return {**event, "payload": public}
    return event
