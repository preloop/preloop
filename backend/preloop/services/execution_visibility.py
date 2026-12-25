"""Project execution records and events for readers without view_cost."""

from typing import Any

from preloop.models import schemas
from preloop.models.models.flow_execution import STOP_COVERAGE_KEY
from preloop.schemas.run_groups import RunGroupMember
from preloop.services.delivery_report import REPORT_SCHEMA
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
        "premium_requests",
        "token_metadata",
        "lifetime_cost",
        "lifetime_estimated_cost",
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


# Captured documents can contain ordinary invoices, budgets and usage labels.
# Only known metering fields are reserved outside the provider event envelope.
_TOKEN_FIELDS = {
    "tokens",
    "input_tokens",
    "output_tokens",
    "completion_tokens",
    "prompt_tokens",
    "total_tokens",
    "unpriced_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "cache_miss_input_tokens_reported",
    "cache_write_tokens",
    "cache_miss_tokens",
    "cache_miss_input_tokens",
    "cached_input_tokens",
    "cached_prompt_tokens",
    "uncached_input_tokens",
    "uncached_prompt_tokens",
    "prompt_cache_hit_tokens",
    "prompt_cache_miss_tokens",
    "audio_tokens",
    "image_tokens",
    "vision_tokens",
    "cached_tokens",
    "reasoning_tokens",
    "prompt_tokens_details",
    "completion_tokens_details",
    "input_tokens_details",
    "output_tokens_details",
    "promptTokenCount",
    "candidatesTokenCount",
    "totalTokenCount",
    "cachedContentTokenCount",
    "thoughtsTokenCount",
}
_RESULT_METERING = (
    (_METERING_FIELDS - {"budget", "usage"})
    | _TOKEN_FIELDS
    | {
        "cost_usd",
        "total_cost_usd",
        "estimated_cost_usd",
        "total_estimated_cost_usd",
        "api_equivalent_cost_usd",
        "own_cost_usd",
        "tree_cost_usd",
        "lifetime_cost_usd",
        "lifetime_estimated_cost_usd",
    }
)
_LIMIT_FIELDS = {
    "budget",
    "execution_limits",
    "limits",
    "limit_sources",
    "limit_status",
}
_BUDGET_AMOUNTS = {
    "max_usd",
    "limit_usd",
    "max_cost_usd",
    "spent_usd",
    "estimated_request_cost_usd",
    "account_current_spend_usd",
    "account_estimated_total_usd",
    "account_limit_usd",
    "account_soft_limit_usd",
    "flow_current_spend_usd",
    "flow_estimated_total_usd",
    "flow_limit_usd",
    "flow_soft_limit_usd",
    "trial_hosted_model_limit_usd",
    "trial_hosted_model_current_spend_usd",
    "trial_hosted_model_estimated_total_usd",
}


def _metered_usage(value: Any) -> bool:
    """Distinguish provider counters from ordinary usage labels and units."""
    if isinstance(value, list):
        return any(_metered_usage(entry) for entry in value)
    return isinstance(value, dict) and not _RESULT_METERING.isdisjoint(value)


def _result_value(value: Any, field: str) -> Any:
    """Follow structured result envelopes, leaving requests and tools intact."""
    if isinstance(value, list):
        return [_result_value(item, field) for item in value]
    if not isinstance(value, dict):
        return value
    public: dict[str, Any] = {}
    for key, item in value.items():
        if not field and key == "pull_request_cost":
            continue
        if not field and key == "cost" and isinstance(item, str):
            # Preserve a text label, but never a string-encoded price.
            try:
                float(item)
            except ValueError:
                public[key] = item
        elif key in _RESULT_METERING:
            continue
        elif field in _LIMIT_FIELDS and key in _BUDGET_AMOUNTS:
            continue
        elif key == "usage" and _metered_usage(item):
            continue
        elif key in _ENVELOPES or key == "budget":
            public[key] = _result_value(item, key)
        else:
            public[key] = item
    return public


# Report work and previous-week snapshots include fields outside the standard
# execution envelopes. Keep application currency fields such as invoice_usd.
_REPORT_FIELDS = {
    "spend_usd",
    "cost_per_pr",
    "per_run_usd",
    "monthly_usd",
    "spent_this_month_usd",
    "credit_available_usd",
    "price_usd",
    "priced_usd",
    "provider_reported_usd",
    "priced_requests",
    "executions_with_prices",
    "attributed_executions",
    "unattributed_executions",
    "unpriced",
    "runs",
    "reviewer_week",
    "pull_request_cost",
    "report_markdown",
}
_REPORT_METERING = _RESULT_METERING | _BUDGET_AMOUNTS | _REPORT_FIELDS


