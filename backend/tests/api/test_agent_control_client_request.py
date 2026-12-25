"""A retried prompt with the same client request id returns its first receipt."""

import uuid
from unittest.mock import patch

from preloop.models.crud import crud_agent_control_command

from tests.api.test_agent_control_commands import _live_terminal_agent, _nats


def _count(db_session, account_id, agent_id) -> int:
    return len(
        crud_agent_control_command.list_recent_for_agent(
            db_session, account_id=account_id, managed_agent_id=agent_id, limit=50
        )
    )


@patch("preloop.api.endpoints.agent_control.get_nats_client")
def test_retry_with_same_request_id_is_deduplicated(
    mock_get_nats_client, client, db_session, test_user
):
    _nats(mock_get_nats_client)
    agent, _terminal = _live_terminal_agent(
        client, db_session, test_user, "client-request-dedupe"
    )
    request_id = str(uuid.uuid4())
    body = {
        "message": "start fresh",
        "start_new_session": True,
        "client_request_id": request_id,
    }
    first = client.post(f"/api/v1/agents/{agent.id}/control/prompts", json=body)
    assert first.status_code == 202, first.text
    assert first.json()["deduplicated"] is False
    before = _count(db_session, test_user.account_id, agent.id)

    again = client.post(f"/api/v1/agents/{agent.id}/control/prompts", json=body)

    assert again.status_code == 202, again.text
    assert again.json()["deduplicated"] is True
    assert again.json()["command_id"] == first.json()["command_id"]
    assert _count(db_session, test_user.account_id, agent.id) == before


@patch("preloop.api.endpoints.agent_control.get_nats_client")
def test_same_request_id_for_another_prompt_is_a_conflict(
    mock_get_nats_client, client, db_session, test_user
):
    _nats(mock_get_nats_client)
    agent, _terminal = _live_terminal_agent(
        client, db_session, test_user, "client-request-conflict"
    )
    request_id = str(uuid.uuid4())
    first = client.post(
        f"/api/v1/agents/{agent.id}/control/prompts",
        json={
            "message": "start fresh",
            "start_new_session": True,
            "client_request_id": request_id,
        },
    )
    assert first.status_code == 202, first.text

    other = client.post(
        f"/api/v1/agents/{agent.id}/control/prompts",
        json={
            "message": "something else",
            "start_new_session": True,
            "client_request_id": request_id,
        },
    )

    assert other.status_code == 409, other.text
    assert other.json()["detail"]["code"] == "client_request_conflict"


@patch("preloop.api.endpoints.agent_control.get_nats_client")
def test_request_ids_are_independent(
    mock_get_nats_client, client, db_session, test_user
):
    _nats(mock_get_nats_client)
    agent, _terminal = _live_terminal_agent(
        client, db_session, test_user, "client-request-independent"
    )
    for _ in range(2):
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={
                "message": "start fresh",
                "start_new_session": True,
                "client_request_id": str(uuid.uuid4()),
            },
        )
        assert response.status_code == 202, response.text
        assert response.json()["deduplicated"] is False
