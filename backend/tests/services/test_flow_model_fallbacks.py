"""Exercise real gateway routing, accounting and translation with fake upstreams."""

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from preloop.models import models
from preloop.models.crud import (
    crud_ai_model,
    crud_api_key,
    crud_api_usage,
    crud_flow,
    crud_flow_execution,
)
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.services.flow_runtime_token import create_flow_runtime_token
from preloop.services.gemini_gateway import GeminiGatewayService
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.model_routing import prepare_execution_routing
from sqlalchemy.orm import Session


class ProviderError(Exception):
    """Provider status with no real HTTP call."""

    def __init__(self, status: int, message: str = "unavailable") -> None:
        super().__init__(message)
        self.status_code = status


def new_run(
    db: Session, flow: models.Flow, prior: models.FlowExecution | None = None
) -> models.FlowExecution:
    """Persist a normal or retried run through the controller's routing path."""
    details = prepare_execution_routing(
        db, flow, {}, source_execution=prior, pin_kind="retry" if prior else None
    )
    return crud_flow_execution.create(
        db,
        FlowExecutionCreate.model_validate(
            {"flow_id": flow.id, "status": "RUNNING", "trigger_event_details": details}
        ),
    )


def runtime_key(
    db: Session, flow: models.Flow, run: models.FlowExecution
) -> models.ApiKey:
    """Mint a real flow key without launching a worker."""
    from uuid import UUID

    _, key_id = create_flow_runtime_token(db, flow=flow, execution_id=UUID(str(run.id)))
    key = crud_api_key.get(db, id=key_id)
    assert key is not None
    return key


def decision(db: Session, run: models.FlowExecution) -> Any:
    """Read the recorded execution switch independently of the gateway."""
    details = crud_flow_execution.get_trigger_details(db, id=run.id)
    assert details
    return details["_model_routing"]["fallback"]


@pytest.fixture
def gateway(db_session: Session, test_user: models.User) -> Any:
    """Bind the primary and a differently priced provider to one running flow."""
    rows = [
        crud_ai_model.create_with_account(
            db=db_session,
            account_id=str(test_user.account_id),
            obj_in={
                "name": name,
                "provider_name": provider,
                "model_identifier": name,
                "api_key": "test-key",
                "meta_data": {
                    "gateway": {
                        "enabled": True,
                        "model_alias": name,
                        "responses_api": "transcode",
                    },
                    "pricing": {
                        "input_price_per_1k": price,
                        "output_price_per_1k": price,
                    },
                },
            },
        )
        for name, provider, price in [
            ("primary", "openai", 0.01),
            ("backup", "anthropic", 0.02),
            ("reserve", "openai", 0.03),
        ]
    ]
    flow = crud_flow.create(
        db_session,
        account_id=test_user.account_id,
        flow_in=FlowCreate(
            name="Test flow",
            trigger_event_source="test",
            prompt_template="Example",
            agent_type="codex",
            ai_model_id=rows[0].id,
            agent_config={
                "model_fallbacks": {
                    "version": 1,
                    "models": [str(m.id) for m in rows[1:]],
                }
            },
        ),
        commit=False,
    )
    run = new_run(db_session, flow)
    key = runtime_key(db_session, flow, run)
    auth = ModelGatewayAuthContext(token="test", user=test_user, api_key=key)
    service = GeminiGatewayService(db_session, auth)
    service.upstream_backend = MagicMock()
    with (
        patch("preloop.services.openai_gateway._sleep_before_upstream_retry"),
        patch("preloop.services.openai_gateway.enqueue_gateway_5xx_alert", create=True),
    ):
        yield service, rows, run, flow


