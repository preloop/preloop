"""Contract tests for the subscription model catalog request."""

from typing import Any

import httpx
import pytest

from preloop.services.codex_discovery import fetch_codex_catalog
from preloop.services.model_gateway_errors import ModelGatewayAPIError


@pytest.mark.parametrize("status", [200, 302, 401, 503])
def test_upstream_catalog_uses_bound_subscription(
    status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    models = [{"slug": "gpt-6.3-astra", "visibility": "list"}]

    def respond(request: httpx.Request) -> httpx.Response:
        assert (
            request.url
            == "https://chatgpt.com/backend-api/codex/models?client_version=0.177.1"
        )
        assert request.headers["authorization"] == "Bearer subscription-token"
        assert request.headers["chatgpt-account-id"] == "subscription-account"
        return httpx.Response(
            status, headers={"Location": "https://example.com"}, json={"models": models}
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(httpx, "stream", client.stream)
        if status == 200:
            assert (
                fetch_codex_catalog(
                    "0.177.1", "subscription-token", "subscription-account"
                )
                == models
            )
        else:
            with pytest.raises(ModelGatewayAPIError) as error:
                fetch_codex_catalog(
                    "0.177.1", "subscription-token", "subscription-account"
                )
            assert error.value.status_code == 502


@pytest.mark.parametrize("payload", [[], {}, {"models": ["invalid"]}])
def test_upstream_catalog_rejects_malformed_response(
    payload: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json=payload))
    with httpx.Client(transport=transport) as client:
        monkeypatch.setattr(httpx, "stream", client.stream)
        with pytest.raises(ModelGatewayAPIError, match="temporarily unavailable"):
            fetch_codex_catalog("0.177.1", "subscription-token", "subscription-account")
