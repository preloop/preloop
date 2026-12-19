"""One logical user send has at most one dispatch across all transports."""

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_agent_control_command, crud_user
from preloop.services import herdr_commands
from tests.api.test_agent_control_commands import _live_terminal_agent
from tests.endpoints.test_agent_control_persistence import _setup_controllable_agent
from tests.models.crud.test_herdr_command import prompt_data  # noqa: F401
from tests.models.crud.test_terminal_location import terminal_data  # noqa: F401
from tests.permission_helpers import grant_permission


@pytest.fixture
def channel() -> Any:
    """Keep local sockets, broker publication and account events in process."""
    with (
        patch(
            "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
            new_callable=AsyncMock,
            return_value=False,
        ) as send,
        patch(
            "preloop.api.endpoints.agent_control._publish_command",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch("preloop.api.endpoints.agent_control.emit_account_event") as events,
        patch("preloop.services.session_progress_log.publish"),
    ):
        yield send, events


def _body(target: Any) -> dict[str, Any]:
    return {
        "message": "Synthetic input",
        "client_request_id": str(uuid4()),
        "target_session_id": str(target),
    }


def _lookup(client: TestClient, url: str, body: dict[str, Any]) -> Any:
    return client.get(
        f"{url}/receipts/{body['client_request_id']}",
        params={"target_session_id": body["target_session_id"]},
    )


def test_prompt_admission_checks_enrollment_per_agent(
    prompt_data: dict[str, Any],  # noqa: F811
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    channel: Any,
) -> None:
    """A terminal-only agent and a verified offline agent can share an account."""
    pane_url = f"/api/v1/agents/{prompt_data['agent'].id}/control"
    interrupt = {**_body(prompt_data["session"].id), "interrupt": True}
    blocked = client.post(pane_url + "/prompts", json=interrupt)
    assert blocked.status_code == 409
    assert "plugin configured" in blocked.json()["detail"]
    missing = _lookup(client, pane_url, interrupt)
    assert missing.status_code == 200 and missing.json() is None
    assert not herdr_commands.pending_messages(db_session, prompt_data["runner"])
    channel[0].assert_not_awaited()

    agent, _ = _setup_controllable_agent(
        client, db_session, test_user, session_source_id="verified-offline"
    )
    mode = client.get(f"/api/v1/runtime-sessions/{agent.runtime_session_id}/control")
    assert mode.status_code == 200
    assert mode.json()["reason_code"] == "control_offline"
    url = f"/api/v1/agents/{agent.id}/control"
    body = _body(agent.runtime_session_id)
    first = client.post(url + "/prompts", json=body)
    assert first.status_code == 202, first.text
    assert first.json()["receipt"]["state"] == "queued"
    retry = client.post(url + "/prompts", json=body)
    assert retry.status_code == 202
    assert retry.json()["command_id"] == first.json()["command_id"]
    assert retry.json()["deduplicated"]
    channel[0].assert_awaited_once()


@pytest.mark.parametrize("transport", ["herdr", "hooks"])
def test_alternate_transport_retry(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    channel: Any,
    prompt_data: dict[str, Any],  # noqa: F811
    transport: str,
) -> None:
    """No second command after losing a response, even across a route change."""
    if transport == "herdr":
        agent, target = prompt_data["agent"], prompt_data["session"]
    else:
        agent, target = _live_terminal_agent(client, db_session, test_user, "hooks")
    url = f"/api/v1/agents/{agent.id}/control"
    body = _body(target.id)
    body["message"] = "Synthetic\ninput"
    first = client.post(url + "/prompts", json=body)
    assert first.status_code == 202, first.text
    command = first.json()["command_id"]
    again = client.post(url + "/prompts", json=body)
    assert again.status_code == 202, again.text
    assert again.json()["command_id"] == command
    assert again.json()["deduplicated"]
    assert "Synthetic" not in again.text
    assert "Synthetic" not in str(channel[1].call_args_list)
    channel[0].assert_not_awaited()
    assert _lookup(client, url, body).json()["command_id"] == command
    if transport == "herdr":
        frames = herdr_commands.pending_messages(db_session, prompt_data["runner"])
        assert [f["command_id"] for f in frames] == [command]
        assert frames == herdr_commands.pending_messages(
            db_session, prompt_data["runner"]
        )
        assert "client_request_id" not in str(frames)
        assert herdr_commands.apply_result(
            db_session,
            prompt_data["runner"],
            {"command_id": command, "code": "timeout", "delivery": "unknown"},
        )
        expected = "uncertain"
    else:
        assert client.delete(url + "/queue/" + command).status_code == 204
        expected = "cancelled"
    assert _lookup(client, url, body).json()["state"] == expected
    assert (
        client.post(url + "/prompts", json=body).json()["receipt"]["state"] == expected
    )
    assert (
        client.post(
            url + "/prompts", json={**body, "message": "Syntheticinput"}
        ).status_code
        == 409
    )


@pytest.mark.parametrize("voice", [False, True])
def test_offline_send_reconciles_without_resubmitting(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    channel: Any,
    voice: bool,
) -> None:
    """Check first, then show cancellation, without emitting another command."""
    agent, _ = _setup_controllable_agent(
        client, db_session, test_user, session_source_id="offline"
    )
    url = f"/api/v1/agents/{agent.id}/control"
    body = _body(agent.runtime_session_id)
    endpoint = url + "/prompts"
    if voice:
        body["transcript"] = body.pop("message")
        endpoint = url + "/voice-transcripts"
    assert _lookup(client, url, body).json() is None
    first = client.post(endpoint, json=body)
    assert first.status_code == 202, first.text
    command = first.json()["command_id"]
    receipt = _lookup(client, url, body)
    assert receipt.json()["state"] == "queued"
    assert "Synthetic" not in receipt.text
    assert client.post(endpoint, json=body).json()["command_id"] == command
    assert client.delete(url + "/queue/" + command).status_code == 204
    retry = client.post(endpoint, json=body)
    assert retry.json()["receipt"]["state"] == "cancelled"
    assert retry.json()["published"] is False
    channel[0].assert_awaited_once()


def test_target_scope_and_permission_are_rechecked(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    channel: Any,
) -> None:
    """A retained id cannot become a different request or bypass visibility."""
    agent, _ = _setup_controllable_agent(
        client, db_session, test_user, session_source_id="one"
    )
    other, _ = _setup_controllable_agent(
        client, db_session, test_user, session_source_id="two"
    )
    url = f"/api/v1/agents/{agent.id}/control"
    other_url = f"/api/v1/agents/{other.id}/control"
    body = _body(agent.runtime_session_id)
    assert client.post(url + "/prompts", json=body).status_code == 202
    for change in (
        {"target_session_id": None},
        {"interrupt": True},
        {"attachment_ids": ["changed"]},
        {"input_mode": "voice_transcript"},
    ):
        assert client.post(url + "/prompts", json={**body, **change}).status_code == 409
    moved = {**body, "target_session_id": str(other.runtime_session_id)}
    assert client.post(other_url + "/prompts", json=moved).status_code == 409
    assert _lookup(client, other_url, moved).status_code == 404
    with patch("preloop.api.endpoints.agent_control.filter_viewable", return_value=[]):
        assert client.post(url + "/prompts", json=body).status_code == 404
        assert _lookup(client, url, body).status_code == 404
    channel[0].assert_awaited_once()


def test_claim_and_release_fence_other_operators(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    channel: Any,
) -> None:
    """A competing or still-unconfirmed takeover must block a prompt."""
    agent, _ = _setup_controllable_agent(
        client, db_session, test_user, session_source_id="claim"
    )
    url = f"/api/v1/agents/{agent.id}/control"
    body = _body(agent.runtime_session_id)
    channel[0].return_value = True
    claim = {
        "target_session_id": body["target_session_id"],
        "client_request_id": str(uuid4()),
    }
    result = client.post(url + "/takeover", json=claim)
    assert result.status_code == 202, result.text
    command = result.json()["command_id"]
    assert client.post(url + "/takeover", json=claim).json()["command_id"] == command
    assert client.post(url + "/prompts", json=body).status_code == 409
    crud_agent_control_command.mark_acked(
        db_session,
        account_id=test_user.account_id,
        managed_agent_id=agent.id,
        command_id=command,
        acked_at=datetime.now(UTC),
    )
    assert _lookup(client, url, claim).json()["state"] == "confirmed"
    agent.control_session_mode = "remote"
    member = crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "email": "member@example.com",
            "username": "member",
            "is_active": True,
            "user_source": "local",
        },
    )
    grant_permission(db_session, member, "control_managed_agent")
    from preloop.api.auth import get_current_active_user

    assert isinstance(client.app, FastAPI)
    with patch.dict(
        client.app.dependency_overrides, {get_current_active_user: lambda: member}
    ):
        assert _lookup(client, url, claim).json() is None
        for action in ("prompts", "takeover", "release"):
            assert client.post(url + "/" + action, json=body).status_code == 409
            assert (
                client.post(
                    url + "/" + action, json={**body, "target_session_id": None}
                ).status_code
                == 409
            )
    channel[0].assert_awaited_once()