def answer(stream: bool) -> Any:
    """Use a token count with an unambiguous per-model price."""
    body = {
        "id": "answer",
        "choices": [
            {
                "index": 0,
                "delta" if stream else "message": {
                    "role": "assistant",
                    "content": "ok",
                },
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }
    return iter([body]) if stream else body


def invoke(service: Any, protocol: str, stream: bool) -> Any:
    """Ask the same question through each public ingress."""
    if protocol == "gemini":
        method = service.stream_generate_content if stream else service.generate_content
        result = method(
            "primary", {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}
        )
    else:
        payload = {"model": "primary", "stream": stream}
        if protocol == "response":
            payload["input"] = "hi"
        else:
            payload["messages"] = [{"role": "user", "content": "hi"}]
        result = getattr(service, ("stream_" if stream else "create_") + protocol)(
            payload
        )
    if stream:
        events = list(result)
        service.flush_deferred_stream_record()
        return events
    return result


@pytest.mark.parametrize(
    "protocol", ["chat_completion", "message", "response", "gemini"]
)
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "failure,attempts,reason",
    [
        (ProviderError(402), 1, "upstream_quota_exhausted"),
        (ProviderError(429, "quota exhausted"), 1, "upstream_quota_exhausted"),
        (ProviderError(429), 3, "upstream_rate_limited"),
        (ProviderError(401), 1, "upstream_auth"),
        (ProviderError(403), 1, "upstream_auth"),
        (ConnectionError(), 3, "network"),
        (TimeoutError(), 3, "network"),
        *[
            (
                ProviderError(status),
                3,
                "upstream_overloaded" if status in {503, 529} else "upstream_error",
            )
            for status in (500, 502, 503, 504, 529)
        ],
        (ProviderError(400, "context_length_exceeded"), 1, None),
        (ProviderError(403, "content_policy_violation"), 1, None),
    ],
)
def test_move(
    gateway: Any,
    db_session: Session,
    protocol: str,
    stream: bool,
    failure: Exception,
    attempts: int,
    reason: str | None,
) -> None:
    """Keep transient retries inside each entry, then charge only the answer."""
    service, rows, run, _ = gateway
    call = service.upstream_backend.completion
    call.side_effect = [failure] * attempts + [answer(stream)]
    if not reason:
        with pytest.raises(ModelGatewayAPIError):
            invoke(service, protocol, stream)
        assert call.call_count == attempts
        return
    assert invoke(service, protocol, stream)
    assert [c.kwargs["model"] for c in call.call_args_list] == [
        "openai/primary"
    ] * attempts + ["anthropic/backup"]
    usage = crud_api_usage.get(db_session, id=service.last_usage_id)
    assert usage and usage.estimated_cost is not None and usage.meta_data
    assert usage.ai_model_id == rows[1].id
    assert float(usage.estimated_cost) == pytest.approx(0.0003)
    record = usage.meta_data["model_fallbacks"]
    assert record["answered"]["model"] == "backup"
    assert record["skipped"][0]["reason"] == reason
    assert decision(db_session, run) == record


def test_terminal_once(gateway: Any, db_session: Session) -> None:
    """No loop and no invented successful model when every entry refuses."""
    service, _, run, _ = gateway
    service.upstream_backend.completion.side_effect = ProviderError(402)
    with pytest.raises(ModelGatewayAPIError) as failure:
        invoke(service, "response", False)
    assert (
        failure.value.terminal
        and failure.value.error_class == "model_fallbacks_exhausted"
    )
    assert all(
        name in failure.value.message for name in ("primary", "backup", "reserve")
    )
    assert service.upstream_backend.completion.call_count == 3
    assert len(decision(db_session, run)["skipped"]) == 3


@pytest.mark.asyncio
async def test_sticky_resume_retry_and_new_execution(
    gateway: Any, db_session: Session
) -> None:
    """A fresh runtime token after approval uses the persisted answer."""

    service, rows, run, flow = gateway
    user = service.auth_context.user
    service.upstream_backend.completion.side_effect = [ProviderError(402), answer(True)]
    invoke(service, "response", True)

    def turn(execution: models.FlowExecution, expected: str) -> None:
        """Create a new gateway instance and exercise the real runtime-key mint."""
        key = runtime_key(db_session, flow, execution)
        fresh = GeminiGatewayService(
            db_session, ModelGatewayAuthContext(token="test", user=user, api_key=key)
        )
        fresh.upstream_backend = MagicMock()
        fresh.upstream_backend.completion.return_value = answer(False)
        invoke(fresh, "response", False)
        assert fresh.upstream_backend.completion.call_args.kwargs["model"] == expected

    turn(run, "anthropic/backup")

    from contextlib import nullcontext

    from preloop.models import crud
    from preloop.models.schemas.tool_configuration import ToolConfigurationCreate
    from preloop.services.approval_park import resume_parked_executions

    account_id = str(user.account_id)
    workflow = crud.crud_approval_workflow.create(
        db_session,
        account_id=account_id,
        obj_in={"name": "Review", "approval_type": "slack"},
    )
    tool = crud.crud_tool_configuration.create(
        db_session,
        config_in=ToolConfigurationCreate.model_validate(
            {"account_id": account_id, "tool_source": "mcp", "tool_name": "lookup"}
        ),
    )
    approval = crud.crud_approval_request.create(
        db_session,
        obj_in={
            "account_id": account_id,
            "approval_workflow_id": workflow.id,
            "tool_configuration_id": tool.id,
            "tool_name": tool.tool_name,
            "tool_args": {},
            "execution_id": run.id,
            "api_key_id": service.auth_context.api_key.id,
            "rule_context": {"mcp_execution": "poll"},
        },
    )
    assert crud_flow_execution.request_park(
        db_session, execution_id=run.id, approval_request_id=approval.id
    )
    assert crud_flow_execution.confirm_park(
        db_session, execution_id=run.id, compute_seconds=1
    )
    crud.crud_approval_request.update(
        db_session, db_obj=approval, obj_in={"status": "approved"}
    )
    with (
        patch(
            "preloop.models.db.session.get_session_factory",
            return_value=lambda: nullcontext(db_session),
        ),
        patch(
            "preloop.services.flow_execution_dispatcher.flow_execution_worker_enabled",
            return_value=True,
        ),
        patch("preloop.services.flow_execution_dispatcher.dispatch_execute"),
    ):
        (resumed_id,) = await resume_parked_executions(approval.id)
    resumed = crud_flow_execution.get(db_session, id=resumed_id)
    assert resumed
    turn(resumed, "anthropic/backup")
    turn(new_run(db_session, flow, resumed), "anthropic/backup")
    turn(new_run(db_session, flow), "openai/primary")


@pytest.mark.parametrize("reason", ["model_unavailable", "model_not_authorized"])
def test_removed_entry(gateway: Any, db_session: Session, reason: str) -> None:
    """Do not resolve a deleted registration by an alias or another credential."""
    service, rows, run, _ = gateway
    call = service.upstream_backend.completion
    call.side_effect = [ProviderError(402), answer(False)]
    visible = [rows[0], rows[2]]
    with (
        patch.object(
            service,
            "_get_account_models",
            return_value=visible if reason == "model_unavailable" else rows,
        ),
        patch.object(
            service, "_authorized_model_ids", return_value={str(m.id) for m in visible}
        ),
    ):
        invoke(service, "chat_completion", False)
    assert [c.kwargs["model"] for c in call.call_args_list] == [
        "openai/primary",
        "openai/reserve",
    ]
    assert decision(db_session, run)["skipped"][1]["reason"] == reason


@pytest.mark.parametrize(
    "protocol", ["chat_completion", "message", "response", "gemini"]
)
def test_no_move_after_content(gateway: Any, protocol: str) -> None:
    """Leave a failed stream with the provider that began its answer."""
    service, _, _, _ = gateway

    def chunks() -> Any:
        yield {"choices": [{"index": 0, "delta": {"content": "partial"}}]}
        raise ProviderError(503)

    service.upstream_backend.completion.return_value = chunks()
    events = "".join(invoke(service, protocol, True))
    assert "partial" in events and "error" in events
    assert service.upstream_backend.completion.call_count == 1


@pytest.mark.parametrize(
    "protocol", ["chat_completion", "message", "response", "gemini"]
)
@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize(
    "check,status",
    [
        ("_check_request_budget", 403),
        ("_check_request_budget", 429),
        ("_reject_if_gateway_halted", 503),
    ],
)
def test_preloop_refusals_stop(
    gateway: Any, check: str, status: int, protocol: str, stream: bool
) -> None:
    """Even a provider-shaped local refusal cannot move to another entry."""
    service, _, _, _ = gateway
    with patch.object(
        service,
        check,
        side_effect=ModelGatewayAPIError(
            "openai",
            status,
            "denied",
            origin="gateway",
            error_class="upstream_rate_limited",
        ),
    ) as policy:
        with pytest.raises(ModelGatewayAPIError, match="denied"):
            invoke(service, protocol, stream)
    assert policy.call_count == 1
    service.upstream_backend.completion.assert_not_called()


@pytest.mark.parametrize(
    "protocol", ["chat_completion", "message", "response", "gemini"]
)
@pytest.mark.parametrize("stream", [True, False])
def test_denied_backup_stops(gateway: Any, protocol: str, stream: bool) -> None:
    """Each candidate must clear the full request policy before dispatch."""
    service, rows, _, _ = gateway
    call = service.upstream_backend.completion
    call.side_effect = ProviderError(402)
    with patch(
        "preloop.services.openai_gateway.enforce_request_policy",
        side_effect=[None, ModelGatewayAPIError("openai", 403, "content denied")],
    ) as policy:
        with pytest.raises(ModelGatewayAPIError, match="content denied"):
            invoke(service, protocol, stream)
    assert [c.kwargs["ai_model"].id for c in policy.call_args_list] == [
        rows[0].id,
        rows[1].id,
    ]
    assert call.call_count == 1


def test_cancellation_between_attempts(gateway: Any, db_session: Session) -> None:
    """Do not dispatch the next registration when a cancellation wins the race."""
    service, _, run, _ = gateway

    def cancel(**kwargs: Any) -> None:
        run.status = "CANCELLED"
        db_session.flush()
        raise ProviderError(402)

    service.upstream_backend.completion.side_effect = cancel
    with pytest.raises(ModelGatewayAPIError, match="no longer active"):
        invoke(service, "message", False)
    assert service.upstream_backend.completion.call_count == 1


def test_known_window(gateway: Any, db_session: Session) -> None:
    """Only skip a model with a zero counter and demonstrably future reset."""
    from preloop.services.rate_limit_telemetry import RateLimitSnapshot

    service, _, run, _ = gateway
    call = service.upstream_backend.completion
    call.side_effect = [answer(False), answer(False)]
    service._last_rate_limit_snapshot = RateLimitSnapshot(
        requests_remaining=0, requests_reset_after_ms=600000
    )
    invoke(service, "chat_completion", False)
    invoke(service, "chat_completion", False)
    assert [c.kwargs["model"] for c in call.call_args_list] == [
        "openai/primary",
        "anthropic/backup",
    ]
    assert decision(db_session, run)["skipped"][0]["reason"] == "window_exhausted"


def test_invalid_config(gateway: Any, db_session: Session) -> None:
    """Reject duplicate, foreign, incompatible and unapproved subscription rows."""
    from uuid import uuid4

    from preloop.services.model_routing import (
        ModelRoutingError,
        validate_model_fallbacks,
    )

    service, rows, _, flow = gateway

    def validate(ids: list[str]) -> None:
        validate_model_fallbacks(
            db_session,
            {"model_fallbacks": {"version": 1, "models": ids}},
            account_id=flow.account_id,
            creator_id=service.auth_context.user.id,
            ai_model_id=flow.ai_model_id,
            agent_type=flow.agent_type,
        )

    first, second, _ = [str(m.id) for m in rows]
    validate([])
    validate([second])
    for ids in (
        [first],
        [second, second],
        [str(uuid4())],
        [second] + [str(uuid4()) for _ in range(3)],
    ):
        with pytest.raises(ModelRoutingError):
            validate(ids)
    with patch.object(models.AIModel, "is_principal_bound_oauth", True):
        with pytest.raises(ModelRoutingError, match="Use from my flows"):
            validate([second])
    from preloop.services.secret_service import (
        ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE,
    )

    with patch.object(
        models.AIModel, "credential_type", ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE
    ):
        with pytest.raises(ModelRoutingError, match="Claude subscription"):
            validate([second])
    rows[1].meta_data = {}
    with pytest.raises(ModelRoutingError, match="gateway"):
        validate([second])


def test_timeout_after_empty_prelude(gateway: Any) -> None:
    """A role-only delta is not assistant content."""
    service, _, _, _ = gateway

    def chunks() -> Any:
        yield {"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]}
        raise TimeoutError()

    call = service.upstream_backend.completion
    call.side_effect = [chunks(), chunks(), chunks(), answer(True)]
    assert "ok" in "".join(invoke(service, "response", True))
    assert call.call_count == 4


@pytest.mark.parametrize(
    "protocol", ["message", "chat_completion", "response", "gemini"]
)
@pytest.mark.parametrize("stream", [True, False])
def test_tool_history(gateway: Any, protocol: str, stream: bool) -> None:
    """Preserve the tool exchange without exposing private reasoning or signatures."""
    service, _, _, _ = gateway
    tool = {"name": "lookup", "arguments": "{}"}
    call = {"id": "call_a", "type": "function", "function": tool}
    assistant = {
        "role": "assistant",
        "tool_calls": [call],
        "content": None,
        "reasoning_content": "private-state",
    }
    if protocol == "response":
        payload = {
            "input": [
                {"role": "user", "content": "find it"},
                {"type": "reasoning", "encrypted_content": "private-state"},
                {"type": "function_call", "call_id": "call_a", **tool},
                {
                    "type": "function_call_output",
                    "call_id": "call_a",
                    "output": "found",
                },
            ],
            "tools": [
                {"type": "function", "name": "lookup", "parameters": {"type": "object"}}
            ],
        }
    elif protocol == "chat_completion":
        payload = {
            "messages": [
                {"role": "user", "content": "find it"},
                assistant,
                {"role": "tool", "tool_call_id": "call_a", "content": "found"},
            ],
            "tools": [
                {
                    "type": "function",
                    "function": {"name": "lookup", "parameters": {"type": "object"}},
                }
            ],
        }
    elif protocol == "message":
        payload = {
            "messages": [
                {"role": "user", "content": "find it"},
                {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "signature": "private-state"},
                        {
                            "type": "tool_use",
                            "id": "call_a",
                            "name": "lookup",
                            "input": {},
                        },
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "call_a",
                            "content": "found",
                        }
                    ],
                },
            ],
            "tools": [{"name": "lookup", "input_schema": {"type": "object"}}],
        }
    else:
        payload = {
            "contents": [
                {"role": "user", "parts": [{"text": "find it"}]},
                {
                    "role": "model",
                    "parts": [
                        {"thought": True, "text": "private-state"},
                        {
                            "functionCall": {
                                "id": "call_a",
                                "name": "lookup",
                                "args": {},
                            },
                            "thoughtSignature": "private-state",
                        },
                    ],
                },
                {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {
                                "id": "call_a",
                                "name": "lookup",
                                "response": {"result": "found"},
                            }
                        }
                    ],
                },
            ],
            "tools": [
                {
                    "functionDeclarations": [
                        {"name": "lookup", "parameters": {"type": "object"}}
                    ]
                }
            ],
        }
    data = {
        "id": "result",
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        "choices": [
            {
                "index": 0,
                "delta" if stream else "message": {
                    "role": "assistant",
                    "tool_calls": [{**call, "index": 0, "id": "call_b"}],
                },
                "finish_reason": "tool_calls",
            }
        ],
    }
    completion = service.upstream_backend.completion
    completion.side_effect = [ProviderError(402), iter([data]) if stream else data]
    if protocol == "gemini":
        method = service.stream_generate_content if stream else service.generate_content
        result = method("primary", payload)
    else:
        result = getattr(service, ("stream_" if stream else "create_") + protocol)(
            {"model": "primary", "stream": stream, **payload}
        )
    if stream:
        result = list(result)
        service.flush_deferred_stream_record()
    assert "lookup" in str(result)
    sent = completion.call_args.kwargs
    assert sent["model"] == "anthropic/backup"
    assert "private-state" not in str(sent)
    assert "lookup" in str(sent["tools"])
    assert "found" in str(sent["messages"])
    assert sent["messages"][-2]["tool_calls"][0]["id"] == "call_a"
    assert sent["messages"][-1]["tool_call_id"] == "call_a"


