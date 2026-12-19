"""Private Responses route and outbound wire tests with synthetic identities."""

import io
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4
from urllib.error import HTTPError
from email.message import Message

import pytest
from starlette.requests import Request

from preloop.api.endpoints import openai_gateway as api
from preloop.services import private_review
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.openai_gateway import OpenAIGatewayService

ALIAS = "openai/synthetic"


@pytest.fixture
def bound(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[OpenAIGatewayService, SimpleNamespace]:
    """Supply a real service with a synthetic authorized inventory."""
    account = uuid4()
    auth = ModelGatewayAuthContext(
        token="fixture",
        user=SimpleNamespace(id=uuid4(), account_id=account),
        api_key=SimpleNamespace(id=uuid4(), account_id=account, context_data={}),
    )
    model = SimpleNamespace(
        account_id=account,
        id=uuid4(),
        provider_name="openai-codex",
        model_identifier="synthetic",
        api_endpoint="https://chatgpt.com/backend-api/codex",
        endpoint_type="direct",
        runner_id=None,
        credential_type="oauth_openai_codex",
        credentials_secret_id=uuid4(),
        credentials_version=1,
        meta_data={"gateway": {"enabled": True, "model_alias": ALIAS}},
        model_parameters={},
    )
    service = OpenAIGatewayService(MagicMock(), auth)
    monkeypatch.setattr(service, "_get_account_models", lambda: [model])
    monkeypatch.setattr(service, "_authorized_model_ids", lambda _: {str(model.id)})
    monkeypatch.setattr(service, "_subject_model_allowlists", lambda: [])
    facts = service.private_review_preflight(ALIAS)
    assert str(model.credentials_secret_id) not in repr(facts)
    assert facts["store"] is facts["fallback"] is facts["zdr_verified"] is False
    assert facts["operator_notes"] is False
    service.private_review_pin = facts["pin"]
    return service, model


@pytest.mark.parametrize(
    "change",
    [
        {"account_id": None},
        {"provider_name": "openai"},
        {"credentials_version": 2},
        {"credentials_secret_id": uuid4()},
        {"model_identifier": "another"},
        {"api_endpoint": "https://other.invalid"},
        {"runner_id": uuid4()},
        {"id": uuid4()},
        {"meta_data": {}},
    ],
)
def test_route_change_blocks_before_dispatch(
    bound: tuple[OpenAIGatewayService, SimpleNamespace], change: dict[str, Any]
) -> None:
    service, model = bound
    vars(model).update(change)
    with (
        patch.object(private_review, "dispatch") as dispatch,
        patch.object(service, "_call_litellm") as other,
        pytest.raises(ModelGatewayAPIError, match="Private review"),
    ):
        service.create_response({"model": ALIAS, "input": "fixture"})
    dispatch.assert_not_called()
    other.assert_not_called()


def test_identity_and_alias_are_exact(
    bound: tuple[OpenAIGatewayService, SimpleNamespace],
) -> None:
    service, model = bound
    with pytest.raises(ModelGatewayAPIError):
        service.private_review_preflight("synthetic")
    with (
        patch.object(service, "_get_account_models", return_value=[model, model]),
        pytest.raises(ModelGatewayAPIError),
    ):
        service.private_review_preflight(ALIAS)
    service.auth_context.api_key.id = uuid4()
    with pytest.raises(ModelGatewayAPIError):
        service._resolve_requested_model(ALIAS, provider="openai")
    service.auth_context.api_key.context_data["flow_execution_id"] = str(uuid4())
    with pytest.raises(ModelGatewayAPIError):
        service.private_review_preflight(ALIAS)


@pytest.mark.parametrize(
    "pins,payload",
    [
        ([], {}),
        (["x"], {}),
        (["a" * 64] * 2, {}),
        (["a" * 64], {"tools": [{"type": "web_search"}]}),
        (["a" * 64], {"store": True}),
        (["a" * 64], {"tool_choice": {"type": "web_search"}}),
        (["a" * 64], {"background": True}),
    ],
)
def test_private_endpoint_fails_closed(
    pins: list[str],
    payload: dict[str, Any],
    bound: tuple[OpenAIGatewayService, SimpleNamespace],
) -> None:
    request = Request(
        {
            "type": "http",
            "headers": [(b"x-preloop-review-pin", v.encode()) for v in pins],
        }
    )
    service, _ = bound
    with (
        patch.object(api, "OpenAIGatewayService", return_value=service),
        patch(
            "preloop.services.openai_gateway.crud_api_usage.log_gateway_request"
        ) as log,
        patch.object(private_review, "dispatch") as dispatch,
        pytest.raises(ModelGatewayAPIError) as caught,
    ):
        api.private_review_response(
            request, {**payload, "input": "hidden"}, auth_context=service.auth_context
        )
    dispatch.assert_not_called()
    log.assert_called_once()
    assert log.call_args.kwargs["status_code"] == 403
    assert "hidden" not in repr(log.call_args.kwargs)
    assert log.call_args.kwargs["meta_data"] == {
        "gateway_request_id": caught.value.response_headers()[
            "X-Preloop-Gateway-Request-Id"
        ],
        "route_snapshot": {"private_review": True},
        "transport_attempts": 0,
    }
    if pins:
        with pytest.raises(ModelGatewayAPIError):
            api.create_response(request, payload)


@pytest.mark.parametrize(
    "stream, refresh", [(False, False), (True, False), (True, True)]
)
def test_pinned_codex_http(
    bound: tuple[OpenAIGatewayService, SimpleNamespace], stream: bool, refresh: bool
) -> None:
    """Capture the actual outbound body for both Responses shapes."""
    service, model = bound
    request = Request(
        {
            "type": "http",
            "headers": [
                (b"x-preloop-review-pin", str(service.private_review_pin).encode())
            ],
        }
    )
    with (
        patch.object(api, "OpenAIGatewayService", return_value=service),
        patch.object(service, "_check_budget", return_value=None) as budget,
        patch.object(service, "_record_gateway_request"),
        patch.object(service, "_emit_gateway_request_started"),
        patch("preloop.services.operator_notes.deliver_gateway_notes") as notes,
        patch.object(service, "_create_openai_codex_response_ws") as ws,
        patch("preloop.services.openai_gateway.get_secret_service") as secret,
        patch.object(
            private_review,
            "dispatch",
            return_value=io.BytesIO(
                b'data: {"type":"response.completed","response":{"id":"fixture","output":[],"output_text":"OK"}}\n\n'
            ),
        ) as dispatch,
    ):
        secret.return_value.resolve_ai_model_credentials.return_value = SimpleNamespace(
            value="fixture",
            credential_type=model.credential_type,
            payload={"account_id": "fixture"},
            secret_reference_id=model.credentials_secret_id,
        )
        service._private_dispatches = 99
        if refresh:
            expired = HTTPError(
                "https://chatgpt.com/backend-api/codex/responses",
                401,
                "Expired",
                Message(),
                io.BytesIO(b"token_expired"),
            )
            dispatch.side_effect = [expired, dispatch.return_value]
            resolver = secret.return_value.resolve_ai_model_credentials
            resolver.side_effect = [
                resolver.return_value,
                SimpleNamespace(
                    **{**vars(resolver.return_value), "value": "new-fixture"}
                ),
            ]
        response = api.private_review_response(
            request,
            {"model": ALIAS, "input": "fixture", "stream": stream},
            auth_context=service.auth_context,
        )
        assert (
            response.headers["X-Preloop-Gateway-Request-Id"]
            == service._gateway_request_id
        )
        assert response.headers["Cache-Control"] == "no-store"
        budget.assert_called_once()
        notes.assert_not_called()
        ws.assert_not_called()
        assert (
            dispatch.call_count == service._private_dispatches == (2 if refresh else 1)
        )
        req = dispatch.call_args.args[0]
        assert req.full_url == "https://chatgpt.com/backend-api/codex/responses"
        body = json.loads(req.data)
        assert body["store"] is False and body["model"] == "synthetic"
        assert service.private_review_pin not in repr(req.headers)
        assert not body.get("tools")


def test_resolved_secret_must_match(
    bound: tuple[OpenAIGatewayService, SimpleNamespace],
) -> None:
    service, model = bound
    with (
        patch("preloop.services.openai_gateway.get_secret_service") as secret,
        pytest.raises(ModelGatewayAPIError, match="Private review"),
    ):
        secret.return_value.resolve_ai_model_credentials.return_value = SimpleNamespace(
            credential_type=model.credential_type, secret_reference_id=uuid4()
        )
        service._resolve_openai_codex_credentials(model)


def test_private_preflight_does_not_dispatch(
    bound: tuple[OpenAIGatewayService, SimpleNamespace],
) -> None:
    service, _ = bound
    with (
        patch.object(api, "OpenAIGatewayService", return_value=service),
        patch.object(private_review, "dispatch") as dispatch,
    ):
        response = api.private_review_preflight(ALIAS)
    facts = json.loads(response.body)
    assert response.headers["Cache-Control"] == "no-store"
    assert facts["pin"] == service.private_review_pin
    assert facts["credential_reference"].startswith("cred-")
    assert facts["alias"] == ALIAS
    dispatch.assert_not_called()


def test_no_chat_fallback(bound: tuple[OpenAIGatewayService, SimpleNamespace]) -> None:
    service, _ = bound
    with (
        patch.object(service, "_check_budget", return_value=None),
        patch.object(service, "_record_gateway_request"),
        patch.object(service, "_emit_gateway_request_started"),
        patch.object(service, "_create_openai_codex_response", return_value=None),
        patch.object(service, "_call_litellm") as other,
        pytest.raises(ModelGatewayAPIError, match="Private review"),
    ):
        service.create_response({"model": ALIAS, "input": "fixture"})
    other.assert_not_called()


def test_private_transport_rejects_redirects() -> None:
    from urllib.request import Request as HTTPRequest

    req = HTTPRequest(
        "https://chatgpt.com/backend-api/codex/responses", data=b"fixture"
    )
    headers = Message()
    headers["Location"] = "https://elsewhere.invalid/"
    with (
        patch(
            "urllib.request.HTTPSHandler.https_open",
            return_value=SimpleNamespace(
                code=307, msg="redirect", info=lambda: headers
            ),
        ) as transport,
        pytest.raises(ModelGatewayAPIError, match="Private review"),
    ):
        private_review.dispatch(req)
    transport.assert_called_once()


def test_managed_actor_binding(
    bound: tuple[OpenAIGatewayService, SimpleNamespace],
) -> None:
    from preloop.models.crud.managed_agent_auth import ManagedAgentPrincipal
    from dataclasses import replace

    service, model = bound
    auth = service.auth_context
    auth.api_key.user_id = None
    auth.api_key.name = "synthetic"
    agent = ManagedAgentPrincipal(
        account_id=model.account_id,
        principal_id=uuid4(),
        created_by_user_id=None,
        username="synthetic",
        _auth_api_key=auth.api_key,
    )
    service.auth_context = auth = replace(auth, user=agent)
    facts = service.private_review_preflight(ALIAS)
    assert private_review.describe(auth.snapshot(), model, facts["pin"]) == facts
    auth = replace(auth, user=replace(agent, principal_id=uuid4()))
    with pytest.raises(ModelGatewayAPIError):
        private_review.describe(auth.snapshot(), model, facts["pin"])


@pytest.mark.parametrize("stream", [False, True])
def test_stale_route_receipt(
    bound: tuple[OpenAIGatewayService, SimpleNamespace], stream: bool
) -> None:
    service, model = bound
    model.credentials_version += 1
    request = Request(
        {
            "type": "http",
            "headers": [
                (b"x-preloop-review-pin", str(service.private_review_pin).encode())
            ],
        }
    )
    with (
        patch.object(api, "OpenAIGatewayService", return_value=service),
        patch(
            "preloop.services.openai_gateway.crud_api_usage.log_gateway_request"
        ) as log,
        patch.object(private_review, "dispatch") as dispatch,
        pytest.raises(ModelGatewayAPIError),
    ):
        api.private_review_response(
            request,
            {"model": ALIAS, "stream": stream, "input": "hidden"},
            auth_context=service.auth_context,
        )
    dispatch.assert_not_called()
    log.assert_called_once()
    assert log.call_args.kwargs["meta_data"]["transport_attempts"] == 0
    assert "hidden" not in repr(log.call_args.kwargs)