def test_in_flight_admission_conflict_never_dispatches(
    client: TestClient,
    db_session: Session,
    db_engine: Any,
    test_user: models.User,
    channel: Any,
) -> None:
    """Hold the first writer on an independent PostgreSQL connection."""
    agent, _ = _setup_controllable_agent(
        client, db_session, test_user, session_source_id="race"
    )
    url = f"/api/v1/agents/{agent.id}/control"
    body = _body(agent.runtime_session_id)
    with Session(db_engine) as first:
        assert crud_agent_control_command.try_admission_lock(
            first,
            key=f"request:{test_user.account_id}:{test_user.id}:{body['client_request_id']}",
        )
        blocked = client.post(url + "/prompts", json=body)
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["code"] == "admission_pending"
        assert _lookup(client, url, body).status_code == 409
        channel[0].assert_not_awaited()
    # Rolling back an incomplete first attempt leaves no phantom success.
    assert _lookup(client, url, body).json() is None
    assert client.post(url + "/prompts", json=body).status_code == 202
    assert client.post(url + "/prompts", json=body).json()["deduplicated"]
    channel[0].assert_awaited_once()


def test_sender_and_account_isolation(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    channel: Any,
) -> None:
    """Other identities neither learn a receipt nor cancel the original."""
    from preloop.api.auth import get_current_active_user
    from tests.endpoints.test_session_saved_search_api import _colleague

    agent, _ = _setup_controllable_agent(
        client, db_session, test_user, session_source_id="isolation"
    )
    url = f"/api/v1/agents/{agent.id}/control"
    body = _body(agent.runtime_session_id)
    first = client.post(url + "/prompts", json=body).json()
    command = first["command_id"]
    colleague = _colleague(
        db_session, test_user.account_id, email="another@example.com", role_name="owner"
    )
    assert isinstance(client.app, FastAPI)
    with patch.dict(
        client.app.dependency_overrides, {get_current_active_user: lambda: colleague}
    ):
        assert _lookup(client, url, body).json() is None
        assert client.get(url + "/queue").json()["items"] == []
        assert client.delete(url + "/queue/" + command).status_code == 404
        assert client.get(url + "/commands/" + command).status_code == 404
        second = client.post(url + "/prompts", json=body)
        assert second.json()["command_id"] != command
    assert isinstance(client.app, FastAPI)
    with patch.dict(
        client.app.dependency_overrides,
        {get_current_active_user: lambda: test_viewer_user},
    ):
        assert _lookup(client, url, body).status_code in {403, 404}
        assert client.post(url + "/prompts", json=body).status_code in {403, 404}
    outside = _colleague(
        db_session,
        test_viewer_user.account_id,
        email="outside@example.com",
        role_name="owner",
    )
    with patch.dict(
        client.app.dependency_overrides, {get_current_active_user: lambda: outside}
    ):
        assert _lookup(client, url, body).status_code == 404
        assert client.get(url + "/queue").status_code == 404
        assert client.delete(url + "/queue/" + command).status_code == 404
        assert client.post(url + "/prompts", json=body).status_code == 404
    assert _lookup(client, url, body).json()["command_id"] == command
    assert client.get(url + "/queue").json()["items"]
    with patch(
        "preloop.api.endpoints.agent_control_queue.own_work_user_id",
        return_value=uuid4(),
    ):
        assert client.get(url + "/queue").json()["items"] == []
    assert channel[0].await_count == 2