def test_save_and_partial_update(client: Any, gateway: Any) -> None:
    """A primary-only edit must still be checked against the saved list."""
    _, rows, _, flow = gateway
    payload = {
        "name": "Test routing",
        "agent_type": "codex",
        "prompt_template": "Go",
        "ai_model_id": str(rows[0].id),
        "agent_config": flow.agent_config,
    }
    created = client.post("/api/v1/flows", json=payload)
    assert created.status_code in {200, 201}, created.text
    target = "/api/v1/flows/" + created.json()["id"]
    assert client.put(target, json={"ai_model_id": str(rows[1].id)}).status_code == 422
    assert (
        client.put(
            target,
            json={"agent_config": {"model_fallbacks": {"version": True, "models": []}}},
        ).status_code
        == 422
    )
    assert (
        client.put(
            target,
            json={"agent_config": {"model_fallbacks": {"version": 1, "models": []}}},
        ).status_code
        == 200
    )


@pytest.mark.parametrize(
    "harness", ["codex", "opencode", "gemini", "aider", "openhands", "pi", "deepseek"]
)
def test_harness_gateway_admission(
    gateway: Any, db_session: Session, harness: str
) -> None:
    """Each hosted adapter can use both direct API-key gateway providers."""
    from preloop.services.model_routing import validate_model_fallbacks

    service, _, _, flow = gateway
    validate_model_fallbacks(
        db_session,
        flow.agent_config,
        account_id=flow.account_id,
        creator_id=service.auth_context.user.id,
        agent_type=harness,
        ai_model_id=flow.ai_model_id,
    )


