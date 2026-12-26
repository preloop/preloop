"""Settlement at the usage recorder, with inert counters and accounting sinks."""

import json
from collections.abc import Iterator
from decimal import Decimal
from types import FunctionType, SimpleNamespace
from typing import Any, get_args
from unittest.mock import Mock
from uuid import UUID

import httpx
import pytest
from litellm import CustomStreamWrapper, ModelResponse
from litellm.llms.openai.openai import _sync_chat_stream_cls
from openai._base_client import BaseClient

from preloop import plugins
from preloop.models import models
from preloop.models.crud import agent_reservation, crud_model_price_override
from preloop.models.crud.resource_share import crud_resource_share
from preloop.services import model_content_policy, openai_gateway, otel_export
from preloop.services import model_gateway_budget as budget
from preloop.services.gateway_execution import (
    GatewayApiKeySnapshot,
    GatewayModelSnapshot,
    GatewayUserSnapshot,
)
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_budget_enforcer import (
    agent_request_rates,
    maximum_agent_cost,
)
from preloop.services.openai_gateway import OpenAIGatewayService

CALLER = UUID(int=1)
HOLD = UUID(int=2)
ATTEMPT = UUID(int=3)
PAYER = UUID(int=4)


@pytest.fixture
def model() -> models.AIModel:
    """Supply operator pricing independently of the caller's alias rates."""
    return models.AIModel(
        id=UUID(int=5),
        provider_name="openai",
        model_identifier="sample",
        name="Sample",
        endpoint_type="direct",
        api_endpoint="https://example.com/v1",
        is_default=True,
        model_parameters={"context_window": 4096, "max_output_tokens": 1024},
        meta_data={
            "gateway": {"enabled": True},
            "provider_runtime": {"ambient_credentials": True},
            "pricing": {
                "input_price_per_1k": 0.2,
                "output_price_per_1k": 0.4,
                "cache_read_input_price_per_1k": 0,
                "request_price": 0.01,
            },
        },
    )


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Keep the real usage calculation and both lookups, with metadata only."""
    user = GatewayUserSnapshot(UUID(int=6), CALLER)
    key = GatewayApiKeySnapshot(
        UUID(int=7), CALLER, user.id, "sample", '{"builtin_agent":true}'
    )
    gateway = OpenAIGatewayService(
        Mock(),
        ModelGatewayAuthContext(token="", user=user, api_key=key),
        upstream_backend=Mock(spec=[]),
        skip_runtime_session_resolution=True,
    )
    gateway._begin_request_accounting()
    gateway._agent_reservation = HOLD
    gateway._agent_dispatched = True
    override = Mock(
        return_value=models.ModelPriceOverride(
            id=UUID(int=8),
            account_id=CALLER,
            model_alias="openai/sample",
            price_per_1k=0.01,
        )
    )
    log = Mock(return_value=models.ApiUsage(id=UUID(int=9)))
    settle = Mock()
    monkeypatch.setattr(crud_model_price_override, "table_exists", lambda db: True)
    monkeypatch.setattr(crud_model_price_override, "get_active_for_model", override)
    monkeypatch.setattr(
        openai_gateway.crud_api_usage,
        "get_gateway_attempt_summary",
        Mock(return_value={}),
    )
    monkeypatch.setattr(openai_gateway.crud_api_usage, "log_gateway_request", log)
    monkeypatch.setattr(agent_reservation, "settle", settle)
    monkeypatch.setattr(openai_gateway, "log_model_gateway_request", Mock())
    monkeypatch.setattr(openai_gateway, "ModelGatewayEventEmitter", Mock())
    monkeypatch.setattr(otel_export, "emit_gateway_usage", Mock())
    return SimpleNamespace(gateway=gateway, log=log, settle=settle, override=override)


def _hold(gateway: OpenAIGatewayService, model: Any) -> None:
    """Put a sent request's hold in place, with the rates that bounded it."""
    gateway._agent_reservation = HOLD
    gateway._agent_dispatched = True
    gateway._agent_rates = agent_request_rates(
        gateway.db, gateway.auth_context, model, {}
    )


def _assert_charged_bound(recorder: SimpleNamespace) -> None:
    """A sent request without confirmed usage ends once, at its own bound."""
    recorder.settle.assert_called_once_with(
        recorder.gateway.db, HOLD, Decimal(0), unknown=True
    )


