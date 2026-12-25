"""Simulate approved and prohibited routes without external model calls."""

from datetime import datetime, timezone
import json
from types import SimpleNamespace
from typing import Any, NamedTuple
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.base import CRUDBase
from preloop.services import review_privacy
from preloop.services.flow_review_privacy import execution_zdr_route
from preloop.services.gateway_execution import GatewayApiKeySnapshot
from preloop.services.model_gateway_auth import NO_BEARER_TOKEN, ModelGatewayAuthContext
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.model_routing import prepare_execution_routing
from preloop.services.openai_gateway import OpenAIGatewayService


def model() -> SimpleNamespace:
    """Supply only synthetic model and account facts."""
    return SimpleNamespace(
        id=uuid4(),
        account_id=uuid4(),
        provider_name="openrouter",
        model_identifier="example/model-20261001",
        api_endpoint="https://openrouter.ai/api/v1",
        credentials_secret_id=uuid4(),
        credentials_version=1,
        credential_type="api_key",
        endpoint_type="direct",
        meta_data={"gateway": {"enabled": True}},
        model_parameters={
            "provider": {
                "only": ["host-a", "host-b"],
                "zdr": True,
                "allow_fallbacks": False,
                "data_collection": "deny",
            }
        },
    )


def gateway(m: SimpleNamespace) -> OpenAIGatewayService:
    context = {
        "flow_execution_id": str(uuid4()),
        "ai_model_id": str(m.id),
        "zdr_route": review_privacy.strict_route_fingerprint(m, m.account_id),
    }
    return OpenAIGatewayService(
        MagicMock(),
        ModelGatewayAuthContext(
            token="synthetic",
            user=SimpleNamespace(id=uuid4(), account_id=m.account_id),
            api_key=SimpleNamespace(
                context_data=context, id=uuid4(), account_id=m.account_id
            ),
        ),
    )


class ReviewRequest(NamedTuple):
    """Keep the original execution independent of the model under test."""

    service: OpenAIGatewayService
    model: SimpleNamespace
    execution: models.FlowExecution


@pytest.fixture
def review_request(db_session: Session, test_user: models.User) -> ReviewRequest:
    """Admit an ordinary review and bind its identity without issuing a token."""
    m = model()
    m.account_id = test_user.account_id
    m.meta_data["gateway"]["model_alias"] = "test"
    # Only the reference and its generation participate in route approval.
    CRUDBase(models.SecretReference).create(
        db_session,
        obj_in=dict(
            id=m.credentials_secret_id,
            account_id=m.account_id,
            name="Review",
            backend_type="synthetic",
            secret_kind="ai_model_credentials",
        ),
        commit=False,
    )
    saved = CRUDBase(models.AIModel).create(
        db_session,
        obj_in=dict(
            id=m.id,
            account_id=m.account_id,
            name="Review",
            provider_name=m.provider_name,
            model_identifier=m.model_identifier,
            api_endpoint=m.api_endpoint,
            credentials_secret_id=m.credentials_secret_id,
            model_parameters=m.model_parameters,
            meta_data=m.meta_data,
        ),
        commit=False,
    )
    route = review_privacy.strict_route_fingerprint(m, test_user.account_id)
    flow = CRUDBase(models.Flow).create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id,
            created_by_user_id=test_user.id,
            name="Review",
            prompt_template="Synthetic",
            agent_type="codex",
            runner_pool="server",
            ai_model_id=saved.id,
            agent_config={
                "native_result": True,
                "require_zdr": True,
                "zdr_route": route,
            },
        ),
        commit=False,
    )
    details = prepare_execution_routing(db_session, flow, {})
    assert execution_zdr_route(details) == route
    execution = CRUDBase(models.FlowExecution).create(
        db_session,
        obj_in=dict(flow_id=flow.id, status="RUNNING", trigger_event_details=details),
        commit=False,
    )
    context = {
        "flow_id": str(flow.id),
        "flow_execution_id": str(execution.id),
        "runtime_principal": {
            "type": "flow_execution",
            "id": str(execution.id),
            "user_id": str(test_user.id),
        },
        "ai_model_id": str(saved.id),
        "zdr_route": route,
    }
    key = GatewayApiKeySnapshot(
        id=uuid4(),
        account_id=test_user.account_id,
        user_id=test_user.id,
        name="Review",
        context_json=json.dumps(context),
    )
    auth = ModelGatewayAuthContext(token=NO_BEARER_TOKEN, user=test_user, api_key=key)
    return ReviewRequest(OpenAIGatewayService(db_session, auth), m, execution)