@pytest.mark.parametrize("stream", [True, False])
def test_native_responses_history(gateway: Any, stream: bool) -> None:
    """Native Responses must also discard state scoped to a different provider."""
    import json

    import httpx

    service, rows, _, _ = gateway
    rows[1].provider_name = "openai"
    rows[1].meta_data = {
        "gateway": {"enabled": True, "model_alias": "backup", "responses_api": "native"}
    }
    payload = {
        "model": "primary",
        "stream": stream,
        "previous_response_id": "private-state",
        "input": [
            {"role": "user", "content": "find it"},
            {"type": "reasoning", "encrypted_content": "private-state"},
            {
                "type": "function_call",
                "call_id": "c1",
                "name": "lookup",
                "arguments": "{}",
            },
            {"type": "function_call_output", "call_id": "c1", "output": "answer"},
        ],
    }
    sent = []

    def reply(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        body = {
            "id": "r2",
            "object": "response",
            "status": "completed",
            "output": [],
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }
        if stream:
            return httpx.Response(
                200,
                text="data: "
                + json.dumps({"type": "response.completed", "response": body})
                + "\n\n",
            )
        return httpx.Response(200, json=body)

    service.upstream_backend.completion.side_effect = ProviderError(402)
    with (
        httpx.Client(transport=httpx.MockTransport(reply)) as client,
        patch(
            "preloop.services.openai_gateway._openai_passthrough_http_client",
            return_value=client,
        ),
    ):
        if stream:
            assert list(service.stream_response(payload))
            service.flush_deferred_stream_record()
        else:
            assert service.create_response(payload)["id"] == "r2"
    assert len(sent) == 1
    assert sent[0]["model"] == "backup" and "private-state" not in str(sent)
    assert [item.get("call_id") for item in sent[0]["input"]] == [None, "c1", "c1"]


def test_anthropic_wire_tool_turn(gateway: Any) -> None:
    """Check the real SDK's outbound tool turn with a mocked HTTP response."""
    import json

    import httpx
    from preloop.services.openai_gateway import LiteLLMModelGatewayBackend

    service, _, _, _ = gateway
    backend = LiteLLMModelGatewayBackend()

    def dispatch(**kwargs: Any) -> Any:
        if kwargs["model"] == "openai/primary":
            raise ProviderError(402)
        return backend.completion(**kwargs)

    sent = []

    def respond(
        client: httpx.Client, request: httpx.Request, **kwargs: Any
    ) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "msg_a",
                "type": "message",
                "role": "assistant",
                "model": "backup",
                "content": [
                    {"type": "tool_use", "id": "c2", "name": "lookup", "input": {}}
                ],
                "stop_reason": "tool_use",
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        )

    service.upstream_backend.completion.side_effect = dispatch
    with patch.object(httpx.Client, "send", respond):
        response = service.create_response(
            {
                "model": "primary",
                "input": [
                    {"role": "user", "content": "find it"},
                    {"type": "reasoning", "encrypted_content": "private-state"},
                    {
                        "type": "function_call",
                        "call_id": "c1",
                        "name": "lookup",
                        "arguments": "{}",
                    },
                    {
                        "type": "function_call_output",
                        "call_id": "c1",
                        "output": "answer",
                    },
                ],
                "tools": [
                    {
                        "type": "function",
                        "name": "lookup",
                        "parameters": {"type": "object", "properties": {}},
                    }
                ],
            }
        )
    assert response["output"][0]["call_id"] == "c2"
    assert sent[0]["messages"][-2]["content"][0]["type"] == "tool_use"
    assert sent[0]["messages"][-1]["content"][0]["type"] == "tool_result"
    assert "private-state" not in str(sent)