@pytest.mark.parametrize(
    ("outputs", "personal"),
    [(20, Decimal("0.03")), (0, Decimal("0.022")), (None, None)],
)
def test_generic_system_override(
    recorder: SimpleNamespace,
    model: models.AIModel,
    outputs: int | None,
    personal: Decimal | None,
) -> None:
    """Price the hold at frozen operator rates, requiring raw output evidence."""
    gateway = recorder.gateway
    snapshot = GatewayModelSnapshot.from_model(model)
    assert maximum_agent_cost(snapshot, {}) == Decimal("1.2388")
    _hold(gateway, snapshot)
    model.meta_data["pricing"] = {"price_per_1k": 1}
    raw = {
        "prompt_tokens": 100,
        "prompt_tokens_details": {"cached_tokens": 40},
    }
    if outputs is not None:
        raw["completion_tokens"] = outputs
    normalized = gateway._normalize_usage(
        raw, prompt_key="prompt_tokens", completion_key="completion_tokens"
    )
    assert normalized["completion_tokens"] == (outputs or 0)
    gateway._record_gateway_request_inner(
        endpoint="/openai/v1/chat/completions",
        endpoint_kind="chat_completions",
        method="POST",
        status_code=200,
        duration=1,
        ai_model=snapshot,
        requested_model="openai/sample",
        response_payload={"usage": normalized},
        upstream_response={"usage": raw},
    )
    recorder.override.assert_called_once_with(
        gateway.db,
        account_id=CALLER,
        ai_model_id=model.id,
        model_alias="openai/sample",
        provider_name="openai",
    )
    recorder.log.assert_called_once()
    fact = recorder.log.call_args.kwargs
    assert fact["estimated_cost"] == (0.0012 if outputs else 0.001)
    assert fact["cost_source"] == "override"
    if personal is None:
        _assert_charged_bound(recorder)
    else:
        recorder.settle.assert_called_once_with(gateway.db, HOLD, personal)


@pytest.mark.parametrize(
    ("outputs", "personal"),
    [(20, Decimal("0.038")), (0, Decimal("0.03")), (None, None)],
)
def test_adapter_usage_before_defaults(
    recorder: SimpleNamespace,
    model: models.AIModel,
    outputs: int | None,
    personal: Decimal | None,
) -> None:
    """Only an observed zero can confirm a zero in a converted response."""
    gateway = recorder.gateway
    _hold(gateway, GatewayModelSnapshot.from_model(model))
    gateway._observe_litellm_call({"log_event_type": "pre_api_call"})
    raw = {"prompt_tokens": 100}
    if outputs is not None:
        raw["completion_tokens"] = outputs
    gateway._observe_litellm_call(
        {
            "log_event_type": "post_api_call",
            "original_response": json.dumps({"usage": raw}),
        }
    )
    converted = gateway._response_to_dict(ModelResponse(id="sample", usage=raw))
    assert converted["usage"]["completion_tokens"] == (outputs or 0)
    gateway._record_gateway_request_inner(
        endpoint="/openai/v1/chat/completions",
        endpoint_kind="chat_completions",
        method="POST",
        status_code=200,
        duration=1,
        ai_model=GatewayModelSnapshot.from_model(model),
        requested_model="openai/sample",
        response_payload=converted,
        upstream_response=converted,
    )
    assert recorder.log.call_args.kwargs["cost_source"] == "override"
    if personal is None:
        _assert_charged_bound(recorder)
    else:
        recorder.settle.assert_called_once_with(gateway.db, HOLD, personal)


@pytest.mark.parametrize("outputs", [0, 20])
def test_chat_stream_charges_unconfirmed_maximum(
    recorder: SimpleNamespace,
    model: models.AIModel,
    monkeypatch: pytest.MonkeyPatch,
    outputs: int,
) -> None:
    """A rebuilt final usage chunk can contain defaults or token estimates."""
    gateway = recorder.gateway
    snapshot = GatewayModelSnapshot.from_model(model)
    monkeypatch.setattr(
        gateway, "_resolve_requested_model", Mock(return_value=snapshot)
    )
    monkeypatch.setattr(gateway, "_reject_if_gateway_halted", Mock())
    monkeypatch.setattr(gateway, "_emit_gateway_request_started", Mock())
    monkeypatch.setattr(gateway, "_deliver_operator_notes", Mock())
    monkeypatch.setattr(
        model_content_policy, "_load_gateway_policy_rules", Mock(return_value=[])
    )

    def admit(*args: object, **kwargs: object) -> None:
        """Supply a synthetic hold after request accounting resets."""
        _hold(gateway, snapshot)

    monkeypatch.setattr(gateway, "_check_budget", admit)
    chunks = iter(
        [
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            {
                "choices": [],
                "usage": {"prompt_tokens": 100, "completion_tokens": outputs},
            },
        ]
    )
    monkeypatch.setattr(gateway, "_open_upstream_stream", Mock(return_value=chunks))
    events = gateway.stream_chat_completion(
        {"model": "openai/sample", "stream": True, "messages": [{}]}
    )
    assert list(events)[-1] == gateway._sse_done()
    gateway.flush_deferred_stream_record()
    recorder.log.assert_called_once()
    fact = recorder.log.call_args.kwargs
    assert fact["estimated_cost"] == (0.0012 if outputs else 0.001)
    assert fact["cost_source"] == "override"
    _assert_charged_bound(recorder)