def without_report_usage(value: Any) -> Any:
    """Remove report charges and attribution without matching arbitrary USD labels."""
    if isinstance(value, list):
        return [without_report_usage(item) for item in value]
    if not isinstance(value, dict):
        return value
    public: dict[str, Any] = {}
    for key, item in value.items():
        if key == "cost" and isinstance(item, str):
            try:
                float(item)
            except ValueError:
                public[key] = item
        elif key in _REPORT_METERING or key == "spend":
            continue
        elif key == "usage" and _metered_usage(item):
            continue
        else:
            public[key] = without_report_usage(item)
    return public


def _without_report_cost(report: dict[str, Any]) -> None:
    """Only visit report sections, leaving unrelated application payloads intact."""
    for key in _REPORT_FIELDS:
        report.pop(key, None)
    for section in (
        "spend",
        "delta",
        "summary",
        "shipped",
        "closed_issues",
        "open_past_window",
        "open_questions",
        "follow_ups",
        "reopen_requests",
        "proposal_actions",
    ):
        if section in report:
            report[section] = without_report_usage(report[section])


def _without_portfolio_cost(report: dict[str, Any]) -> None:
    """Omit delegated spend and ceilings, including the declared input limits."""
    for section, amounts in (
        ("inputs_declared", {"max_cost_usd", "max_cost_usd_per_child"}),
        ("fan_out", {"max_cost_usd_per_child"}),
        ("rollup", {"children_cost_usd"}),
    ):
        fields = report.get(section)
        if isinstance(fields, dict):
            report[section] = {k: v for k, v in fields.items() if k not in amounts}

    projects = report.get("projects")
    if not isinstance(projects, list):
        return
    report["projects"] = projects.copy()
    for index, project in enumerate(projects):
        if not isinstance(project, dict):
            continue
        row = project.copy()
        row.pop("cost_usd", None)
        report["projects"][index] = row
        lenses = project.get("lenses")
        if not isinstance(lenses, list):
            continue
        row["lenses"] = lenses.copy()
        for position, lens in enumerate(lenses):
            if isinstance(lens, dict) and isinstance(lens.get("child"), dict):
                child = lens["child"].copy()
                child.pop("cost_usd", None)
                row["lenses"][position] = {**lens, "child": child}


def without_result_usage(result: Any, *, delivery_report: bool = False) -> Any:
    """Project the reader's copy without changing the captured document.

    Only the dedicated reader verifies the report kind from the owning flow.
    Ordinary results must carry both finalizer markers to identify a report.
    """
    public = _result_value(result, "")
    if isinstance(public, dict):
        # Flow feedback writes this snapshot on the publisher as well as repairs.
        # Only the complete top-level shape distinguishes it from application data.
        continuation = public.get("continuation")
        if (
            isinstance(continuation, dict)
            and type(continuation.get("estimated_cost")) in (int, float)
            and isinstance(continuation.get("thread_id"), str)
            and isinstance(continuation.get("state"), str)
            and "stop_reason" in continuation
            and type(continuation.get("repair_turns")) is int
            and type(continuation.get("max_turns")) is int
            and type(continuation.get("pending_feedback")) is int
            and "head_sha" in continuation
            and isinstance(continuation.get("expires_at"), str)
        ):
            public["continuation"] = continuation.copy()
            del public["continuation"]["estimated_cost"]
        spend = public.get("spend")
        if delivery_report or (
            public.get("schema") == REPORT_SCHEMA
            and isinstance(spend, dict)
            and spend.get("source") == "gateway"
        ):
            _without_report_cost(public)
        if public.get("schema") == "preloop.review.portfolio/v1":
            _without_portfolio_cost(public)
    return public


def _without_metering(
    value: Any,
    *,
    status: bool = False,
    gateway: bool = False,
) -> Any:
    """Follow provider envelopes, leaving tool arguments and requests alone."""
    if isinstance(value, list):
        return [_without_metering(item, gateway=gateway) for item in value]
    if not isinstance(value, dict):
        return value
    public: dict[str, Any] = {}
    for key, item in value.items():
        if key in _METERING_FIELDS or key in _TOKEN_FIELDS or key.endswith("_usd"):
            continue
        elif not key.startswith("max_") and key.endswith(
            ("_tokens", "_tokens_details", "_tokens_reported")
        ):
            continue
        elif status and key == "result":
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
            status=kind == "status_update",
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
    # Both relays use object identity to request a current cost decision.
    # An application-only result can now be identical for both readers.
    payload = event.get("payload")
    if (
        event.get("type") == "status_update"
        and isinstance(payload, dict)
        and "result" in payload
    ):
        return public
    return event if public == event else public