@pytest.mark.parametrize(
    "snapshot",
    [
        {"tokens_remaining": 0},
        {"requests_remaining": 0, "tokens_reset_after_ms": 60000},
        {"tokens_remaining": 1, "tokens_reset_after_ms": 60000},
        {"requests_remaining": 0, "requests_reset_at": "2000-01-01T00:00:00Z"},
    ],
)
def test_inconclusive_window(snapshot: dict[str, Any]) -> None:
    """Do not infer exhaustion when a reset is missing, expired or unrelated."""
    from datetime import UTC, datetime

    from preloop.services.flow_model_fallbacks import exhausted

    assert not exhausted(datetime.now(UTC), snapshot)


def test_native_sse_error_before_content(gateway: Any) -> None:
    """An error in the first Responses event can arrive under HTTP 200."""
    import httpx

    service, rows, _, _ = gateway
    rows[0].meta_data = {
        "gateway": {
            "enabled": True,
            "model_alias": "primary",
            "responses_api": "native",
        }
    }
    service.upstream_backend.completion.return_value = answer(True)

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text='data: {"type":"response.created"}\n\ndata: {"type":"response.failed","response":{"error":{"code":"insufficient_quota"}}}\n\n',
        )

    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as client,
        patch(
            "preloop.services.openai_gateway._openai_passthrough_http_client",
            return_value=client,
        ),
    ):
        events = "".join(invoke(service, "response", True))
    assert "response.failed" not in events
    assert "ok" in events
    assert service.upstream_backend.completion.call_count == 1