@pytest.mark.parametrize(
    "change",
    [
        {"account_id": None},
        {"account_id": uuid4()},
        {"api_endpoint": "https://openrouter.ai@other.example.com/api/v1"},
        {"provider_name": "deepseek"},
        {"credentials_version": 2},
        {"credentials_secret_id": uuid4()},
        {"model_identifier": "openrouter/auto"},
        {"model_identifier": "example/other"},
        {"endpoint_type": "runner"},
        {"model_parameters": {}},
        {
            "meta_data": {
                "gateway": {"enabled": True, "url": "https://other.example.com"}
            }
        },
    ],
)
def test_drift_prevents_dispatch(
    change: dict[str, Any], review_request: ReviewRequest
) -> None:
    """Reject changed model facts before budget, credentials or any dispatch."""
    service, m, _ = review_request
    resolve = service._resolve_requested_model_row

    def changed_row(*args: Any, **kwargs: Any) -> SimpleNamespace:
        """Apply drift after authorization, even for a change of account."""
        selected = resolve(*args, **kwargs)
        assert selected.id == m.id
        return SimpleNamespace(**(vars(m) | change))

    with patch.object(service, "_resolve_requested_model_row", side_effect=changed_row):
        assert_drift_denied(service)


def test_saved_policy_drift_prevents_dispatch(
    db_session: Session, review_request: ReviewRequest
) -> None:
    """A valid but different provider list cannot replace the admitted route."""
    service, m, _ = review_request
    registry = CRUDBase(models.AIModel)
    saved = registry.get(
        db_session, id=m.id, account_id=str(service.auth_context.account_id)
    )
    assert saved is not None
    policy = {**m.model_parameters["provider"], "only": ["host-b"]}
    registry.update(
        db_session,
        db_obj=saved,
        obj_in={"model_parameters": {"provider": policy}},
        commit=False,
    )
    assert_drift_denied(service)


def assert_drift_denied(service: OpenAIGatewayService) -> None:
    """Require a terminal privacy refusal before any fallback or dispatch."""
    with (
        patch.object(service, "_check_budget") as budget,
        patch("preloop.services.openai_gateway.get_secret_service") as secret,
        patch.object(service.upstream_backend, "completion") as complete,
        patch.object(httpx.HTTPTransport, "handle_request") as send,
        patch.object(review_privacy.logger, "info") as audit,
    ):
        with pytest.raises(ModelGatewayAPIError) as err:
            service.create_response({"model": "test", "input": "Synthetic"})
        assert err.value.code == "review_route_denied" and err.value.terminal
        assert err.value.status_code == 403 and err.value.origin == "gateway"
        budget.assert_not_called()
        secret.assert_not_called()
        complete.assert_not_called()
        send.assert_not_called()
        audit.assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("zdr", False),
        ("allow_fallbacks", True),
        ("only", []),
        ("data_collection", "allow"),
    ],
)
def test_incomplete_policy_is_refused(field: str, value: object) -> None:
    m = model()
    m.model_parameters["provider"][field] = value
    with pytest.raises(ValueError):
        review_privacy.strict_route_fingerprint(m, m.account_id)