@pytest.mark.parametrize("status", ["completed", "incomplete", "failed"])
def test_native_generic_usage(
    recorder: SimpleNamespace,
    model: models.AIModel,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    """An answer that ended with a report costs it, cut short or not."""
    gateway = recorder.gateway
    model.meta_data["gateway"]["responses_api"] = "native"
    _hold(gateway, GatewayModelSnapshot.from_model(model))
    monkeypatch.setattr(
        model_content_policy, "_load_gateway_policy_rules", Mock(return_value=[])
    )
    event = {
        "type": f"response.{status}",
        "response": {
            "status": status,
            "usage": {"input_tokens": 100, "output_tokens": 0},
        },
    }
    frame = f"data: {json.dumps(event)}\n\n"
    response = openai_gateway._PrefetchedPassthroughResponse(Mock(), iter([frame]))
    events = gateway._openai_responses_passthrough_event_stream(
        response,
        ai_model=GatewayModelSnapshot.from_model(model),
        payload={"model": "openai/sample"},
        budget_result=None,
        started_at=0,
    )
    assert list(events) == [frame]
    gateway.flush_deferred_stream_record()
    recorder.log.assert_called_once()
    assert recorder.log.call_args.kwargs["estimated_cost"] == 0.001
    if status != "failed":
        recorder.settle.assert_called_once_with(gateway.db, HOLD, Decimal("0.03"))
    else:
        _assert_charged_bound(recorder)


@pytest.mark.parametrize("close_at_terminal", [True, False])
def test_native_settlement_after_finish(
    recorder: SimpleNamespace,
    model: models.AIModel,
    monkeypatch: pytest.MonkeyPatch,
    close_at_terminal: bool,
) -> None:
    """Closing on a completed frame and exhausting it must settle exactly once."""
    model.meta_data["gateway"]["responses_api"] = "native"
    model.meta_data["hosted_metering"] = {
        "text_context_bound_verified": True,
        "fixed_provider": "openai",
        "fixed_api_base": model.api_endpoint,
        "fixed_model_identifier": model.model_identifier,
        "max_input_tokens": 4096,
        "max_output_tokens": 1024,
        "input_usd_per_million": 2,
        "output_usd_per_million": 10,
        "request_usd": 0.001,
    }
    snapshot = GatewayModelSnapshot.from_model(model)
    assert maximum_agent_cost(snapshot, {}) == Decimal("0.019432")
    gateway = recorder.gateway
    meter = Mock(identifier=ATTEMPT)
    gateway._bind_agent_hosted_call(snapshot, meter)
    monkeypatch.setattr(
        model_content_policy, "_load_gateway_policy_rules", Mock(return_value=[])
    )
    payer = Mock(return_value=PAYER)
    monkeypatch.setattr("preloop.plugins.account_hooks.billing_account_id", payer)
    actual = Decimal("0.0014")
    gateway.db.scalar.side_effect = lambda query: (
        actual if meter.finish.called else None
    )
    frame = (
        'data: {"type":"response.completed","response":{"status":"completed",'
        '"usage":{"input_tokens":100,"output_tokens":20}}}\n\n'
    )
    raw = Mock()
    response = openai_gateway._PrefetchedPassthroughResponse(
        raw, iter([frame]), hosted_call=meter
    )
    events = gateway._openai_responses_passthrough_event_stream(
        response,
        ai_model=snapshot,
        payload={"model": "openai/sample"},
        budget_result=None,
        started_at=0,
    )
    assert isinstance(events, openai_gateway.ObservedGatewayStream)
    assert next(events) == frame
    meter.observe.assert_called_once_with(
        {"status": "completed", "usage": {"input_tokens": 100, "output_tokens": 20}},
        terminal=True,
    )
    meter.finish.assert_not_called()
    recorder.log.assert_not_called()
    if not close_at_terminal:
        assert list(events) == []
        recorder.log.assert_not_called()
    events.close()
    gateway.flush_deferred_stream_record()
    events.close()
    gateway.flush_deferred_stream_record()
    raw.close.assert_called_once()
    meter.finish.assert_called_once()
    recorder.log.assert_called_once()
    assert recorder.log.call_args.kwargs["status_code"] == 200
    payer.assert_called_once_with(gateway.db, CALLER)
    gateway.db.scalar.assert_called_once()
    query = gateway.db.scalar.call_args.args[0]
    assert set(query.compile().params.values()) == {ATTEMPT, PAYER, "settled"}
    recorder.settle.assert_called_once_with(gateway.db, HOLD, actual)


def _chat_bytes(case: str) -> Iterator[bytes]:
    """Send the same CRLF stream in one read or split at every byte."""
    output = 0 if case in ("zero", "missing") else 20
    usage: dict[str, Any] = {
        "prompt_tokens": 100,
        "total_tokens": 100 + output,
        "prompt_tokens_details": {"cached_tokens": 40, "cache_write_tokens": 10},
    }
    if case != "missing":
        usage["completion_tokens"] = str(output) if case == "coerced" else output

    def frame(**fields: Any) -> bytes:
        event = {"id": "sample-id", "model": "sample", "created": 1, **fields}
        event["object"] = "chat.completion.chunk"
        return b"data: " + json.dumps(event, ensure_ascii=False).encode() + b"\r\n\r\n"

    wire = (
        frame(choices=[{"index": 0, "delta": {"role": "assistant", "content": "é"}}])
        + frame(choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}])
        + frame(choices=[], usage=usage)
        + b"data: [DONE]\r\n\r\n"
    )

    if case == "incomplete":
        yield wire[:-1]
        return
    step = len(wire) if case == "whole" else 1
    for start in range(0, len(wire), step):
        yield wire[start : start + step]
    raise AssertionError("read past the terminal marker")