def test_answer_after_request_refusal(gateway: Any, db_session: Session) -> None:
    """The next valid request can finish the move after an invalid request."""
    service, _, run, _ = gateway
    call = service.upstream_backend.completion
    call.side_effect = [ProviderError(402), ProviderError(400), answer(False)]
    with pytest.raises(ModelGatewayAPIError):
        invoke(service, "response", False)
    assert decision(db_session, run)["answered"] is None
    invoke(service, "response", False)
    assert decision(db_session, run)["answered"]["model"] == "backup"
    assert call.call_count == 3


def test_sticky_does_not_redirect_auxiliary_alias(gateway: Any) -> None:
    """An explicit request to a different alias still uses normal authorization."""
    service, _, _, _ = gateway
    call = service.upstream_backend.completion
    call.side_effect = [ProviderError(402), answer(False), answer(False)]
    invoke(service, "response", False)
    service.create_response({"model": "reserve", "input": "hi"})
    assert call.call_args.kwargs["model"] == "openai/reserve"


def test_subscription_revocation(gateway: Any, db_session: Session) -> None:
    """An opted-in subscription must still belong to this flow at dispatch."""
    from preloop.services.model_routing import (
        ModelRoutingError,
        validate_model_fallbacks,
    )
    from tests.services.test_subscription_owner_flow_use import (
        _agent,
        _subscription_model,
    )

    service, rows, _, flow = gateway
    owner = service.auth_context.user
    agent = _agent(db_session, flow.account_id, owner.id, "example")
    model = _subscription_model(db_session, flow.account_id, agent)
    config = {
        "model_fallbacks": {"version": 1, "models": [str(model.id), str(rows[2].id)]}
    }

    def validate() -> None:
        validate_model_fallbacks(
            db_session,
            config,
            account_id=flow.account_id,
            creator_id=owner.id,
            ai_model_id=flow.ai_model_id,
            agent_type=flow.agent_type,
        )

    with pytest.raises(ModelRoutingError, match="Use from my flows"):
        validate()
    crud_ai_model.set_owner_flow_use(db_session, db_obj=model, user_id=owner.id)
    validate()
    flow.created_by_user_id = owner.id
    flow.agent_config = config
    run = new_run(db_session, flow)
    key = runtime_key(db_session, flow, run)
    fresh = GeminiGatewayService(
        db_session, ModelGatewayAuthContext(token="test", user=owner, api_key=key)
    )
    fresh.upstream_backend = MagicMock()
    assert str(model.id) in fresh._authorized_model_ids(fresh._get_account_models())
    crud_ai_model.set_owner_flow_use(db_session, db_obj=model, user_id=None)
    fresh.upstream_backend.completion.side_effect = [ProviderError(402), answer(False)]
    with patch.object(fresh, "_create_openai_codex_response") as subscription:
        invoke(fresh, "response", False)
        subscription.assert_not_called()
    assert decision(db_session, run)["skipped"][1]["reason"] == "model_not_authorized"


