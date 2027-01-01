"""A model request is not sent when its disabled tools cannot be determined."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.openai_gateway import OpenAIGatewayService

GATEWAY = "preloop.services.openai_gateway"
TOOLS = [
    {"name": "shell", "input_schema": {}},
    {"name": "read_file", "input_schema": {}},
]


def service(api_key: bool = True) -> OpenAIGatewayService:
    """A gateway for one caller."""
    key = SimpleNamespace(id="key", context_data={}) if api_key else None
    return OpenAIGatewayService(
        MagicMock(), SimpleNamespace(api_key=key, account_id="account", user=None)
    )


def strip(gateway: OpenAIGatewayService, path: str, payload: dict[str, Any]) -> Any:
    """Run one of the three ways a request reaches a model."""
    if path == "translated":
        return gateway._optimize_request_context(messages=[], payload=payload)[1]
    return getattr(gateway, f"_strip_{path}_passthrough_tools")(payload)


@pytest.mark.parametrize("path", ["anthropic", "openai", "translated"])
@pytest.mark.parametrize(
    "broken", ["get_cached_account_meta_data", "strip_disabled_tools"]
)
def test_nothing_is_sent_without_an_answer(path: str, broken: str) -> None:
    meta = {
        "subject_governance": {
            "api_keys": {"key": {"tool_enabled_overrides": {"shell": False}}}
        }
    }
    with (
        patch(f"{GATEWAY}.get_cached_account_meta_data", return_value=meta),
        patch(
            f"{GATEWAY}.build_subject_context_from_api_key",
            return_value={"api_key_id": "key"},
        ),
        patch(
            f"{GATEWAY}.subject_governance_affects_gateway_context", return_value=True
        ),
        patch(f"{GATEWAY}.{broken}", side_effect=RuntimeError("private detail")),
        pytest.raises(ModelGatewayAPIError) as caught,
    ):
        strip(service(), path, {"tools": TOOLS})
    assert caught.value.status_code == 503
    assert caught.value.code == "tool_settings_unavailable"
    assert caught.value.retry_after_seconds == 1
    assert "private detail" not in caught.value.message


@pytest.mark.parametrize("path", ["anthropic", "openai", "translated"])
def test_requests_that_need_no_answer_are_sent(path: str) -> None:
    """No tools, or no key that settings could apply to."""
    with patch(
        f"{GATEWAY}.get_cached_account_meta_data", side_effect=RuntimeError("down")
    ):
        assert strip(service(), path, {"model": "m"}) == {"model": "m"}
        payload = {"tools": TOOLS}
        assert strip(service(api_key=False), path, payload) is payload


def test_a_failed_transform_keeps_disabled_tools_out() -> None:
    """Saving tokens may fail. Turning a tool off may not."""
    with (
        patch(f"{GATEWAY}.get_cached_account_meta_data", return_value={"a": 1}),
        patch(f"{GATEWAY}.build_subject_context_from_api_key", return_value={}),
        patch(
            f"{GATEWAY}.subject_governance_affects_gateway_context", return_value=True
        ),
        patch(f"{GATEWAY}.strip_disabled_tools", return_value=([TOOLS[1]], ["shell"])),
        patch(f"{GATEWAY}.optimize_messages", side_effect=RuntimeError),
    ):
        gateway = service()
        sent = strip(gateway, "translated", {"tools": TOOLS})
    assert sent["tools"] == [TOOLS[1]]
    assert gateway._last_context_optimization.stripped_tools == ["shell"]
