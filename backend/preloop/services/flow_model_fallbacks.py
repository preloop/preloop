"""One ordered pass through an execution's controller-selected gateway models."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import TYPE_CHECKING, Any, Callable, NoReturn, cast

from preloop.models import models
from preloop.models.crud import crud_api_usage, crud_flow_execution
from preloop.services import upstream_errors as errors
from preloop.services.gateway_execution import GatewayModel
from preloop.services.model_gateway_errors import GatewayProvider, ModelGatewayAPIError
from preloop.services.model_runtime_resolver import effective_gateway_alias

if TYPE_CHECKING:
    from preloop.services.openai_gateway import OpenAIGatewayService


class SkipModelError(Exception):
    """Continue with the next registration before a response has started."""


def provider_failure(error: ModelGatewayAPIError) -> str | None:
    """Allow only provider failures, never the gateway's presentation status."""
    if error.origin != "upstream" or error.upstream_status == 400:
        return None
    reason = error.error_class
    detail = f"{error.code} {error.error_type} {error.message}".lower()
    if any(
        marker in detail
        for marker in (
            "context_length",
            "context_window",
            "max_tokens_exceeded",
            "context length",
            "context window",
            "prompt is too long",
            "content_filter",
            "safety",
            "policy_violation",
            "content policy",
        )
    ):
        return None
    if (
        error.upstream_status == 401
        and reason != errors.ERROR_CLASS_UPSTREAM_POLICY_REFUSAL
    ):
        return errors.ERROR_CLASS_UPSTREAM_AUTH
    if reason in {
        errors.ERROR_CLASS_NETWORK,
        errors.ERROR_CLASS_UPSTREAM_DISCONNECT,
        errors.ERROR_CLASS_UPSTREAM_QUOTA_EXHAUSTED,
        errors.ERROR_CLASS_UPSTREAM_RATE_LIMITED,
        errors.ERROR_CLASS_UPSTREAM_AUTH,
        errors.ERROR_CLASS_UPSTREAM_OVERLOADED,
    }:
        return reason
    if reason == errors.ERROR_CLASS_UPSTREAM_ERROR and error.upstream_status in (
        500,
        502,
        503,
        504,
        529,
    ):
        return reason
    return None


class ProviderEventError(Exception):
    """Expose the provider verdict carried inside a successful SSE handshake."""

    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status_code = status
        self.body = body
        super().__init__(json.dumps(body))


def event_error(body: Any) -> ProviderEventError | None:
    """Map only explicit provider statuses or known protocol error codes."""
    if not isinstance(body, dict):
        return None
    status = body.get("status_code") or body.get("status")
    if not isinstance(status, int):
        status = {
            "rate_limit_exceeded": 429,
            "rate_limit_error": 429,
            "insufficient_quota": 429,
            "usage_limit_reached": 429,
            "billing_error": 402,
            "overloaded_error": 529,
            "authentication_error": 401,
            "invalid_api_key": 401,
            "server_error": 500,
        }.get(str(body.get("code") or body.get("type")))
    if status in {401, 402, 403, 429, 500, 502, 503, 504, 529}:
        return ProviderEventError(status, body)
    return None


def stream_prefix(text: Iterator[str]) -> str:
    """Buffer native SSE greetings up to the first content or error event.

    Return the original bytes decoded by httpx, including all greetings. Stop
    conservatively on unfamiliar frames or a large prefix. Never examine an
    error following content, even within the same transport chunk.
    """
    prefix = ""
    pending = ""
    for chunk in text:
        prefix += chunk
        pending += chunk
        if len(prefix) > 65536:
            break
        while "\n" in pending:
            line, pending = pending.split("\n", 1)
            if not line.startswith("data:"):
                continue
            try:
                event = json.loads(line[5:])
            except ValueError:
                return prefix
            if not isinstance(event, dict):
                return prefix
            kind = event.get("type")
            if kind in (
                "response.created",
                "response.in_progress",
                "message_start",
                "ping",
            ):
                continue
            if kind in ("error", "response.failed", "response.error"):
                response = event.get("response") or event
                if isinstance(response, dict):
                    failure = event_error(response.get("error") or response)
                    if failure:
                        raise failure
            return prefix
    if not prefix:
        raise StopIteration
    return prefix


