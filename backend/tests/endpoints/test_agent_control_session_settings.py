"""set_model / set_mode commands on /control/commands."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from preloop.models.crud import crud_managed_agent
from tests.endpoints.test_agent_control import (
    _issue_runtime_token,
    _mark_agent_control_configured,
)


def _agent(client: Any, db_session: Any, test_user: Any, source_id: str) -> Any:
    _issue_runtime_token(client, session_source_id=source_id)
    agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id=source_id,
    )
    assert agent is not None
    _mark_agent_control_configured(db_session, test_user, agent)
    return agent


def _nats(mock_get_nats_client: MagicMock) -> None:
    mock_nats = MagicMock()
    mock_nats.is_connected = True
    mock_nats.publish = AsyncMock()
    mock_get_nats_client.return_value = mock_nats


@pytest.mark.parametrize(
    ("kind", "field", "value"),
    [("set_model", "model", "model-large"), ("set_mode", "mode", "plan")],
)
@patch("preloop.api.endpoints.agent_control.get_nats_client")
def test_session_setting_is_forwarded_when_plugin_reports_it(
    mock_get_nats_client: MagicMock,
    client: Any,
    db_session: Any,
    test_user: Any,
    kind: str,
    field: str,
    value: str,
) -> None:
    """A reported capability turns the request into a set_* envelope."""
    agent = _agent(client, db_session, test_user, f"openclaw-{kind}")
    _nats(mock_get_nats_client)
    with patch(
        "preloop.services.talk_capabilities.sidecar_features",
        return_value={"capabilities": {kind: True}},
    ):
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/commands",
            json={"type": kind, field: value},
        )
    assert response.status_code == 202, response.text
    envelope = response.json()["command_envelope"]
    assert envelope["name"] == kind
    assert envelope["payload"][field] == value


@patch("preloop.api.endpoints.agent_control.get_nats_client")
def test_session_setting_refused_without_capability(
    mock_get_nats_client: MagicMock, client: Any, db_session: Any, test_user: Any
) -> None:
    """An old plugin that never reported set_model gets a 409, not a prompt."""
    agent = _agent(client, db_session, test_user, "openclaw-set-model-old")
    _nats(mock_get_nats_client)
    response = client.post(
        f"/api/v1/agents/{agent.id}/control/commands",
        json={"type": "set_model", "model": "model-large"},
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "capability_unsupported"


def test_session_setting_needs_a_value(
    client: Any, db_session: Any, test_user: Any
) -> None:
    """set_mode without a mode is rejected by validation."""
    agent = _agent(client, db_session, test_user, "openclaw-set-mode-empty")
    response = client.post(
        f"/api/v1/agents/{agent.id}/control/commands",
        json={"type": "set_mode"},
    )
    assert response.status_code == 422


@patch("preloop.api.endpoints.agent_control.get_nats_client")
def test_text_command_still_routes_as_prompt(
    mock_get_nats_client: MagicMock, client: Any, db_session: Any, test_user: Any
) -> None:
    """The union body keeps the old text command shape working."""
    agent = _agent(client, db_session, test_user, "openclaw-text-cmd")
    _nats(mock_get_nats_client)
    response = client.post(
        f"/api/v1/agents/{agent.id}/control/commands",
        json={"message": "hello"},
    )
    assert response.status_code == 202, response.text
    assert response.json()["command_envelope"]["payload"]["text"] == "hello"