def _local_chat(case: str) -> CustomStreamWrapper:
    """Decode real bytes without constructing a client."""

    class Decoder:
        _strict_response_validation = False
        _make_sse_decoder = BaseClient._make_sse_decoder
        _process_response_data = BaseClient._process_response_data

    response = httpx.Response(
        200, headers={"content-type": "text/event-stream"}, content=_chat_bytes(case)
    )
    decoder: Any = Decoder()
    stream = _sync_chat_stream_cls(decoder)
    return CustomStreamWrapper(
        completion_stream=stream(
            cast_to=get_args(stream)[0], response=response, client=decoder
        ),
        model="sample",
        custom_llm_provider="openai",
        stream_options={"include_usage": True},
        logging_obj=Mock(
            model_call_details={
                "custom_llm_provider": "openai",
                "litellm_params": {"api_base": "https://example.com/v1"},
            },
            messages=[],
            llm_caching_handler=None,
            optional_params={},
            response_cost_calculator=Mock(return_value=None),
        ),
    )


def _local_prefetch(gateway: OpenAIGatewayService) -> Any:
    """Suppress background log submissions without mutating SDK globals."""
    step = CustomStreamWrapper.__next__
    pull = FunctionType(step.__code__, dict(step.__globals__, executor=Mock()))

    def iterate(wrapper: CustomStreamWrapper) -> Iterator[Any]:
        assert iter(wrapper) is wrapper
        return iter(lambda: pull(wrapper), None)

    prefetch = OpenAIGatewayService._prefetch_upstream_stream
    local = FunctionType(prefetch.__code__, dict(prefetch.__globals__, iter=iterate))
    return local.__get__(gateway)


