"""Settlement at the usage recorder, with inert counters and accounting sinks."""

import json
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest
from litellm import ModelResponse

from preloop.models import models
from preloop.models.crud import agent_reservation, crud_model_price_override
from preloop.services import model_content_policy, openai_gateway, otel_export
from preloop.services.gateway_execution import (
    GatewayApiKeySnapshot,
    GatewayModelSnapshot,
    GatewayUserSnapshot,
)
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_budget_enforcer import maximum_agent_cost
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
        recorder.settle.assert_not_called()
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
        recorder.settle.assert_not_called()
    else:
        recorder.settle.assert_called_once_with(gateway.db, HOLD, personal)


@pytest.mark.parametrize("outputs", [0, 20])
def test_chat_stream_keeps_unconfirmed_maximum(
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
        gateway._agent_reservation = HOLD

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
    recorder.settle.assert_not_called()


@pytest.mark.parametrize("status", ["completed", "incomplete", "failed"])
def test_native_generic_usage(
    recorder: SimpleNamespace,
    model: models.AIModel,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    """Only native completion confirms the frame's explicit zero output."""
    gateway = recorder.gateway
    model.meta_data["gateway"]["responses_api"] = "native"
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
    if status == "completed":
        recorder.settle.assert_called_once_with(gateway.db, HOLD, Decimal("0.03"))
    else:
        recorder.settle.assert_not_called()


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