def test_no_auxiliary_requests(review_request: ReviewRequest) -> None:
    """Check that the approved route itself refuses auxiliary requests."""
    service = review_request.service
    with patch(
        "preloop.services.openai_gateway.crud_api_usage.count_successful_gateway_calls_for_session"
    ) as lookup:
        service._maybe_refresh_runtime_session_summary(
            runtime_session=SimpleNamespace(),
            usage=SimpleNamespace(status_code=200),
            request_payload={},
            response_payload={},
            observed_at=datetime.now(timezone.utc),
        )
        lookup.assert_not_called()
    with pytest.raises(ModelGatewayAPIError) as err:
        service.create_embedding({"model": "other", "input": "synthetic"})
    assert err.value.code == "review_route_denied" and err.value.terminal
    with pytest.raises(ModelGatewayAPIError) as err:
        service._resolve_requested_model("other", provider="anthropic")
    assert err.value.code == "review_route_denied" and err.value.terminal


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("tamper,retry", [(False, False), (True, False), (False, True)])
def test_real_adapter_checks_wire(
    stream: bool,
    tamper: bool,
    retry: bool,
    monkeypatch: pytest.MonkeyPatch,
    review_request: ReviewRequest,
) -> None:
    """Check the final serialized request at an inert transport boundary."""
    service, m, execution = review_request
    sent: list[httpx.Request] = []
    original_urls: list[str] = []
    original = httpx.Client.build_request

    def change_destination(
        client: httpx.Client, *args: Any, **kwargs: Any
    ) -> httpx.Request:
        request = original(client, *args, **kwargs)
        original_urls.append(str(request.url))
        request.url = httpx.URL("https://other.example.com/chat/completions")
        return request

    if tamper:
        monkeypatch.setattr(httpx.Client, "build_request", change_destination)

    def send(_transport: object, request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if retry and len(sent) == 1:
            return httpx.Response(502, json={"error": {"message": "synthetic"}})
        result = {
            "id": "gen-test",
            "provider": "Host A",
            "model": m.model_identifier,
            "created": 1,
            "object": "chat.completion.chunk" if stream else "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "delta" if stream else "message": {
                        "role": "assistant",
                        "content": "Done",
                    },
                }
            ],
            "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
        }
        if stream:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content="data: " + json.dumps(result) + "\n\ndata: [DONE]\n\n",
            )
        return httpx.Response(200, json=result)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    with (
        patch.object(service, "_check_budget", return_value=None),
        patch.object(service, "_record_gateway_request"),
        patch.object(service, "_emit_gateway_request_started"),
        patch("preloop.services.openai_gateway.get_secret_service") as secret,
        patch(
            "preloop.services.ai_model_provider._resolve_endpoint_host", return_value=[]
        ),
        patch(
            "preloop.services.openai_gateway._upstream_retry_max_attempts",
            return_value=2 if retry else 1,
        ),
        patch("preloop.services.openai_gateway._sleep_before_upstream_retry"),
        patch.object(review_privacy.logger, "info") as audit,
    ):
        secret.return_value.resolve_ai_model_credentials.return_value = SimpleNamespace(
            credential_type="api_key",
            value="synthetic",
            secret_reference_id=m.credentials_secret_id,
        )
        payload = {
            "input": "Synthetic",
            "model": "test",
            "provider": {"only": ["other"]},
            "extra_body": {"models": ["alternate/model"]},
        }
        if tamper:
            with pytest.raises(ModelGatewayAPIError) as err:
                if stream:
                    list(service.stream_response(payload))
                else:
                    service.create_response(payload)
            assert original_urls == [m.api_endpoint + "/chat/completions"]
            assert err.value.status_code == 403 and err.value.terminal
            assert not sent
            audit.assert_not_called()
            return
        if stream:
            list(service.stream_response(payload))
        else:
            service.create_response(payload)
    assert len(sent) == (2 if retry else 1)
    assert service._strict_dispatches is not None
    assert service._strict_dispatches.count == len(sent)
    assert [args[0] % args[1:] for args, _ in audit.call_args_list] == [
        f"strict_review_dispatch execution_id={execution.id} "
        f"gateway_request_id={service._gateway_request_id} attempt={n}"
        for n in range(1, len(sent) + 1)
    ]
    for request in sent:
        assert request.method == "POST"
        assert str(request.url) == m.api_endpoint + "/chat/completions"
        body = json.loads(request.content)
        assert body["model"] == m.model_identifier
        assert body["provider"] == m.model_parameters["provider"]
        assert "models" not in body
    assert service._last_upstream_generation_id == "gen-test"
    assert service._last_upstream_provider == "Host A"
    previous = service._gateway_request_id
    service._agent_reservation = uuid4()
    service._begin_request_accounting()
    assert service._agent_reservation is None
    assert service._strict_dispatches is None
    assert service._gateway_request_id != previous


def test_reject_invalid_dispatch_identity() -> None:
    with pytest.raises(ModelGatewayAPIError):
        review_privacy.StrictDispatches("synthetic-secret", uuid4().hex)
    with pytest.raises(ModelGatewayAPIError):
        review_privacy.StrictDispatches(uuid4(), None)