@pytest.mark.parametrize("stream", [False, True])
def test_request_session_boundaries(
    gateway: Any, db_session: Session, stream: bool
) -> None:
    """Production workers release ORM state between attempts and before SSE."""
    service, _, run, _ = gateway
    fresh = GeminiGatewayService(db_session, service.auth_context, owns_db_session=True)
    fresh.upstream_backend = MagicMock()
    call = fresh.upstream_backend.completion
    call.side_effect = [ProviderError(402), answer(stream)]
    invoke(fresh, "response", stream)
    assert decision(db_session, run)["answered"]["model"] == "backup"
    usage = crud_api_usage.get(db_session, id=fresh.last_usage_id)
    assert usage and usage.model_alias == "backup"


@pytest.mark.parametrize(
    "protocol", ["chat_completion", "message", "response", "gemini"]
)
@pytest.mark.parametrize("stream", [True, False])
def test_primary_allowlist_never_authorizes_backup(
    gateway: Any, db_session: Session, protocol: str, stream: bool
) -> None:
    """The wire spelling of the primary cannot grant access to the backup."""
    from tests.integration.test_gateway_e2e import _set_allowed_models

    service, _, _, flow = gateway
    _set_allowed_models(
        db_session,
        flow.account_id,
        service.auth_context.api_key,
        ["primary", "reserve"],
    )
    call = service.upstream_backend.completion
    call.side_effect = [ProviderError(402), answer(stream)]
    with pytest.raises(ModelGatewayAPIError) as denial:
        invoke(service, protocol, stream)
    assert denial.value.status_code == 403
    assert call.call_count == 1


