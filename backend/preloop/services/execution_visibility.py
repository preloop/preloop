"""Project execution records and events for readers without view_cost."""

from typing import Any, Literal

from preloop.models import schemas
from preloop.models.models.flow_execution import STOP_COVERAGE_KEY
from preloop.schemas.run_groups import RunGroupMember
from preloop.services.execution_realtime import LIFECYCLE_TYPES


def _without_stop_cost(details: dict[str, Any]) -> dict[str, Any]:
    """Preserve the stop decision and each child's outcome in both copies."""
    coverage = details.get(STOP_COVERAGE_KEY)
    if not isinstance(coverage, dict):
        return details
    public = dict(coverage)
    public.pop("own_cost_usd", None)
    public.pop("tree_cost_usd", None)
    children = public.get("children")
    if isinstance(children, list):
        public["children"] = [
            {key: value for key, value in row.items() if key != "cost_usd"}
            for row in children
            if isinstance(row, dict)
        ]
    return {**details, STOP_COVERAGE_KEY: public}


def _mask_delegation_usage(item: schemas.FlowExecutionResponse) -> None:
    """Hide controller-authored metering while retaining child results."""
    if not item.trigger_event_details:
        return
    details = _without_stop_cost(dict(item.trigger_event_details))
    item.trigger_event_details = details
    if "_children" not in details:
        return
    # The orchestrator appends the first 8000 characters of this same
    # generated cost table to the resumed prompt.
    table = details.pop("_children_prompt", None)
    if isinstance(table, str) and table and item.resolved_input_prompt:
        item.resolved_input_prompt = item.resolved_input_prompt.replace(
            table[:8000], "[Child usage withheld]"
        )
    payload = details.get("payload")
    if not isinstance(payload, dict) or not isinstance(payload.get("children"), dict):
        return
    children = dict(payload["children"])
    details["payload"] = {**payload, "children": children}
    for key, child in children.items():
        metadata = child.get("metadata") if isinstance(child, dict) else None
        if not isinstance(metadata, dict):
            continue
        public = dict(metadata)
        public.pop("preloop.ai/cost", None)
        public.pop("preloop.ai/tokens", None)
        children[key] = {**child, "metadata": public}


def mask_execution_usage(
    item: schemas.FlowExecutionListResponse
    | schemas.FlowExecutionResponse
    | RunGroupMember,
) -> None:
    """Hide metering on a response copy while retaining resume navigation.

    Args:
        item: Validated response, separate from the stored execution. The
            optional chain aggregate contains only cost and token totals.
    """
    item.token_usage = None
    item.cost_priced_at = None
    item.resume_totals = None
    if isinstance(item, RunGroupMember):
        item.estimated_cost_usd = None
    else:
        item.cost_withheld = True
        item.estimated_cost = None
        item.total_tokens = None
        item.cost_is_partial = False
        if isinstance(item, schemas.FlowExecutionResponse):
            item.result = without_result_usage(item.result)
            _mask_delegation_usage(item)


_METERING_FIELDS = frozenset(
    {
        "api_equivalent_cost",
        "budget",
        "budget_used",
        "budget_limit",
        "budget_remaining",
        "total_estimated_cost",
        "unpriced_requests",
        "resume_totals",
        "cost_details",
        "has_pricing",
        "pricing_available",
        "estimated_cost",
        "cost",
        "cost_is_partial",
        "cost_priced_at",
        "preloop.ai/cost",
        "preloop.ai/tokens",
        "token_usage",
        "usage",
        "usage_details",
        "usage_metadata",
        "usageMetadata",
        "usage_warnings",
    }
)


_ENVELOPES = {
    "response",
    "stream_events",
    "result",
    "message",
    "delta",
    "data",
    "choices",
    "execution_limits",
    "limits",
    "limit_sources",
    "limit_status",
}


def without_result_usage(result: Any) -> Any:
    """Hide provider metering in a result without changing the captured artifact."""
    return _without_metering(result, source="result")


def _without_metering(
    value: Any,
    *,
    source: Literal["status", "result"] | None = None,
    gateway: bool = False,
) -> Any:
    """Follow provider envelopes, leaving tool arguments and requests alone."""
    if isinstance(value, list):
        return [_without_metering(item, gateway=gateway) for item in value]
    if not isinstance(value, dict):
        return value
    public: dict[str, Any] = {}
    for key, item in value.items():
        # A report can label its own cost. Provider fields with this name
        # are charges even when the provider encoded them as strings.
        if source == "result" and key == "cost" and isinstance(item, str):
            try:
                float(item)
            except ValueError:
                public[key] = item
        elif key in _METERING_FIELDS or key.endswith("_usd"):
            continue
        elif not key.startswith("max_") and key.endswith(
            ("_tokens", "_tokens_details", "_tokens_reported")
        ):
            continue
        elif source == "status" and key == "result":
            public[key] = without_result_usage(item)
        elif key in _ENVELOPES or (gateway and key == "meta_data"):
            public[key] = _without_metering(item, gateway=gateway)
        else:
            public[key] = item
    return public


def without_event_usage(event: dict[str, Any]) -> dict[str, Any]:
    """Project a stored or live event for a reader without view_cost.

    Args:
        event: Normalized execution update, possibly shared between readers.

    Returns:
        The event with its sequence and navigation intact. Usage-only
        updates carry an empty payload so a client does not miss a cursor.
    """
    kind = event.get("type")
    if kind not in LIFECYCLE_TYPES and kind not in (
        "model_gateway_call",
        "model_gateway_request_started",
        "milestone",
        "token_usage_update",
        "budget_update",
        "budget_health_updated",
    ):
        return event
    gateway = kind in (
        "model_gateway_call",
        "model_gateway_request_started",
        "budget_health_updated",
    )
    public: dict[str, Any] = _without_metering(event, gateway=gateway)
    if kind in ("token_usage_update", "budget_update", "budget_health_updated"):
        public["payload"] = {}
    elif "payload" in event:
        payload = _without_metering(
            event["payload"],
            source="status" if kind == "status_update" else None,
            gateway=gateway,
        )
        if (
            kind == "milestone"
            and isinstance(payload, dict)
            and payload.get("milestone") == "tree_stopped"
        ):
            payload = _without_stop_cost(payload)
            message = payload.get("message")
            if isinstance(message, str):
                payload["message"] = message.partition("; tree cost ")[0]
        public["payload"] = payload
    return public


def without_live_usage(event: dict[str, Any]) -> dict[str, Any]:
    """Reuse the original wire copy only when projection changes nothing."""
    public = without_event_usage(event)
    return event if public == event else public
