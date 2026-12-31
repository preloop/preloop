"""Bedrock tool forwarding through the real LiteLLM Converse adapter."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
import pytest
from litellm.llms.bedrock.base_aws_llm import BaseAWSLLM

from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.openai_gateway import OpenAIGatewayService
from preloop.services.subject_governance import (
    SUBJECT_TYPE_API_KEYS,
    set_subject_governance,
)


@pytest.mark.parametrize("profile", ["global.amazon.ergo-1.0", "us.amazon.ergo-1.0"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("choice", [None, "auto", "required", "none"])
def test_ergo_converse_tools(profile: str, stream: bool, choice: str | None) -> None:
    """Capture the serialized request after LiteLLM parameter filtering."""
    service = OpenAIGatewayService(
        MagicMock(),
        ModelGatewayAuthContext(
            token="token",
            user=SimpleNamespace(id="user-1", account_id="account-1", is_active=True),
            api_key=SimpleNamespace(
                id="key-1", account_id="account-1", context_data={}
            ),
        ),
    )
    model = SimpleNamespace(
        provider_name="bedrock",
        model_identifier=profile,
        api_endpoint=None,
        meta_data={"provider_runtime": {"region": "eu-central-1"}},
    )
    schema = {
        "type": "object",
        "properties": {"parcel": {"type": "string"}},
        "required": ["parcel"],
    }
    function = {
        "name": "lookup_parcel",
        "description": "Look up a parcel",
        "parameters": schema,
    }
    tools = [{"type": "function", "function": function}]
    if choice == "auto":
        tools.append({"type": "function", "function": {**function, "name": "blocked"}})
    metadata = set_subject_governance(
        {},
        subject_type=SUBJECT_TYPE_API_KEYS,
        subject_id="key-1",
        config={"tool_enabled_overrides": {"blocked": False}},
    )
    with (
        patch(
            "preloop.services.openai_gateway.get_cached_account_meta_data",
            return_value=metadata,
        ),
        patch("preloop.services.openai_gateway.get_secret_service") as secrets,
        patch.object(BaseAWSLLM, "get_credentials", side_effect=AssertionError),
        patch.object(httpx.HTTPTransport, "handle_request") as transport,
    ):
        secrets.return_value.resolve_ai_model_credentials.return_value = (
            SimpleNamespace(credential_type="api_key", value="synthetic-key")
        )
        transport.return_value = (
            httpx.Response(
                200,
                content=b"",
                headers={"content-type": "application/vnd.amazon.eventstream"},
            )
            if stream
            else httpx.Response(
                200,
                json={
                    "output": {
                        "message": {"role": "assistant", "content": [{"text": "OK"}]}
                    },
                    "stopReason": "end_turn",
                    "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
                    "metrics": {"latencyMs": 1},
                },
            )
        )
        response = service._call_litellm(
            model,
            messages=[{"role": "user", "content": "Look up parcel ABC"}],
            payload={
                "tools": tools,
                **({"tool_choice": choice} if choice else {}),
            },
            provider="openai",
            stream=stream,
        )
        if stream:
            response.completion_stream.close()
    transport.assert_called_once()
    request = transport.call_args.args[0]
    assert request.url.path == f"/model/{profile}/" + (
        "converse-stream" if stream else "converse"
    )
    assert request.headers["Authorization"] == "Bearer synthetic-key"
    body = json.loads(request.content)
    if choice == "none":
        assert "toolConfig" not in body
        return
    if choice == "auto":
        assert body["toolConfig"]["toolChoice"] == {"auto": {}}
    if choice == "required":
        assert body["toolConfig"]["toolChoice"] == {"any": {}}
    assert body["toolConfig"]["tools"] == [
        {
            "toolSpec": {
                "name": "lookup_parcel",
                "description": "Look up a parcel",
                "inputSchema": {"json": schema},
            }
        }
    ]
