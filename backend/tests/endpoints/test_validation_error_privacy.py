"""Validation failures must keep submitted credentials private."""

import logging
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from preloop.api.app import create_app
from preloop.api.auth import get_current_active_user
from preloop.models.db.session import get_db_session


MARKER = "example-credential-validation-marker"


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        (
            "POST",
            "/api/v1/ai-models",
            {
                "name": "Example Claude login",
                "provider_name": "anthropic",
                "model_identifier": "claude-sonnet-4-5",
                "credential_type": "oauth_anthropic_claude_code",
                "credential_payload": {
                    "access": MARKER,
                    "refresh": MARKER,
                    "expires": 1_700_000_000_000,
                },
            },
        ),
        (
            "POST",
            "/api/v1/mcp-servers",
            {
                "name": "Example tools",
                "url": "https://example.com/mcp",
                "auth_type": "none",
                "auth_config": {"token": MARKER, "introspection": {}},
            },
        ),
        (
            "POST",
            "/api/v1/mcp-servers",
            {
                "name": "Example tools",
                "url": "https://example.com/mcp",
                "auth_type": "bearer",
                "auth_config": {
                    "token": MARKER,
                    "introspection": {MARKER: True},
                },
            },
        ),
        (
            "POST",
            "/api/v1/trackers/test-and-list-orgs",
            {"tracker_type": {}, "api_key": {"token": MARKER}},
        ),
        (
            "POST",
            "/api/v1/auth/api-keys",
            {"name": "", "trusted_upstream_secret": {"value": MARKER}},
        ),
        (
            "POST",
            "/api/v1/auth/oauth-consent",
            {"client_id": {}, "redirect_uri": [], "state": {"state": MARKER}},
        ),
        (
            "PUT",
            "/api/v1/mcp-servers/example",
            {"name": [], "auth_config": [{"token": MARKER}]},
        ),
    ],
)
def test_credential_validation_does_not_echo_input(
    caplog: pytest.LogCaptureFixture, method: str, path: str, payload: dict
) -> None:
    """Exercise validation at the actual HTTP endpoint and logging boundary."""
    app = create_app()
    app.dependency_overrides[get_current_active_user] = lambda: MagicMock()
    app.dependency_overrides[get_db_session] = lambda: MagicMock()
    caplog.set_level(logging.DEBUG)

    response = TestClient(app).request(method, path, json=payload)

    assert response.status_code == 422
    assert MARKER not in response.text
    assert MARKER not in caplog.text
    assert all(
        "input" not in error and "ctx" not in error
        for error in response.json()["detail"]
    )


def test_token_exchange_validation_keeps_form_fields_private(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An incomplete OAuth exchange can already contain the refresh token."""
    caplog.set_level(logging.DEBUG)
    response = TestClient(create_app()).post(
        "/oauth/token", data={"refresh_token": MARKER}
    )

    assert response.status_code == 422
    assert MARKER not in response.text
    assert MARKER not in caplog.text
    assert all("input" not in error for error in response.json()["detail"])


@pytest.mark.parametrize(
    ("path", "body", "is_form"),
    [
        (
            "/api/v1/trackers",
            {"name": "Example tracker", "type": {"token": MARKER}, "api_key": MARKER},
            False,
        ),
        (
            "/oauth/token",
            {"grant_type": MARKER, "refresh_token": MARKER},
            True,
        ),
    ],
)
def test_manual_credential_validation_does_not_echo_input(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    body: dict,
    is_form: bool,
) -> None:
    """Manual checks have the same privacy contract as schema validation."""
    app = create_app()
    app.dependency_overrides[get_current_active_user] = lambda: MagicMock()
    app.dependency_overrides[get_db_session] = lambda: MagicMock()
    monkeypatch.setattr(
        "preloop.api.endpoints.trackers.ensure_permission_in_oss",
        lambda *args: None,
    )
    caplog.set_level(logging.DEBUG)

    client = TestClient(app)
    response = client.post(path, data=body) if is_form else client.post(path, json=body)

    assert response.status_code == 400
    assert MARKER not in response.text
    assert MARKER not in caplog.text
