"""An upstream Claude subscription 401 carries a terminal repair command."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from preloop.services.openai_gateway import OpenAIGatewayService

_REVOKED = (
    '{"type":"error","error":{"type":"authentication_error",'
    '"message":"OAuth access token has been revoked"}}'
)


def _model(credential_type: str) -> SimpleNamespace:
    return SimpleNamespace(
        account_id="account-a",
        provider_name="anthropic",
        model_identifier="example-model",
        id="model-a",
        api_endpoint="https://api.example.com/v1",
        credential_type=credential_type,
    )


@pytest.mark.parametrize("setup_token", [False, True])
def test_subscription_401_returns_terminal_recovery_message(setup_token: bool) -> None:
    with patch("preloop.sync.tasks.notify_admins"):
        error = OpenAIGatewayService._anthropic_passthrough_upstream_error(
            401,
            _REVOKED,
            ai_model=_model("oauth_anthropic_claude_code"),
            setup_token=setup_token,
        )
    assert error.status_code == 401
    assert "revoked" not in error.message.lower()
    assert "Model credentials could not be refreshed." in error.message
    assert "The subscription authorization is no longer valid." in error.message
    flag = " --setup-token" if setup_token else ""
    assert f'`preloop agents reconnect "Claude Code"{flag}`' in error.message
    assert error.response_headers()["x-should-retry"] == "false"


@pytest.mark.parametrize("credential_type", ["api_key", ""])
def test_api_key_401_keeps_upstream_text(credential_type: str) -> None:
    with patch("preloop.sync.tasks.notify_admins"):
        error = OpenAIGatewayService._anthropic_passthrough_upstream_error(
            401, _REVOKED, ai_model=_model(credential_type)
        )
    assert "OAuth access token has been revoked" in error.message


def test_near_expiry_copied_login_can_retry_upstream_401() -> None:
    """A provider veto for the old access token cannot block native renewal."""
    from time import time

    error = OpenAIGatewayService._anthropic_passthrough_upstream_error(
        401,
        '{"type":"error","error":{"type":"authentication_error","message":"Expired"}}',
        ai_model=_model("oauth_anthropic_claude_code"),
        copied_expiry_ms=int(time() * 1000) + 60_000,
    )
    error.extra_response_headers = {"X-Should-Retry": "false"}
    assert error.status_code == 503
    assert "being renewed" in error.message
    headers = error.response_headers()
    assert headers["Retry-After"] == "1"
    assert "x-should-retry" not in {name.lower() for name in headers}