@pytest.mark.parametrize("configured", [True, False])
def test_label_primary_and_empty_list(
    gateway: Any, db_session: Session, configured: bool
) -> None:
    """A label replaces the primary. An empty list leaves its failure intact."""
    service, rows, _, flow = gateway
    flow.agent_config = {
        "model_by_label": [{"label": "review", "ai_model_id": str(rows[2].id)}],
        "model_fallbacks": {
            "version": 1,
            "models": [str(rows[1].id)] if configured else [],
        },
    }
    details = prepare_execution_routing(
        db_session, flow, {"payload": {"labels": ["review"]}}
    )
    run = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate.model_validate(
            {"flow_id": flow.id, "status": "RUNNING", "trigger_event_details": details}
        ),
    )
    key = runtime_key(db_session, flow, run)
    fresh = GeminiGatewayService(
        db_session,
        ModelGatewayAuthContext(
            token="test", user=service.auth_context.user, api_key=key
        ),
    )
    fresh.upstream_backend = MagicMock()
    call = fresh.upstream_backend.completion
    call.side_effect = [ProviderError(402), answer(False)]
    payload = {"model": "reserve", "input": "hi"}
    if configured:
        fresh.create_response(payload)
        assert [c.kwargs["model"] for c in call.call_args_list] == [
            "openai/reserve",
            "anthropic/backup",
        ]
        assert decision(db_session, run)["skipped"][0]["ai_model_id"] == str(rows[2].id)
    else:
        with pytest.raises(ModelGatewayAPIError) as failure:
            fresh.create_response(payload)
        assert failure.value.upstream_status == 402
        assert call.call_count == 1
        assert "model_fallbacks" not in (key.context_data or {})


def test_switched_turn_keeps_one_live_request_id(
    gateway: Any, db_session: Session
) -> None:
    """The live console pairs one start with the answer, including sticky turns."""
    service, _, _, _ = gateway
    service.upstream_backend.completion.side_effect = [
        ProviderError(402),
        answer(False),
        answer(False),
    ]
    ids = []
    for _turn in range(2):
        with patch(
            "preloop.services.openai_gateway._emit_account_event_nonblocking"
        ) as emit:
            invoke(service, "response", False)
        starts = [
            call.args[0]["payload"]["gateway_request_id"]
            for call in emit.call_args_list
            if call.args[0]["type"] == "model_gateway_request_started"
        ]
        usage = crud_api_usage.get(db_session, id=service.last_usage_id)
        assert usage and usage.meta_data
        assert starts == [usage.meta_data["gateway_request_id"]]
        ids.extend(starts)
    assert ids[0] != ids[1]