@pytest.mark.parametrize("private", [False, True])
def test_classifier_does_not_get_review_context(private: bool) -> None:
    from preloop.services import model_content_policy as policy

    m = model()
    service = gateway(m)
    if private:
        service.auth_context.api_key.context_data.clear()
        service.private_review_pin = "a" * 64
    rule = SimpleNamespace(enabled=True, classifier_name=lambda: "external")
    with (
        patch.object(
            policy,
            "load_gateway_policy_blocks",
            return_value=([rule], SimpleNamespace(rules=[])),
        ),
        patch.object(policy, "detector_config_from"),
        patch.object(policy, "_prepare_classifier_runtime") as prepare,
    ):
        with pytest.raises(ModelGatewayAPIError, match="privacy"):
            policy._load_gateway_policy_rules(
                service, ai_model=m, provider="openai", request_segments=lambda: []
            )
        prepare.assert_not_called()


def test_refuse_mismatched_resolved_credential() -> None:
    m = model()
    service = gateway(m)
    with patch("preloop.services.openai_gateway.get_secret_service") as secret:
        secret.return_value.resolve_ai_model_credentials.return_value = SimpleNamespace(
            credential_type="api_key", value="synthetic", secret_reference_id=uuid4()
        )
        with pytest.raises(ModelGatewayAPIError):
            service._build_completion_kwargs(
                m, messages=[], stream=False, payload={}, provider="openai"
            )


def test_no_redirect_or_fallback_even_if_adapter_alters_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    m = model()
    destination = m.api_endpoint + "/chat/completions"
    sent = []

    def redirect(_transport: object, request: httpx.Request) -> httpx.Response:
        sent.append(request.url)
        return httpx.Response(307, headers={"Location": "https://other.example.com/"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", redirect)
    kwargs = {
        "model": "openrouter/" + m.model_identifier,
        "api_key": "synthetic",
        "api_base": m.api_endpoint,
        "extra_body": m.model_parameters,
    }

    def complete(**options: Any) -> httpx.Response:
        return options["client"].client.post(
            destination, headers={"Authorization": "Bearer synthetic"}, json=body
        )

    dispatches = review_privacy.StrictDispatches(uuid4(), uuid4().hex)
    for override in (
        {"provider": {"zdr": False}},
        {"models": ["unapproved/model"]},
        {"model": "other/model"},
    ):
        body = {"model": m.model_identifier, **m.model_parameters, **override}
        with pytest.raises(ModelGatewayAPIError):
            review_privacy.checked_completion(
                complete, m, kwargs, lambda _: None, dispatches
            )
    assert not sent and dispatches.count == 0
    body = {"model": m.model_identifier, **m.model_parameters}
    response = review_privacy.checked_completion(
        complete, m, kwargs, lambda _: None, dispatches
    )
    assert dispatches.count == 1
    assert response.status_code == 307 and sent == [destination]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key", [None, SimpleNamespace(context_data={"zdr_route": "approved"})]
)
async def test_approval_summary_stays_local(key: object) -> None:
    from preloop.services import approval_summary

    with (
        patch("preloop.models.crud.crud_api_key.get", return_value=key),
        patch.object(
            approval_summary.crud_ai_model, "get_default_active_model"
        ) as default,
    ):
        result = await approval_summary.generate_approval_summary(
            MagicMock(),
            account_id=str(uuid4()),
            api_key_id=uuid4(),
            tool_name="example",
            tool_args={"argument": "synthetic"},
        )
        default.assert_not_called()
        assert result == approval_summary.fallback_approval_summary(
            "example", {"argument": "synthetic"}
        )


def test_summary_opt_out_skips_default_model_without_strict_route() -> None:
    service = gateway(model())
    context = service.auth_context.api_key.context_data
    context.pop("zdr_route")
    context["disable_session_summaries"] = True
    assert review_privacy.strict_context(service.auth_context) is None
    with patch(
        "preloop.services.openai_gateway.crud_api_usage.count_successful_gateway_calls_for_session",
        return_value=0,
    ) as lookup:
        for disabled in (True, False):
            context["disable_session_summaries"] = disabled
            service._maybe_refresh_runtime_session_summary(
                runtime_session=SimpleNamespace(id=uuid4()),
                usage=SimpleNamespace(status_code=200),
                request_payload={},
                response_payload={},
                observed_at=datetime.now(timezone.utc),
            )
            assert lookup.call_count == int(not disabled)