def test_herdr_detail_requires_current_control(
    db_session: Session,
    test_user: models.User,
    prompt_data: dict[str, Any],  # noqa: F811
) -> None:
    """Only the live authorized resolver can admit a terminal-only prompt."""
    from dataclasses import replace
    from preloop.services.session_reader import reader_scope, resolve

    target = str(prompt_data["session"].id)
    scope = reader_scope(db_session, test_user)
    assert scope.control
    live = resolve(db_session, test_user, target, scope=scope)
    assert live.control.herdr and live.control.delivery == "send"
    assert "pane_id" not in live.model_dump_json()
    denied = resolve(db_session, test_user, target, scope=replace(scope, control=False))
    assert not denied.control.herdr and denied.control.delivery == "blocked"


def test_release_after_claim_blocks_stale_send(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    channel: Any,
) -> None:
    """A window cannot use a claim released while it was waiting."""
    agent, _ = _setup_controllable_agent(
        client, db_session, test_user, session_source_id="handback"
    )
    url = f"/api/v1/agents/{agent.id}/control"
    body = _body(agent.runtime_session_id)
    channel[0].return_value = True
    for action in ("takeover", "release"):
        request = {
            "target_session_id": body["target_session_id"],
            "client_request_id": str(uuid4()),
        }
        result = client.post(url + "/" + action, json=request)
        assert result.status_code == 202
        command = result.json()["command_id"]
        crud_agent_control_command.mark_acked(
            db_session,
            account_id=test_user.account_id,
            managed_agent_id=agent.id,
            command_id=command,
            acked_at=datetime.now(UTC),
        )
        if action == "takeover":
            body["takeover_command_id"] = command
    assert client.post(url + "/prompts", json=body).status_code == 409
    assert (
        client.post(
            url + "/release",
            json={
                "target_session_id": body["target_session_id"],
                "client_request_id": str(uuid4()),
            },
        ).status_code
        == 409
    )
    assert channel[0].await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["lost", "revoked", "cancelled", "delivered"])