def _prepare_direct_chat(
    gateway: OpenAIGatewayService,
    model: models.AIModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep both override lookups and substitute only local dependencies."""
    model.meta_data["gateway"]["responses_api"] = "transcode"
    model.meta_data["pricing"]["cache_creation_input_price_per_1k"] = 0.6
    snapshot = GatewayModelSnapshot.from_model(model)
    stub = monkeypatch.setattr
    absent = Mock(return_value=None)
    stub(budget.crud_subscription, "get_active_for_account", absent)
    stub(budget, "is_hosted_instance", lambda: False)
    stub(crud_resource_share, "shared_agent_governance", Mock(return_value={}))
    stub(model_content_policy, "_load_gateway_policy_rules", Mock(return_value=[]))
    stub(plugins, "get_plugin_manager", lambda: Mock(get_service=absent))
    stub(openai_gateway, "index_gateway_interaction", Mock())
    stub(openai_gateway, "get_gateway_usage_index_queue", Mock())
    stub(gateway, "_resolve_requested_model", Mock(return_value=snapshot))
    stub(gateway, "_reject_if_gateway_halted", Mock())
    stub(gateway, "_emit_gateway_request_started", Mock())
    stub(gateway, "_deliver_operator_notes", Mock())
    stub(gateway, "_record_credential_health", Mock())
    stub(
        gateway,
        "_optimize_request_context",
        lambda messages, payload: (messages, payload),
    )
    options = {
        "model": "openai/sample",
        "api_base": model.api_endpoint,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    stub(gateway, "_build_completion_kwargs", Mock(return_value=options))

    def admit(
        ai_model: Any, payload: dict[str, Any], **kwargs: Any
    ) -> budget.BudgetCheckResult:
        _hold(gateway, snapshot)
        gateway._agent_dispatched = False
        gateway._agent_bound = (4096, 1024)
        preflight = budget.ModelGatewayBudgetService(gateway.db, gateway.auth_context)
        return preflight.preflight_check(ai_model, payload)

    stub(gateway, "_check_budget", admit)
    stub(gateway, "_prefetch_upstream_stream", _local_prefetch(gateway))
    gateway.upstream_backend = openai_gateway.LiteLLMModelGatewayBackend()


@pytest.mark.parametrize("responses", [False, True], ids=["chat", "responses"])
@pytest.mark.parametrize(
    "case", ["whole", "split", "zero", "missing", "coerced", "incomplete", "partial"]
)
def test_direct_chat_settlement(
    recorder: SimpleNamespace,
    model: models.AIModel,
    monkeypatch: pytest.MonkeyPatch,
    responses: bool,
    case: str,
) -> None:
    """Both handlers must carry consumed wire evidence into the deferred record."""
    gateway = recorder.gateway
    _prepare_direct_chat(gateway, model, monkeypatch)
    raw = _local_chat(case)

    def complete(logger_fn: Any, **kwargs: Any) -> CustomStreamWrapper:
        kwargs["model"] = kwargs["model"].removeprefix("openai/")
        args = {"complete_input_dict": kwargs}
        logger_fn({"log_event_type": "pre_api_call", "additional_args": args})
        logger_fn({"log_event_type": "post_api_call", "original_response": raw})
        return raw

    gateway.upstream_backend.completion = complete
    payload: dict[str, Any] = {"model": "openai/sample", "stream": True}
    if responses:
        events = gateway.stream_response(dict(payload, input="test"))
    else:
        payload["messages"] = [{"role": "user", "content": "test"}]
        payload["stream_options"] = {"include_usage": case == "partial"}
        events = gateway.stream_chat_completion(payload)
    if case == "partial":
        target = "response.completed" if responses else '"usage"'
        assert any(target in event and "120" in event for event in events)
        events.close()
    else:
        delivered = list(events)
        assert delivered[-1] == gateway._sse_done()
        assert any("é" in event for event in delivered)
        assert raw.sent_stream_usage and not raw.chunks
        recorder.log.assert_not_called()
        recorder.settle.assert_not_called()
    gateway.flush_deferred_stream_record()
    gateway.flush_deferred_stream_record()
    recorder.log.assert_called_once()
    fact = recorder.log.call_args.kwargs
    if case == "partial":
        # The reader left after the provider's final count had been read.
        assert (fact["status_code"], fact["usage_source"]) == (499, "partial")
        recorder.settle.assert_called_once_with(gateway.db, HOLD, Decimal("0.034"))
        return
    assert recorder.override.call_count == 2
    assert fact["status_code"] == 200 and fact["usage_source"] == "provider"
    assert fact["cost_source"] == "override"
    assert fact["estimated_cost"] == (0.001 if case in ("missing", "zero") else 0.0012)
    if case == "missing":
        _assert_charged_bound(recorder)
    else:
        amount = Decimal("0.026" if case == "zero" else "0.034")
        assert recorder.settle.call_count == 1, "missing measured settlement"
        recorder.settle.assert_called_once_with(gateway.db, HOLD, amount)