def exhausted(observed: datetime, snapshot: dict[str, Any]) -> bool:
    """Use a zero count only with a future reset for that same counter."""
    now = datetime.now(timezone.utc)
    # Older api_usage timestamps are stored as naive UTC.
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    if isinstance(snapshot.get("observed_at"), str):
        try:
            observed = datetime.fromisoformat(snapshot["observed_at"])
        except ValueError:
            return False
    for counter in ("requests", "tokens"):
        if snapshot.get(f"{counter}_remaining") != 0:
            continue
        try:
            reset = snapshot.get(f"{counter}_reset_at")
            if reset:
                deadline = datetime.fromisoformat(reset)
            else:
                deadline = observed + timedelta(
                    milliseconds=snapshot[f"{counter}_reset_after_ms"]
                )
            if deadline > now:
                return True
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return False


def portable_history(payload: dict[str, Any]) -> dict[str, Any]:
    """Remove opaque provider state without editing tool arguments or results."""
    result = deepcopy(payload)
    for key in ("previous_response_id", "conversation", "prompt_cache_key"):
        result.pop(key, None)
    for key in ("input", "messages"):
        items = result.get(key)
        if not isinstance(items, list):
            continue
        portable = []
        for item in items:
            if not isinstance(item, dict):
                portable.append(item)
                continue
            if item.get("type") in ("reasoning", "item_reference", "compaction"):
                continue
            if key == "input":
                item.pop("id", None)
            for name in (
                "reasoning_content",
                "reasoning",
                "reasoning_details",
                "thinking_blocks",
                "signature",
                "encrypted_content",
                "provider_specific_fields",
            ):
                item.pop(name, None)
            calls = item.get("tool_calls")
            for call in calls if isinstance(calls, list) else []:
                if isinstance(call, dict):
                    call.pop("extra_content", None)
                    call.pop("provider_specific_fields", None)
            content = item.get("content")
            if isinstance(content, list):
                item["content"] = [
                    part
                    for part in content
                    if not isinstance(part, dict)
                    or part.get("type")
                    not in {
                        "thinking",
                        "redacted_thinking",
                        "reasoning",
                        "signature",
                        "reasoning_text",
                    }
                ]
                for part in item["content"]:
                    if isinstance(part, dict):
                        for name in (
                            "signature",
                            "thoughtSignature",
                            "thought_signature",
                            "encrypted_content",
                        ):
                            part.pop(name, None)
                if content and not item["content"] and not item.get("tool_calls"):
                    continue
            portable.append(item)
        result[key] = portable
    return result


@dataclass
class FallbackRequest:
    """Bounded request-local state. Only the execution record survives a turn."""

    execution_id: str
    flow_id: str
    primary: str
    ids: list[str]
    skipped: list[dict[str, Any]] = field(default_factory=list)
    current: str = ""
    last_model: GatewayModel | None = None
    rejected: str | None = None
    retries: int = 0
    start: int = 0
    awaiting_answer: bool = False
    endpoint: str = ""
    kind: str = ""
    started: float = field(default_factory=time.perf_counter)

    def skip(self, reason: str) -> NoReturn:
        """Keep only safe attribution, never raw provider messages."""
        self.skipped.append(
            {"ai_model_id": self.current, "model": self.name(), "reason": reason}
        )
        raise SkipModelError

    def name(self) -> str:
        """Use an id when a deleted or unauthorized model has no visible alias."""
        if self.last_model is not None and str(self.last_model.id) == self.current:
            return (
                effective_gateway_alias(cast(models.AIModel, self.last_model))
                or self.current
            )
        return self.current

    def preflight(self, service: OpenAIGatewayService, model: GatewayModel) -> None:
        """Consult telemetry after policy approval and before dispatch."""
        self.last_model = model
        if self.current == self.rejected:
            self.skip(errors.ERROR_CLASS_UPSTREAM_AUTH)
        window = crud_api_usage.latest_model_window(
            service.db,
            account_id=service.auth_context.account_id,
            model_id=model.id,
            provider=model.provider_name,
            alias=self.name(),
        )
        if window and exhausted(*window):
            self.skip("window_exhausted")

    def record(self, service: OpenAIGatewayService, success: bool) -> dict[str, Any]:
        """Attach the same safe attribution to the ledger and execution detail."""
        answered = (
            {"ai_model_id": self.current, "model": self.name()} if success else None
        )
        record = {"skipped": self.skipped, "answered": answered}
        if len(self.skipped) > self.start or (success and self.awaiting_answer):
            crud_flow_execution.record_gateway_fallback(
                service.db,
                execution_id=self.execution_id,
                flow_id=self.flow_id,
                record=record,
            )
        return {"model_fallbacks": record}