async def test_socket_handoff_is_single_use(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    channel: Any,
    outcome: str,
) -> None:
    """Race the broker and reconnect at the socket, including a lost reply."""
    import asyncio
    from unittest.mock import MagicMock
    from preloop.api.endpoints import agent_control
    from preloop.models.crud.agent_control_connection import (
        AgentControlConnectionContext,
    )

    agent, _ = _setup_controllable_agent(
        client, db_session, test_user, session_source_id="offline-race"
    )
    url = f"/api/v1/agents/{agent.id}/control"
    body = _body(agent.runtime_session_id)
    response = client.post(url + "/prompts", json=body)
    assert response.status_code == 202
    command = response.json()["command_id"]
    assert "Synthetic" not in response.text
    if outcome == "cancelled":
        assert client.delete(url + "/queue/" + command).status_code == 204
    socket = MagicMock()
    socket.send_json = AsyncMock(side_effect=OSError() if outcome == "lost" else None)
    context = AgentControlConnectionContext(
        account_id=str(test_user.account_id),
        managed_agent_id=str(agent.id),
        runtime_session_id=body["target_session_id"],
        session_source_type=agent.session_source_type,
        session_source_id=agent.session_source_id,
        managed_agent_session_source_type=agent.session_source_type,
        managed_agent_session_source_id=agent.session_source_id,
    )
    database = agent_control._ControlDatabase(db_session)
    with (
        patch.object(agent_control.control_connection, "authorize", return_value=agent),
        patch(
            "preloop.utils.permissions.user_holds_permission",
            return_value=outcome != "revoked",
        ),
    ):
        await asyncio.gather(
            *(
                agent_control._send_control_command(
                    database,
                    context,
                    socket,
                    {"type": "command", "message_id": command},
                )
                for _ in range(2)
            )
        )
    assert socket.send_json.await_count == int(outcome in {"lost", "delivered"})
    if socket.send_json.await_count:
        assert "_client_request" not in str(socket.send_json.call_args)
        assert "_write_started" not in str(socket.send_json.call_args)
    receipt = _lookup(client, url, body).json()
    assert (
        receipt["state"]
        == {
            "lost": "uncertain",
            "cancelled": "cancelled",
            "revoked": "failed",
            "delivered": "pending",
        }[outcome]
    )
    assert client.post(url + "/prompts", json=body).json()["deduplicated"]
    assert client.get(url + "/queue").json()["items"] == []
    assert client.delete(url + "/queue/" + command).status_code == 409
    channel[0].assert_awaited_once()


