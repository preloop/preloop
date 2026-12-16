"""A follow-up typed into Talk is always a prompt: queued, listed, cancelled."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints.agent_control import _releasable_commands
from preloop.models import models
from preloop.models.crud import (
    crud_agent_control_command,
    crud_managed_agent_enrollment,
)
from preloop.services.agent_control_dispatch import HOLD_UNTIL_IDLE_KEY
from tests.endpoints.test_talk_native_sessions import native_session

_SEND = "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent"
_PUBLISH = "preloop.api.endpoints.agent_control._publish_command"


def _prompt(client: TestClient, agent, session, text: str = "Example follow-up"):
    return client.post(
        f"/api/v1/agents/{agent.id}/control/prompts",
        json={"message": text, "target_session_id": str(session.id)},
    )


def test_offline_prompt_is_queued_listed_and_cancelled(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    agent, session = native_session(client, db_session, test_user)
    agent.control_last_heartbeat_at = datetime.now(UTC).replace(
        tzinfo=None
    ) - timedelta(hours=1)
    db_session.commit()
    with (
        patch(_SEND, new_callable=AsyncMock, return_value=False),
        patch(_PUBLISH, new_callable=AsyncMock, return_value=None),
        patch("preloop.services.session_progress_log.publish") as progress,
    ):
        response = _prompt(client, agent, session)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["note_id"] is None
    assert body["delivery"] == "queued"
    assert body["queue_position"] == 1
    assert body["control_offline_reason"] == "sidecar_stopped"
    record = crud_agent_control_command.get_by_command_id(
        db_session, account_id=test_user.account_id, command_id=body["command_id"]
    )
    # Left pending: the agent's reconnect redelivers it.
    assert record.status == "pending"
    queued_event = progress.call_args.args[2]
    assert queued_event["kind"] == "prompt_queued"
    assert queued_event["queued_command_id"] == body["command_id"]

    listed = client.get(
        f"/api/v1/agents/{agent.id}/control/queue",
        params={"runtime_session_id": str(session.id)},
    )
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert [item["command_id"] for item in items] == [body["command_id"]]
    assert items[0]["text"] == "Example follow-up"
    assert items[0]["position"] == 1

    with patch("preloop.services.session_progress_log.publish") as progress:
        cancelled = client.delete(
            f"/api/v1/agents/{agent.id}/control/queue/{body['command_id']}"
        )
    assert cancelled.status_code == 204, cancelled.text
    assert progress.call_args.args[2]["kind"] == "prompt_dequeued"
    assert progress.call_args.args[2]["reason"] == "cancelled"
    assert client.get(f"/api/v1/agents/{agent.id}/control/queue").json()["items"] == []
    again = client.delete(
        f"/api/v1/agents/{agent.id}/control/queue/{body['command_id']}"
    )
    assert again.status_code == 409


def test_prompt_to_a_disconnected_agent_queues_instead_of_409(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A stopped sidecar holds no live session; the prompt still queues."""
    agent, session = native_session(client, db_session, test_user)
    agent.control_last_heartbeat_at = datetime.now(UTC).replace(
        tzinfo=None
    ) - timedelta(hours=1)
    agent.runtime_session_id = None
    agent.control_connection_id = None
    db_session.commit()
    with (
        patch(_SEND, new_callable=AsyncMock, return_value=False),
        patch(_PUBLISH, new_callable=AsyncMock, return_value=None),
        patch("preloop.services.session_progress_log.publish"),
    ):
        response = _prompt(client, agent, session)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["delivery"] == "queued"
    record = crud_agent_control_command.get_by_command_id(
        db_session, account_id=test_user.account_id, command_id=body["command_id"]
    )
    assert record.status == "pending"
    assert str(record.runtime_session_id) == str(session.id)