def with_model_fallbacks(operation: Callable[..., Any]) -> Callable[..., Any]:
    """Run each candidate through the entire normal ingress up to stream open."""

    @wraps(operation)
    def routed(
        service: OpenAIGatewayService, payload: dict[str, Any], **kwargs: Any
    ) -> Any:
        service._fallback = None
        context = getattr(
            getattr(service.auth_context, "api_key", None), "context_data", None
        )
        if not (
            isinstance(context, dict)
            and context.get("model_fallbacks") is True
            and service._is_flow_execution_credential()
            and context.get("flow_id")
            and context.get("flow_execution_id")
            and str(context["runtime_principal"].get("id"))
            == str(context["flow_execution_id"])
            and service.private_review_pin is None
        ):
            return operation(service, payload, **kwargs)
        provider: GatewayProvider = (
            "anthropic" if operation.__name__.endswith("_message") else "openai"
        )
        execution_id = context["flow_execution_id"]
        flow_id = context["flow_id"]

        def route() -> dict[str, Any]:
            """Recheck cancellation before moving, including across worker sessions."""
            state = crud_flow_execution.gateway_routing(
                service.db,
                execution_id=execution_id,
                flow_id=flow_id,
                account_id=service.auth_context.account_id,
            )
            if not state or state[0].upper() in {
                "CANCELLED",
                "CANCELED",
                "CANCELLING",
                "ABORTED",
                "FAILED",
            }:
                raise ModelGatewayAPIError(
                    provider,
                    409,
                    "Flow execution is no longer active.",
                    terminal=True,
                    origin="gateway",
                )
            return state[1]

        record = route()
        primary = str(context.get("ai_model_id"))
        ids = list(dict.fromkeys([primary, *record.get("fallback_ids", [])[:3]]))
        if len(ids) == 1 or record.get("ai_model_id") != primary:
            return operation(service, payload, **kwargs)
        previous = record.get("fallback") or {}
        sticky = (previous.get("answered") or {}).get("ai_model_id")
        # A failed request never resets a conversation to an earlier provider.
        start = ids.index(sticky) if sticky in ids else len(previous.get("skipped", []))
        # An auxiliary request (for example a title generator) must still
        # resolve its own alias, even after the main conversation moved.
        requested = payload.get("model")
        if start and isinstance(requested, str) and requested != primary:
            spellings, tail = service._gateway_request_spellings(requested)
            original = previous["skipped"][0]["model"]
            if original not in spellings and not original.endswith("/" + tail):
                return operation(service, payload, **kwargs)
        request = FallbackRequest(
            execution_id,
            flow_id,
            primary,
            ids,
            list(previous["skipped"]) if start else [],
            rejected=record.get("primary_rejected"),
            start=start,
            awaiting_answer=bool(start and not sticky),
        )
        service._fallback = request
        for index, candidate in enumerate(ids[start:], start):
            if index > start:
                route()
            request.current = candidate
            service._authorized_model_ids_cache = None
            if index:
                service._codex_routing_headers = {}
                service.codex_turn_state = None
            try:
                return operation(
                    service,
                    portable_history(payload) if index else deepcopy(payload),
                    **kwargs,
                )
            except SkipModelError:
                request.retries += service._last_upstream_retry_count
                service._last_upstream_retry_count = 0
                service._end_agent_hold()
                service._last_upstream_credential_type = None
                service._last_rate_limit_snapshot = None
                service.upstream_response_headers = None
                service.release_db_for_wait()
        tried = ", ".join(
            f"{item['model']} ({item['reason']})" for item in request.skipped
        )
        error = ModelGatewayAPIError(
            provider,
            424,
            f"No flow model available. Tried {tried}.",
            code="model_fallbacks_exhausted",
            error_class="model_fallbacks_exhausted",
            terminal=True,
            origin="gateway",
        )
        if request.last_model is not None:
            service._record_model_refusal(
                request.last_model,
                error,
                requested_model=payload.get("model"),
                endpoint=request.endpoint,
                endpoint_kind=request.kind,
                request_payload=payload,
                duration=time.perf_counter() - request.started,
            )
        else:
            request.record(service, False)
        raise error

    return routed