@pytest.mark.parametrize("transport", ["hooks", "herdr"])
def test_revoked_control_never_delivers_queued_text(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    channel: Any,
    prompt_data: dict[str, Any],  # noqa: F811
    transport: str,
) -> None:
    """Re-evaluate an admitted sender before a delayed hook or runner handoff."""
    from preloop.services import operator_notes
    from fastapi import HTTPException

    if transport == "hooks":
        agent, session = _live_terminal_agent(client, db_session, test_user, "queued")
    else:
        agent, session = prompt_data["agent"], prompt_data["session"]
    url = f"/api/v1/agents/{agent.id}/control"
    body = _body(session.id)
    assert client.post(url + "/prompts", json=body).status_code == 202
    with patch(
        "preloop.api.endpoints.agent_control.ensure_permission_in_oss",
        side_effect=HTTPException(403, "Permission denied"),
    ):
        assert client.post(url + "/prompts", json=body).status_code == 403
        assert _lookup(client, url, body).status_code == 403
    with patch("preloop.utils.permissions.user_holds_permission", return_value=False):
        if transport == "herdr":
            assert (
                herdr_commands.pending_messages(db_session, prompt_data["runner"]) == []
            )
        else:
            assert (
                operator_notes.claim_pending_notes(
                    db_session,
                    account_id=str(test_user.account_id),
                    managed_agent_id=str(agent.id),
                    runtime_session_id=str(session.id),
                    channel="hook",
                )
                == []
            )
    channel[0].assert_not_awaited()
    # Restoring access later must not revive a refused command.
    assert _lookup(client, url, body).json()["state"] == "failed"
    assert client.get(url + "/queue").json()["items"] == []


def test_hook_prompt_is_not_a_public_note(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    channel: Any,
) -> None:
    """A private prompt has one delivery path, including after a hook claim."""
    from preloop.services import operator_notes

    agent, target = _live_terminal_agent(client, db_session, test_user, "private")
    url = f"/api/v1/agents/{agent.id}/control"
    body = _body(target.id)
    first = client.post(url + "/prompts", json=body)
    command = first.json()["command_id"]
    notes = "/api/v1/operator-notes"
    assert (
        client.get(notes, params={"runtime_session_id": target.id}).json()["total"] == 0
    )
    assert client.get(f"{notes}/{command}").status_code == 404
    assert client.post(f"{notes}/{command}/cancel").status_code == 404

    def claim() -> list[Any]:
        return operator_notes.claim_pending_notes(
            db_session,
            account_id=str(test_user.account_id),
            managed_agent_id=str(agent.id),
            runtime_session_id=str(target.id),
            channel="hook",
        )

    with patch("preloop.services.account_realtime.emit_account_event") as events:
        assert [note.command_id for note in claim()] == [command]
        assert "Synthetic" not in str(events.call_args_list)
        assert not claim()
    receipt = _lookup(client, url, body)
    assert "no-store" in receipt.headers["Cache-Control"]
    assert receipt.json()["state"] == "confirmed"
    assert client.post(url + "/prompts", json=body).json()["deduplicated"]
    assert not claim()


def test_herdr_cancel_before_handoff_survives_reconnect(
    client: TestClient,
    db_session: Session,
    channel: Any,
    prompt_data: dict[str, Any],  # noqa: F811
) -> None:
    """No reconnect or retried POST can retype a withdrawn terminal prompt."""
    url = f"/api/v1/agents/{prompt_data['agent'].id}/control"
    body = _body(prompt_data["session"].id)
    first = client.post(url + "/prompts", json=body).json()
    assert first["receipt"]["state"] == "queued"
    assert client.delete(url + "/queue/" + first["command_id"]).status_code == 204
    assert not herdr_commands.pending_messages(db_session, prompt_data["runner"])
    again = client.post(url + "/prompts", json=body).json()
    assert again["receipt"]["state"] == "cancelled"
    assert not herdr_commands.pending_messages(db_session, prompt_data["runner"])
    channel[0].assert_not_awaited()