def test_queue_of_unknown_prompt_is_404(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    agent, _ = native_session(client, db_session, test_user)
    response = client.delete(f"/api/v1/agents/{agent.id}/control/queue/missing")
    assert response.status_code == 404


def test_idle_online_prompt_is_immediate(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    agent, session = native_session(client, db_session, test_user)
    with patch(_SEND, new_callable=AsyncMock, return_value=True):
        response = _prompt(client, agent, session)
    assert response.status_code == 202, response.text
    assert response.json()["delivery"] == "immediate"
    assert response.json()["queue_position"] is None


def test_old_sidecar_mid_turn_prompt_is_held_until_turn_ends(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    agent, session = native_session(client, db_session, test_user)
    enrollment = crud_managed_agent_enrollment.get_latest_for_agent_by_type(
        db_session,
        account_id=test_user.account_id,
        agent_id=agent.id,
        enrollment_type="runtime_plugin_control",
    ) or crud_managed_agent_enrollment.get_latest_for_agent_by_type(
        db_session,
        account_id=test_user.account_id,
        agent_id=agent.id,
        enrollment_type="cli_managed_config",
    )
    enrollment.validation_result = {
        **enrollment.validation_result,
        "talk_capabilities": {"start_directory": True, "command_session": True},
    }
    session.turn_state = "working"
    db_session.commit()
    with patch(_SEND, new_callable=AsyncMock, return_value=True) as send:
        response = _prompt(client, agent, session)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["delivery"] == "queued"
    assert body["note_id"] is None
    send.assert_not_called()
    record = crud_agent_control_command.get_by_command_id(
        db_session, account_id=test_user.account_id, command_id=body["command_id"]
    )
    assert record.status == "pending"
    assert record.envelope["payload"][HOLD_UNTIL_IDLE_KEY] is True

    connection = SimpleNamespace(account_id=test_user.account_id)
    assert _releasable_commands(db_session, connection, [record]) == []
    session.turn_state = "your_turn"
    db_session.commit()
    assert _releasable_commands(db_session, connection, [record]) == [record]


def test_attachments_ride_on_the_prompt_payload(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    agent, session = native_session(client, db_session, test_user)
    attachment = {
        "attachment_id": "att-1",
        "filename": "example.png",
        "content_type": "image/png",
        "size": 3,
        "url": f"/api/v1/agents/{agent.id}/control/attachments/att-1/content",
    }
    with (
        patch(_SEND, new_callable=AsyncMock, return_value=True) as send,
        patch(
            "preloop.api.endpoints.agent_control_attachments.resolve_attachments",
            return_value=[attachment],
        ) as resolve,
    ):
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={
                "message": "See the image",
                "target_session_id": str(session.id),
                "attachment_ids": ["att-1"],
            },
        )
    assert response.status_code == 202, response.text
    assert resolve.call_args.args[3] == ["att-1"]
    assert send.call_args.kwargs["envelope"].payload["attachments"] == [attachment]


def test_prompt_forwarded_mid_turn_is_listed_until_the_agent_starts_it(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    from preloop.api.endpoints.agent_control import _release_held_prompt

    agent, session = native_session(client, db_session, test_user)
    session.turn_state = "working"
    db_session.commit()
    with (
        patch(_SEND, new_callable=AsyncMock, return_value=True) as send,
        patch("preloop.services.session_progress_log.publish"),
    ):
        response = _prompt(client, agent, session)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["delivery"] == "queued"
    send.assert_called_once()
    assert body["queue_position"] == 1

    listed = client.get(f"/api/v1/agents/{agent.id}/control/queue").json()["items"]
    assert [item["command_id"] for item in listed] == [body["command_id"]]
    # Never sent to the agent: server-only bookkeeping.
    sent = send.call_args.kwargs["envelope"].model_dump()
    assert "_held_by_agent" not in sent
    assert "_held_by_agent" not in (sent.get("payload") or {})

    record = crud_agent_control_command.get_by_command_id(
        db_session, account_id=test_user.account_id, command_id=body["command_id"]
    )
    assert record.envelope["_held_by_agent"] is True
    # The agent acknowledges receipt; it still holds the prompt behind the turn.
    record.status = "acked"
    db_session.commit()
    assert (
        len(client.get(f"/api/v1/agents/{agent.id}/control/queue").json()["items"]) == 1
    )

    connection = SimpleNamespace(
        account_id=test_user.account_id, managed_agent_id=agent.id
    )
    _release_held_prompt(
        db_session, connection=connection, command_id=body["command_id"]
    )
    assert client.get(f"/api/v1/agents/{agent.id}/control/queue").json()["items"] == []


def test_interrupt_is_never_reported_as_queued(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    agent, session = native_session(client, db_session, test_user)
    session.turn_state = "working"
    db_session.commit()
    with (
        patch(_SEND, new_callable=AsyncMock, return_value=True),
        patch("preloop.services.session_progress_log.publish") as progress,
    ):
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={
                "message": "Stop",
                "target_session_id": str(session.id),
                "interrupt": True,
            },
        )
    assert response.status_code == 202, response.text
    assert response.json()["delivery"] == "immediate"
    assert response.json()["queue_position"] is None
    kinds = [call.args[2].get("kind") for call in progress.call_args_list]
    assert "prompt_queued" not in kinds


def test_runtime_session_id_targets_that_session(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    agent, session = native_session(client, db_session, test_user)
    with patch(_SEND, new_callable=AsyncMock, return_value=True):
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={"message": "Example", "runtime_session_id": str(session.id)},
        )
    assert response.status_code == 202, response.text
    assert response.json()["target_session_id"] == str(session.id)


def test_conflicting_session_ids_are_refused(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    from uuid import uuid4

    agent, session = native_session(client, db_session, test_user)
    response = client.post(
        f"/api/v1/agents/{agent.id}/control/prompts",
        json={
            "message": "Example",
            "runtime_session_id": str(session.id),
            "target_session_id": str(uuid4()),
        },
    )
    assert response.status_code == 422


def test_plugin_queue_events_drive_the_held_marker() -> None:
    from preloop.api.endpoints.agent_control import _held_prompt_change

    assert _held_prompt_change({"kind": "prompt_queued", "command_id": "c1"}) == (
        "c1",
        True,
    )
    assert _held_prompt_change({"kind": "prompt_dequeued", "command_id": "c1"}) == (
        "c1",
        False,
    )
    assert _held_prompt_change({"kind": "turn_started", "command_id": "c1"}) == (
        "c1",
        False,
    )
    assert _held_prompt_change({"kind": "turn_started"}) is None
    assert _held_prompt_change({"kind": "assistant_delta", "command_id": "c1"}) is None


def test_terminal_session_prompt_can_be_followed_listed_and_cancelled(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A prompt the session's hooks deliver behaves like any queued prompt."""
    agent, session = native_session(client, db_session, test_user)
    session.turn_state, session.control_owned = "working", False
    db_session.commit()
    with (
        patch(_SEND, new_callable=AsyncMock, return_value=True) as send,
        patch("preloop.services.session_progress_log.publish"),
    ):
        response = _prompt(client, agent, session)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["delivery"] == "queued" and body["note_id"] is None
    send.assert_not_called()

    status = client.get(
        f"/api/v1/agents/{agent.id}/control/commands/{body['command_id']}"
    )
    assert status.status_code == 200, status.text
    assert status.json()["terminal"] is False
    assert status.json()["delivery_state"] == "queued"

    items = client.get(f"/api/v1/agents/{agent.id}/control/queue").json()["items"]
    assert [item["command_id"] for item in items] == [body["command_id"]]
    assert items[0]["text"] == "Example follow-up"

    with patch("preloop.services.session_progress_log.publish"):
        cancelled = client.delete(
            f"/api/v1/agents/{agent.id}/control/queue/{body['command_id']}"
        )
    assert cancelled.status_code == 204, cancelled.text
    assert client.get(f"/api/v1/agents/{agent.id}/control/queue").json()["items"] == []
