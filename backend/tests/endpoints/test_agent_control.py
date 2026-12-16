"""Endpoint tests for the managed-agent control plane."""

import json
import logging
import threading
from pathlib import Path
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from starlette.websockets import WebSocketDisconnect

from preloop.models.crud import (
    crud_agent_control_command,
    crud_managed_agent,
    crud_managed_agent_enrollment,
    crud_runtime_session,
    crud_runtime_session_activity,
)
from preloop.api.endpoints.agent_control import agent_control_snapshot
from preloop.schemas.agent_control import AgentControlSendMessageRequest
from preloop.services.agent_control_presence import control_heartbeat_is_fresh
from preloop.services.sidecar_versions import REQUIRED_SIDECAR_VERSIONS


def _issue_runtime_token(client, *, session_source_id: str = "openclaw-live"):
    return _issue_runtime_token_for(
        client,
        session_source_type="openclaw",
        session_source_id=session_source_id,
        runtime_principal_name="OpenClaw Live Agent",
    )


def _issue_runtime_token_for(
    client,
    *,
    session_source_type: str,
    session_source_id: str,
    runtime_principal_name: str,
    agent_kind: str | None = None,
):
    body: dict[str, Any] = {
        "session_source_type": session_source_type,
        "session_source_id": session_source_id,
        "session_reference": f"/tmp/{session_source_type}.json",
        "runtime_principal_name": runtime_principal_name,
    }
    if agent_kind is not None:
        body["agent_kind"] = agent_kind
    response = client.post("/api/v1/auth/runtime-sessions/token", json=body)
    assert response.status_code == 201
    return response.json()


def _mark_agent_control_configured(db_session, test_user, managed_agent) -> None:
    crud_managed_agent_enrollment.create_for_agent(
        db_session,
        account_id=test_user.account_id,
        agent_id=managed_agent.id,
        created_by_user_id=test_user.id,
        enrollment_type="cli_managed_config",
        adapter_key="openclaw",
        managed_config={
            "preloop": {
                "control": {
                    "enabled": True,
                    "control_ws_url": (
                        "wss://preloop.example/api/v1/agents/control/ws"
                    ),
                    "adapter_package": "preloop.integrations.agent_control",
                }
            }
        },
        validation_result={
            "control_channel_configured": True,
            "control_ws_url_ok": True,
            "control_bearer_token_ok": True,
        },
    )


def _mark_agent_control_install_pending(db_session, test_user, managed_agent) -> None:
    crud_managed_agent_enrollment.create_for_agent(
        db_session,
        account_id=test_user.account_id,
        agent_id=managed_agent.id,
        created_by_user_id=test_user.id,
        enrollment_type="cli_managed_config",
        adapter_key="openclaw",
        managed_config={
            "preloop": {
                "control": {
                    "enabled": True,
                    "control_ws_url": (
                        "wss://preloop.example/api/v1/agents/control/ws"
                    ),
                }
            }
        },
        validation_result={},
    )


def _mark_runtime_control_verified(db_session, test_user, managed_agent) -> None:
    crud_managed_agent_enrollment.create_for_agent(
        db_session,
        account_id=test_user.account_id,
        agent_id=managed_agent.id,
        created_by_user_id=test_user.id,
        enrollment_type="runtime_plugin_control",
        adapter_key="openclaw",
        managed_config={},
        validation_result={
            "control_channel_configured": True,
            "control_plugin_verified": True,
            "control_ws_url_ok": True,
            "control_bearer_token_ok": True,
        },
    )


def test_agent_control_ws_rejects_missing_runtime_token(client):
    """Managed-agent control WebSocket requires a runtime bearer token."""
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect("/api/v1/agents/control/ws"):
            pass

    assert exc_info.value.code == 1008


def test_agent_control_ws_connects_and_updates_presence(client, db_session, test_user):
    """Runtime bearer token should bind the WebSocket to agent and session IDs."""
    token_body = _issue_runtime_token(client)
    runtime_session = crud_runtime_session.get_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="openclaw",
        session_source_id="openclaw-live",
    )
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-live",
    )
    assert runtime_session is not None
    assert managed_agent is not None

    old_seen_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)
    runtime_session.last_activity_at = old_seen_at
    managed_agent.last_seen_at = old_seen_at
    db_session.add(runtime_session)
    db_session.add(managed_agent)
    db_session.commit()

    # The fixture and worker sessions share one test Connection. Snapshot IDs
    # before the worker starts so expired ORM reads cannot nest savepoints
    # inside its startup query and lose them when that query commits.
    managed_agent_id = str(managed_agent.id)
    runtime_session_id = str(runtime_session.id)

    with client.websocket_connect(
        f"/api/v1/agents/control/ws?token={token_body['token']}"
    ) as websocket:
        connected = websocket.receive_json()
        assert connected["type"] == "presence"
        assert connected["name"] == "connected"
        assert connected["managed_agent_id"] == managed_agent_id
        assert connected["runtime_session_id"] == runtime_session_id
        assert connected["session_source_type"] == "openclaw"

        websocket.send_json({"type": "heartbeat", "message_id": "hb-1", "payload": {}})
        ack = websocket.receive_json()
        assert ack["type"] == "ack"
        assert ack["name"] == "heartbeat"
        assert ack["message_id"] == "hb-1"

        db_session.expire_all()
        refreshed_agent = crud_managed_agent.get_for_account(
            db_session,
            account_id=str(test_user.account_id),
            agent_id=str(managed_agent.id),
        )
        refreshed_session = crud_runtime_session.get_account_session(
            db_session,
            account_id=str(test_user.account_id),
            runtime_session_id=str(runtime_session.id),
        )
        assert refreshed_agent is not None
        assert refreshed_session is not None
        assert refreshed_agent.runtime_session_id == runtime_session.id
        assert refreshed_agent.last_seen_at > old_seen_at.replace(tzinfo=None)
        assert refreshed_session.last_activity_at == old_seen_at.replace(tzinfo=None)


def test_agent_control_ws_runtime_token_can_reconnect(client, db_session, test_user):
    """A transient disconnect should not invalidate the runtime bearer token."""
    token_body = _issue_runtime_token(client, session_source_id="openclaw-reconnect")
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-reconnect",
    )
    assert managed_agent is not None

    url = f"/api/v1/agents/control/ws?token={token_body['token']}"
    with client.websocket_connect(url) as websocket:
        assert websocket.receive_json()["type"] == "presence"

    db_session.expire_all()
    disconnected_agent = crud_managed_agent.get_for_account(
        db_session,
        account_id=str(test_user.account_id),
        agent_id=str(managed_agent.id),
    )
    assert disconnected_agent is not None
    assert disconnected_agent.runtime_session_id is None

    with client.websocket_connect(url) as websocket:
        reconnected = websocket.receive_json()
        assert reconnected["type"] == "presence"
        assert reconnected["managed_agent_id"] == str(managed_agent.id)


def test_agent_control_ws_runtime_token_can_rebind_stale_agent_session(
    client, db_session, test_user, monkeypatch
):
    """Re-onboarded control tokens should recover from stale agent bindings."""
    token_body = _issue_runtime_token(client, session_source_id="openclaw-rebound")
    runtime_session = crud_runtime_session.get_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="openclaw",
        session_source_id="openclaw-rebound",
    )
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-rebound",
    )
    assert runtime_session is not None
    assert managed_agent is not None

    stale_session = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="openclaw",
        session_source_id="openclaw-stale-binding",
        runtime_principal_type="openclaw",
        runtime_principal_id="openclaw-stale-binding",
        runtime_principal_name="Stale OpenClaw",
        started_at=datetime.now(UTC) - timedelta(minutes=10),
        last_activity_at=datetime.now(UTC) - timedelta(minutes=10),
    )
    managed_agent.runtime_session_id = stale_session.id
    db_session.add(managed_agent)
    db_session.commit()

    managed_agent_id = str(managed_agent.id)
    runtime_session_id = str(runtime_session.id)
    pending_query_started = threading.Event()
    release_pending_query = threading.Event()
    load_pending = crud_agent_control_command.get_undelivered_for_agent

    def hold_pending_query(*args: Any, **kwargs: Any) -> Any:
        result = load_pending(*args, **kwargs)
        pending_query_started.set()
        assert release_pending_query.wait(5), "Greeting assertions did not finish"
        return result

    monkeypatch.setattr(
        crud_agent_control_command, "get_undelivered_for_agent", hold_pending_query
    )

    with client.websocket_connect(
        f"/api/v1/agents/control/ws?token={token_body['token']}"
    ) as websocket:
        try:
            connected = websocket.receive_json()
            assert pending_query_started.wait(5), "Pending-command query did not start"
            # Force the CI interleaving: the worker has an open savepoint while
            # these assertions run. Reloading expired fixture ORM rows here
            # would create a nested savepoint that the worker later discards.
            assert connected["type"] == "presence"
            assert connected["managed_agent_id"] == managed_agent_id
            assert connected["runtime_session_id"] == runtime_session_id
        finally:
            release_pending_query.set()

    db_session.expire_all()
    rebound_agent = crud_managed_agent.get_for_account(
        db_session,
        account_id=str(test_user.account_id),
        agent_id=str(managed_agent.id),
    )
    assert rebound_agent is not None
    assert rebound_agent.runtime_session_id is None


def test_controllable_agents_list_and_detail_expose_capabilities(
    client, db_session, test_user
):
    """Web/mobile clients should see explicit Agent Control capabilities."""
    _issue_runtime_token(client, session_source_id="openclaw-capabilities")
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-capabilities",
    )
    assert managed_agent is not None
    _mark_agent_control_configured(db_session, test_user, managed_agent)

    list_response = client.get("/api/v1/agents/control")
    assert list_response.status_code == 200
    items = list_response.json()["items"]
    item = next(agent for agent in items if agent["id"] == str(managed_agent.id))
    assert item["control_feature_name"] == "Agent Control"
    assert item["control_enabled"] is True
    assert item["control_online"] is False
    assert item["control_state"] == "plugin_configured"
    assert item["supports_new_session"] is True
    assert item["supports_existing_session"] is True
    assert item["supports_voice"] is True
    assert item["supports_interrupt"] is False
    assert "send_text_prompt" in item["control_capabilities"]
    assert "queue_prompt" in item["control_capabilities"]
    assert "approval_scope_always" in item["control_capabilities"]
    # Without reported capability ids only the minimal set is advertised.
    assert "request_takeover" not in item["control_capabilities"]
    assert item["control_offline_reason"] == "never_connected"
    assert item["supported_input_modes"] == ["text", "voice_transcript"]

    detail_response = client.get(f"/api/v1/agents/{managed_agent.id}")
    assert detail_response.status_code == 200
    detail_agent = detail_response.json()["agent"]
    assert detail_agent["control_enabled"] is True
    assert detail_agent["control_online"] is False
    assert detail_agent["control_state"] == "plugin_configured"
    assert detail_agent["control_offline_reason"] == "never_connected"

    # The account agents list carries the same control fields.
    all_agents = client.get("/api/v1/agents")
    assert all_agents.status_code == 200
    listed = next(
        agent
        for agent in all_agents.json()["items"]
        if agent["id"] == str(managed_agent.id)
    )
    assert listed["control_enabled"] is True
    assert listed["control_online"] is False
    assert listed["control_offline_reason"] == "never_connected"


def test_control_capabilities_require_explicit_plugin_config(
    client, db_session, test_user
):
    """Active agents must not look controllable until the runtime plugin is installed."""
    _issue_runtime_token(client, session_source_id="openclaw-without-control")
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-without-control",
    )
    assert managed_agent is not None

    list_response = client.get("/api/v1/agents/control")
    assert list_response.status_code == 200
    assert all(
        agent["id"] != str(managed_agent.id) for agent in list_response.json()["items"]
    )

    detail_response = client.get(f"/api/v1/agents/{managed_agent.id}")
    assert detail_response.status_code == 200
    detail_agent = detail_response.json()["agent"]
    assert detail_agent["control_enabled"] is False
    assert detail_agent["control_capabilities"] == []

    command_response = client.post(
        f"/api/v1/agents/{managed_agent.id}/control/commands",
        json={"message": "This should not route yet"},
    )
    assert command_response.status_code == 409
    assert "Agent Control plugin" in command_response.json()["detail"]


def test_control_config_without_plugin_validation_is_install_pending(
    client, db_session, test_user
):
    """CLI-written config should not look online until plugin validation passes."""
    _issue_runtime_token(client, session_source_id="openclaw-install-pending")
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-install-pending",
    )
    assert managed_agent is not None
    _mark_agent_control_install_pending(db_session, test_user, managed_agent)

    list_response = client.get("/api/v1/agents/control")
    assert list_response.status_code == 200
    items = list_response.json()["items"]
    item = next(agent for agent in items if agent["id"] == str(managed_agent.id))
    assert item["control_state"] == "install_pending"
    assert item["control_enabled"] is False
    assert item["control_online"] is False
    assert item["control_capabilities"] == []

    detail_response = client.get(f"/api/v1/agents/{managed_agent.id}")
    assert detail_response.status_code == 200
    detail_agent = detail_response.json()["agent"]
    assert detail_agent["control_state"] == "install_pending"
    assert detail_agent["control_enabled"] is False

    command_response = client.post(
        f"/api/v1/agents/{managed_agent.id}/control/commands",
        json={"message": "This should wait for plugin validation"},
    )
    assert command_response.status_code == 409
    assert "Agent Control plugin" in command_response.json()["detail"]


def test_capabilities_envelope_verifies_pending_cli_control_config(
    client, db_session, test_user
):
    """A live runtime plugin should promote CLI control config from pending."""
    token_body = _issue_runtime_token(
        client, session_source_id="openclaw-runtime-ready"
    )
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-runtime-ready",
    )
    assert managed_agent is not None
    _mark_agent_control_install_pending(db_session, test_user, managed_agent)

    with client.websocket_connect(
        f"/api/v1/agents/control/ws?token={token_body['token']}"
    ) as websocket:
        connected = websocket.receive_json()
        assert connected["type"] == "presence"
        assert "required_plugin_version" not in connected["payload"]
        websocket.send_json(
            {
                "type": "presence",
                "name": "capabilities",
                "message_id": "caps-1",
                "payload": {
                    "status": "online",
                    "capabilities": {
                        "new_session": True,
                        "existing_session": True,
                        "text": True,
                        "voice": True,
                    },
                },
            }
        )
        websocket.send_json(
            {"type": "heartbeat", "message_id": "hb-after-caps", "payload": {}}
        )
        assert websocket.receive_json()["name"] == "heartbeat"

        db_session.expire_all()
        list_response = client.get("/api/v1/agents/control")
        assert list_response.status_code == 200
        item = next(
            agent
            for agent in list_response.json()["items"]
            if agent["id"] == str(managed_agent.id)
        )
        assert item["control_enabled"] is True
        assert item["control_online"] is True
        assert item["control_state"] == "plugin_connected"
        assert "send_text_prompt" in item["control_capabilities"]


@patch("preloop.api.endpoints.agent_control.get_nats_client")
def test_runtime_control_validation_survives_later_cli_enrollment(
    mock_get_nats_client,
    client,
    db_session,
    test_user,
):
    """Runtime evidence and CLI config can arrive in either order."""
    _issue_runtime_token(client, session_source_id="openclaw-control-race")
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-control-race",
    )
    assert managed_agent is not None
    _mark_runtime_control_verified(db_session, test_user, managed_agent)
    _mark_agent_control_install_pending(db_session, test_user, managed_agent)

    list_response = client.get("/api/v1/agents/control")
    assert list_response.status_code == 200
    item = next(
        agent
        for agent in list_response.json()["items"]
        if agent["id"] == str(managed_agent.id)
    )
    assert item["control_enabled"] is True
    assert item["control_online"] is False
    assert item["control_state"] == "plugin_configured"

    mock_nats = MagicMock()
    mock_nats.is_connected = True
    mock_nats.publish = AsyncMock()
    mock_get_nats_client.return_value = mock_nats

    command_response = client.post(
        f"/api/v1/agents/{managed_agent.id}/control/commands",
        json={"message": "Keep working"},
    )
    assert command_response.status_code == 202
    mock_nats.publish.assert_awaited_once()


def test_capabilities_envelope_creates_plugin_control_enrollment_without_cli(
    client, db_session, test_user
):
    """Standalone plugin onboarding should not require a prior CLI enrollment."""
    token_body = _issue_runtime_token(client, session_source_id="openclaw-plugin-only")
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-plugin-only",
    )
    assert managed_agent is not None

    with client.websocket_connect(
        f"/api/v1/agents/control/ws?token={token_body['token']}"
    ) as websocket:
        assert websocket.receive_json()["type"] == "presence"
        websocket.send_json(
            {
                "type": "presence",
                "name": "capabilities",
                "message_id": "caps-standalone",
                "payload": {
                    "status": "online",
                    "capabilities": {"text": True, "voice": True},
                },
            }
        )
        websocket.send_json(
            {"type": "heartbeat", "message_id": "hb-standalone", "payload": {}}
        )
        assert websocket.receive_json()["name"] == "heartbeat"

        db_session.expire_all()
        enrollment = crud_managed_agent_enrollment.get_latest_for_agent_by_type(
            db_session,
            account_id=str(test_user.account_id),
            agent_id=str(managed_agent.id),
            enrollment_type="runtime_plugin_control",
        )
        assert enrollment is not None
        assert enrollment.validation_result["control_plugin_verified"] is True

        list_response = client.get("/api/v1/agents/control")
        item = next(
            agent
            for agent in list_response.json()["items"]
            if agent["id"] == str(managed_agent.id)
        )
        assert item["control_enabled"] is True
        assert item["control_online"] is True


def test_server_sidecar_floors_match_package_manifests() -> None:
    """Keep both connection requirements in sync with the shipped plugins."""
    root = Path(__file__).resolve().parents[3] / "runtime-plugins"
    expected = {
        runtime: json.loads((root / package / "package.json").read_text())["version"]
        for runtime, package in (
            ("claude_code", "claude-preloop"),
            ("codex", "codex-preloop"),
        )
    }
    assert REQUIRED_SIDECAR_VERSIONS == expected


def test_capabilities_envelope_verifies_codex_agent(client, db_session, test_user):
    """A Codex sidecar announcing runtime codex marks control verified."""
    token_body = _issue_runtime_token_for(
        client,
        session_source_type="codex",
        session_source_id="codex-runtime-ready",
        agent_kind="codex",
        runtime_principal_name="Codex CLI",
    )
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="codex",
        session_source_id="codex-runtime-ready",
    )
    assert managed_agent is not None
    assert managed_agent.agent_kind == "codex"
    _mark_agent_control_install_pending(db_session, test_user, managed_agent)

    with client.websocket_connect(
        f"/api/v1/agents/control/ws?token={token_body['token']}"
    ) as websocket:
        connected = websocket.receive_json()
        assert connected["type"] == "presence"
        assert (
            connected["payload"]["required_plugin_version"]
            == REQUIRED_SIDECAR_VERSIONS["codex"]
        )
        websocket.send_json(
            {
                "type": "presence",
                "name": "capabilities",
                "message_id": "caps-codex",
                "payload": {
                    "status": "online",
                    "protocol": "preloop.agent_control.v1",
                    "runtime": "codex",
                    "capabilities": {
                        "new_session": True,
                        "existing_session": True,
                        "text": True,
                        "interrupt": True,
                    },
                },
            }
        )
        websocket.send_json(
            {"type": "heartbeat", "message_id": "hb-codex", "payload": {}}
        )
        assert websocket.receive_json()["name"] == "heartbeat"

        db_session.expire_all()
        enrollment = crud_managed_agent_enrollment.get_latest_for_agent_by_type(
            db_session,
            account_id=str(test_user.account_id),
            agent_id=str(managed_agent.id),
            enrollment_type="cli_managed_config",
        )
        assert enrollment is not None
        assert enrollment.validation_result["control_plugin_verified"] is True
        assert (
            enrollment.validation_result["control_plugin_verification"]
            == "verified_by_runtime_connection"
        )

        list_response = client.get("/api/v1/agents/control")
        assert list_response.status_code == 200
        item = next(
            agent
            for agent in list_response.json()["items"]
            if agent["id"] == str(managed_agent.id)
        )
        assert item["control_enabled"] is True
        assert item["control_online"] is True
        assert item["control_state"] == "plugin_connected"
        assert item["supports_new_session"] is True


def test_agent_control_ws_command_result_is_persisted(
    client,
    db_session,
    test_user,
):
    """Runtime command results should become durable chat history."""
    token_body = _issue_runtime_token(client, session_source_id="openclaw-result")
    runtime_session = crud_runtime_session.get_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="openclaw",
        session_source_id="openclaw-result",
    )
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-result",
    )
    assert runtime_session is not None
    assert managed_agent is not None

    crud_agent_control_command.create_command(
        db_session,
        account_id=test_user.account_id,
        managed_agent_id=managed_agent.id,
        runtime_session_id=runtime_session.id,
        command_id="cmd-result-1",
        envelope={"type": "command", "message_id": "cmd-result-1"},
    )
    crud_agent_control_command.mark_delivered(
        db_session,
        account_id=test_user.account_id,
        command_id="cmd-result-1",
        delivered_at=datetime.now(UTC),
    )
    crud_runtime_session_activity.log_agent_control_message(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=runtime_session.id,
        message="Please acknowledge this command",
        status="queued",
        metadata={
            "command_id": "cmd-result-1",
            "managed_agent_id": str(managed_agent.id),
        },
    )

    with client.websocket_connect(
        f"/api/v1/agents/control/ws?token={token_body['token']}"
    ) as websocket:
        assert websocket.receive_json()["type"] == "presence"
        websocket.send_json(
            {
                "type": "status",
                "name": "command_result",
                "message_id": "result-1",
                "payload": {
                    "command_id": "cmd-result-1",
                    "status": "completed",
                    "reply_text": "ACK",
                    "exit_code": 0,
                },
            }
        )
        websocket.send_json({"type": "heartbeat", "message_id": "hb-2", "payload": {}})
        assert websocket.receive_json()["name"] == "heartbeat"

    activity = crud_runtime_session_activity.list_for_runtime_session(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=runtime_session.id,
    )
    command_activity = [
        item
        for item in activity
        if item.activity_type == "agent_control_message"
        and item.metadata_["command_id"] == "cmd-result-1"
    ]
    assert len(command_activity) == 2
    assert {item.summary for item in command_activity} == {
        "Please acknowledge this command",
        "ACK",
    }
    operator_message = next(
        item
        for item in command_activity
        if item.summary == "Please acknowledge this command"
    )
    agent_reply = next(item for item in command_activity if item.summary == "ACK")
    assert operator_message.status == "completed"
    assert agent_reply.status == "completed"
    assert agent_reply.metadata_["role"] == "assistant"
    db_session.expire_all()
    command = crud_agent_control_command.get_by_command_id(
        db_session,
        account_id=test_user.account_id,
        command_id="cmd-result-1",
        managed_agent_id=managed_agent.id,
    )
    payload = crud_agent_control_command.command_result_payload(command)
    assert payload is not None
    assert payload["reply_text"] == "ACK"

    with client.websocket_connect(
        f"/api/v1/agents/control/ws?token={token_body['token']}"
    ) as websocket:
        assert websocket.receive_json()["type"] == "presence"
        websocket.send_json(
            {
                "type": "status",
                "name": "command_result",
                "message_id": "result-1-repeat",
                "payload": {
                    "command_id": "cmd-result-1",
                    "status": "failed",
                    "reply_text": "should-not-stick",
                    "error": "should-not-stick",
                },
            }
        )
        websocket.send_json({"type": "heartbeat", "message_id": "hb-3", "payload": {}})
        assert websocket.receive_json()["name"] == "heartbeat"

    db_session.expire_all()
    repeated = crud_agent_control_command.get_by_command_id(
        db_session,
        account_id=test_user.account_id,
        command_id="cmd-result-1",
        managed_agent_id=managed_agent.id,
    )
    assert crud_agent_control_command.command_result_payload(repeated) == payload
    result_rows = [
        item
        for item in crud_runtime_session_activity.list_for_runtime_session(
            db_session,
            account_id=test_user.account_id,
            runtime_session_id=runtime_session.id,
        )
        if (item.metadata_ or {}).get("source") == "agent_control_result"
        or (item.activity_type == "agent_control_message" and item.summary == "ACK")
    ]
    assert len(result_rows) == 1


def test_agent_control_ws_command_error_marks_pre_ack_command_failed(
    client,
    db_session,
    test_user,
):
    """A command_error may land before ack and still mark the row terminal."""
    token_body = _issue_runtime_token(client, session_source_id="openclaw-error")
    runtime_session = crud_runtime_session.get_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="openclaw",
        session_source_id="openclaw-error",
    )
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-error",
    )
    assert runtime_session is not None
    assert managed_agent is not None

    crud_agent_control_command.create_command(
        db_session,
        account_id=test_user.account_id,
        managed_agent_id=managed_agent.id,
        runtime_session_id=runtime_session.id,
        command_id="cmd-error-pending",
        envelope={"type": "command", "message_id": "cmd-error-pending"},
    )
    crud_agent_control_command.mark_delivered(
        db_session,
        account_id=test_user.account_id,
        command_id="cmd-error-pending",
        delivered_at=datetime.now(UTC),
    )

    with client.websocket_connect(
        f"/api/v1/agents/control/ws?token={token_body['token']}"
    ) as websocket:
        assert websocket.receive_json()["type"] == "presence"
        websocket.send_json(
            {
                "type": "status",
                "name": "command_error",
                "message_id": "error-1",
                "payload": {
                    "command_id": "cmd-error-pending",
                    "status": "failed",
                    "error": "runtime crashed",
                },
            }
        )
        websocket.send_json(
            {"type": "heartbeat", "message_id": "hb-err", "payload": {}}
        )
        assert websocket.receive_json()["name"] == "heartbeat"

    db_session.expire_all()
    command = crud_agent_control_command.get_by_command_id(
        db_session,
        account_id=test_user.account_id,
        command_id="cmd-error-pending",
        managed_agent_id=managed_agent.id,
    )
    assert command is not None
    assert command.status == "failed"
    payload = crud_agent_control_command.command_result_payload(command)
    assert payload is not None
    assert payload["error"] == "runtime crashed"


@patch("preloop.api.endpoints.agent_control.get_nats_client")
def test_agent_control_command_publishes_to_agent_subject(
    mock_get_nats_client,
    client,
    db_session,
    test_user,
):
    """Operator text commands should publish a typed command envelope."""
    _issue_runtime_token(client, session_source_id="openclaw-command")
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-command",
    )
    assert managed_agent is not None
    _mark_agent_control_configured(db_session, test_user, managed_agent)

    mock_nats = MagicMock()
    mock_nats.is_connected = True
    mock_nats.publish = AsyncMock()
    mock_get_nats_client.return_value = mock_nats

    response = client.post(
        f"/api/v1/agents/{managed_agent.id}/control/commands",
        json={
            "message": "Can you inspect the failing test?",
            "metadata": {"via": "ui"},
        },
    )

    assert response.status_code == 202
    body = response.json()
    assert body["managed_agent_id"] == str(managed_agent.id)
    assert body["published"] is True
    assert body["local_delivery"] is False
    assert body["session_mode"] == "current"
    assert body["subject"] == f"agent-control.commands.{managed_agent.id}"
    assert body["command_envelope"]["payload"]["session_mode"] == "current"

    mock_nats.publish.assert_awaited_once()
    subject, payload = mock_nats.publish.await_args.args
    assert subject == f"agent-control.commands.{managed_agent.id}"
    envelope = json.loads(payload.decode("utf-8"))
    assert envelope["type"] == "command"
    assert envelope["name"] == "send_message"
    assert envelope["payload"]["text"] == "Can you inspect the failing test?"
    assert envelope["payload"]["metadata"] == {"via": "ui"}
    assert envelope["payload"]["input_mode"] == "text"

    activity = crud_runtime_session_activity.list_for_runtime_session(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=managed_agent.runtime_session_id,
    )
    command_activity = [
        item for item in activity if item.activity_type == "agent_control_message"
    ]
    assert len(command_activity) == 1
    assert command_activity[0].summary == "Can you inspect the failing test?"
    assert command_activity[0].status == "queued"
    assert command_activity[0].metadata_["command_id"] == body["command_id"]


@patch("preloop.api.endpoints.agent_control.get_nats_client")
def test_agent_control_prompt_targets_existing_session(
    mock_get_nats_client,
    client,
    db_session,
    test_user,
):
    """Prompt route should expose existing-session routing semantics."""
    _issue_runtime_token(client, session_source_id="openclaw-existing-session")
    runtime_session = crud_runtime_session.get_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="openclaw",
        session_source_id="openclaw-existing-session",
    )
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-existing-session",
    )
    assert runtime_session is not None
    assert managed_agent is not None
    _mark_agent_control_configured(db_session, test_user, managed_agent)

    mock_nats = MagicMock()
    mock_nats.is_connected = True
    mock_nats.publish = AsyncMock()
    mock_get_nats_client.return_value = mock_nats

    response = client.post(
        f"/api/v1/agents/{managed_agent.id}/control/prompts",
        json={
            "message": "Continue the current task",
            "target_session_id": str(runtime_session.id),
            "metadata": {"source": "web"},
        },
    )

    assert response.status_code == 202
    body = response.json()
    assert body["session_mode"] == "existing"
    assert body["target_session_id"] == str(runtime_session.id)
    payload = body["command_envelope"]["payload"]
    assert payload["session_mode"] == "existing"
    assert payload["target_session_id"] == str(runtime_session.id)
    assert payload["session_source_id"] == runtime_session.session_source_id
    assert payload["session_reference"] == runtime_session.session_reference
    assert payload["start_new_session"] is False
    assert body["session_source_id"] == runtime_session.session_source_id
    assert body["session_reference"] == runtime_session.session_reference

    activity = crud_runtime_session_activity.list_for_runtime_session(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=runtime_session.id,
    )
    command_activity = [
        item for item in activity if item.activity_type == "agent_control_message"
    ]
    assert len(command_activity) == 1
    assert command_activity[0].summary == "Continue the current task"
    assert command_activity[0].metadata_["session_mode"] == "existing"
    assert command_activity[0].metadata_["target_session_id"] == str(runtime_session.id)


@patch("preloop.api.endpoints.agent_control.get_nats_client")
def test_agent_control_existing_session_envelope_includes_native_ids(
    mock_get_nats_client,
    client,
    db_session,
    test_user,
):
    """Existing-session commands persist the target's native resume identity.

    Clients keep sending the Preloop runtime-session UUID. The sidecar
    resumes by session_source_id, so the outbound envelope must carry that
    native id (and session_reference) even when they differ from the
    managed agent's durable source id.
    """
    token_response = client.post(
        "/api/v1/auth/runtime-sessions/token",
        json={
            "session_source_type": "claude_code",
            "session_source_id": "claude-principal-host",
            "session_reference": "/tmp/claude.json",
            "runtime_principal_name": "Claude Code",
        },
    )
    assert token_response.status_code == 201
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="claude_code",
        session_source_id="claude-principal-host",
    )
    assert managed_agent is not None
    _mark_agent_control_configured(db_session, test_user, managed_agent)

    native_session = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="claude_code",
        session_source_id="ses_native_abc123",
        session_reference="resume:ses_native_abc123",
        runtime_principal_type="claude_code",
        runtime_principal_id="claude-principal-host",
        runtime_principal_name="Claude Code",
        started_at=datetime.now(UTC),
        last_activity_at=datetime.now(UTC),
    )
    managed_agent.control_last_heartbeat_at = datetime.now(UTC)
    managed_agent.control_reachable_session_ids = ["ses_native_abc123"]
    crud_runtime_session.record_start_directory(
        db_session, session=native_session, cwd="/tmp/example", control_owned=True
    )
    db_session.commit()

    mock_nats = MagicMock()
    mock_nats.is_connected = True
    mock_nats.publish = AsyncMock()
    mock_get_nats_client.return_value = mock_nats

    request_json = {
        "message": "Resume the ended investigation",
        "target_session_id": str(native_session.id),
        "session_source_id": "client-must-not-win",
        "session_reference": "client-supplied-ref",
        "metadata": {"source": "ios"},
    }
    parsed = AgentControlSendMessageRequest.model_validate(request_json)
    assert "session_source_id" not in AgentControlSendMessageRequest.model_fields
    assert "session_reference" not in AgentControlSendMessageRequest.model_fields
    assert "session_source_id" not in parsed.model_dump()
    assert "session_reference" not in parsed.model_dump()

    with patch(
        "preloop.services.talk_capabilities.sidecar_features",
        return_value={
            "capabilities": {"start_directory": True, "command_session": True}
        },
    ):
        response = client.post(
            f"/api/v1/agents/{managed_agent.id}/control/commands",
            json=request_json,
        )

    assert response.status_code == 202
    body = response.json()
    assert body["session_mode"] == "existing"
    assert body["target_session_id"] == str(native_session.id)
    assert body["session_source_id"] == "ses_native_abc123"
    assert body["session_reference"] == "resume:ses_native_abc123"
    payload = body["command_envelope"]["payload"]
    assert payload["target_session_id"] == str(native_session.id)
    assert payload["session_source_id"] == "ses_native_abc123"
    assert payload["session_reference"] == "resume:ses_native_abc123"

    record = crud_agent_control_command.get_by_command_id(
        db_session,
        account_id=test_user.account_id,
        command_id=body["command_id"],
    )
    assert record is not None
    persisted = record.envelope["payload"]
    assert persisted["target_session_id"] == str(native_session.id)
    assert persisted["session_source_id"] == "ses_native_abc123"
    assert persisted["session_reference"] == "resume:ses_native_abc123"


@patch("preloop.api.endpoints.agent_control.get_nats_client")
def test_agent_control_prompt_can_request_new_session(
    mock_get_nats_client,
    client,
    db_session,
    test_user,
):
    """Prompt route should let adapters create a new controlled session."""
    _issue_runtime_token(client, session_source_id="openclaw-new-session")
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-new-session",
    )
    assert managed_agent is not None
    _mark_agent_control_configured(db_session, test_user, managed_agent)

    mock_nats = MagicMock()
    mock_nats.is_connected = True
    mock_nats.publish = AsyncMock()
    mock_get_nats_client.return_value = mock_nats

    response = client.post(
        f"/api/v1/agents/{managed_agent.id}/control/prompts",
        json={
            "message": "Start a fresh investigation",
            "start_new_session": True,
            "metadata": {"source": "mobile"},
        },
    )

    assert response.status_code == 202
    body = response.json()
    assert body["session_mode"] == "new"
    assert body["target_session_id"] is not None
    assert body["target_session_id"] != body["runtime_session_id"]
    history_session = crud_runtime_session.get_account_session(
        db_session,
        account_id=str(test_user.account_id),
        runtime_session_id=body["target_session_id"],
    )
    assert history_session is not None
    assert body["session_source_id"] == history_session.session_source_id
    assert body["session_reference"] == history_session.session_reference
    assert history_session.session_source_id.startswith("openclaw-new-session-")
    assert history_session.session_reference == "Agent Control new session"
    payload = body["command_envelope"]["payload"]
    assert payload["session_mode"] == "new"
    assert payload["start_new_session"] is True
    assert payload["target_session_id"] is None

    existing_activity = crud_runtime_session_activity.list_for_runtime_session(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=body["runtime_session_id"],
    )
    assert all(
        item.summary != "Start a fresh investigation" for item in existing_activity
    )

    new_session_activity = crud_runtime_session_activity.list_for_runtime_session(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=body["target_session_id"],
    )
    command_activity = [
        item
        for item in new_session_activity
        if item.activity_type == "agent_control_message"
    ]
    assert len(command_activity) == 1
    assert command_activity[0].summary == "Start a fresh investigation"
    assert command_activity[0].metadata_["session_mode"] == "new"
    assert command_activity[0].metadata_["start_new_session"] is True


@patch("preloop.api.endpoints.agent_control.get_nats_client")
def test_agent_control_voice_transcript_alias_routes_prompt(
    mock_get_nats_client,
    client,
    db_session,
    test_user,
):
    """Mobile voice alias should use the same command envelope shape."""
    _issue_runtime_token(client, session_source_id="openclaw-voice")
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-voice",
    )
    assert managed_agent is not None
    _mark_agent_control_configured(db_session, test_user, managed_agent)

    mock_nats = MagicMock()
    mock_nats.is_connected = True
    mock_nats.publish = AsyncMock()
    mock_get_nats_client.return_value = mock_nats

    response = client.post(
        f"/api/v1/agents/{managed_agent.id}/control/voice-transcripts",
        json={
            "transcript": "Summarize what you are doing",
            "voice": {"locale": "en-US", "duration_ms": 2500},
            "metadata": {"device": "watch"},
        },
    )

    assert response.status_code == 202
    body = response.json()
    payload = body["command_envelope"]["payload"]
    assert payload["text"] == "Summarize what you are doing"
    assert payload["input_mode"] == "voice_transcript"
    assert payload["voice"] == {"locale": "en-US", "duration_ms": 2500}
    assert payload["metadata"] == {"device": "watch"}


@patch("preloop.api.endpoints.agent_control.get_nats_client")
def test_agent_control_takeover_honors_start_new_session(
    mock_get_nats_client,
    client,
    db_session,
    test_user,
):
    """Worktree takeover must mint a new session, not attach to current."""
    _issue_runtime_token(client, session_source_id="openclaw-takeover-new")
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-takeover-new",
    )
    assert managed_agent is not None
    _mark_agent_control_configured(db_session, test_user, managed_agent)

    mock_nats = MagicMock()
    mock_nats.is_connected = True
    mock_nats.publish = AsyncMock()
    mock_get_nats_client.return_value = mock_nats

    response = client.post(
        f"/api/v1/agents/{managed_agent.id}/control/takeover",
        json={"start_new_session": True, "spawn_worktree": True},
    )

    assert response.status_code == 202
    body = response.json()
    assert body["session_mode"] == "new"
    payload = body["command_envelope"]["payload"]
    assert payload["session_mode"] == "new"
    assert payload["spawn_worktree"] is True


def test_agent_control_ws_evicts_previous_connection_with_close_4000(
    client, db_session, test_user, caplog, monkeypatch
):
    """Second WebSocket for the same agent evicts the first with close 4000."""
    # App logging configuration replaces root handlers. Capture this logger
    # directly so the eviction assertion also runs under the real app fixture.
    control_logger = logging.getLogger("preloop.api.endpoints.agent_control")
    monkeypatch.setattr(control_logger, "propagate", False)
    monkeypatch.setattr(
        control_logger, "handlers", [*control_logger.handlers, caplog.handler]
    )
    token_body = _issue_runtime_token(client, session_source_id="openclaw-eviction")
    url = f"/api/v1/agents/control/ws?token={token_body['token']}"

    with caplog.at_level(logging.WARNING, logger="preloop.api.endpoints.agent_control"):
        with client.websocket_connect(url) as ws1:
            connected1 = ws1.receive_json()
            assert connected1["type"] == "presence"
            assert connected1["name"] == "connected"

            # Open a second connection for the same agent.
            with client.websocket_connect(url) as ws2:
                connected2 = ws2.receive_json()
                assert connected2["type"] == "presence"
                assert connected2["name"] == "connected"

                # The first connection must have been evicted with code 4000.
                with pytest.raises(WebSocketDisconnect) as exc_info:
                    ws1.receive_json()
                assert exc_info.value.code == 4000

                # The newest connection receives subsequent commands.
                ws2.send_json(
                    {
                        "type": "heartbeat",
                        "message_id": "hb-evict",
                        "payload": {},
                    }
                )
                ack = ws2.receive_json()
                assert ack["type"] == "ack"
                assert ack["name"] == "heartbeat"
                assert ack["message_id"] == "hb-evict"

    # A warning was logged mentioning the eviction.
    eviction_warnings = [
        r
        for r in caplog.records
        if r.levelno >= logging.WARNING and "Evicting" in r.message
    ]
    assert len(eviction_warnings) == 1
    assert "superseded" in eviction_warnings[0].message


def test_agent_control_ws_evicted_connection_does_not_clear_agent_binding(
    client, db_session, test_user
):
    """An evicted connection must not mark the agent offline on teardown."""
    token_body = _issue_runtime_token(
        client, session_source_id="openclaw-evict-binding"
    )
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-evict-binding",
    )
    assert managed_agent is not None
    url = f"/api/v1/agents/control/ws?token={token_body['token']}"

    with client.websocket_connect(url) as ws1:
        assert ws1.receive_json()["type"] == "presence"

        with client.websocket_connect(url) as ws2:
            assert ws2.receive_json()["type"] == "presence"

            # Drain the eviction close on ws1 so its handler finishes.
            with pytest.raises(WebSocketDisconnect):
                ws1.receive_json()

        # ws1's handler is done; ws2 just exited its context -- that is
        # the ACTIVE disconnect. Only ws2 should mark the agent offline.
        db_session.expire_all()
        refreshed = crud_managed_agent.get_for_account(
            db_session,
            account_id=str(test_user.account_id),
            agent_id=str(managed_agent.id),
        )
        assert refreshed is not None
        # After ws2 (the active binding) disconnects, the session is cleared.
        assert refreshed.runtime_session_id is None


def test_agent_control_ws_persists_heartbeat_for_other_replicas(
    client, db_session, test_user
):
    """Presence has to outlive this process: api runs more than one replica."""
    token_body = _issue_runtime_token(client, session_source_id="openclaw-heartbeat")
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-heartbeat",
    )
    assert managed_agent is not None

    url = f"/api/v1/agents/control/ws?token={token_body['token']}"
    with client.websocket_connect(url) as websocket:
        assert websocket.receive_json()["type"] == "presence"
        websocket.send_json(
            {
                "type": "heartbeat",
                "message_id": "hb-persist",
                "payload": {"session_mode": "local"},
            }
        )
        assert websocket.receive_json()["type"] == "ack"

        db_session.expire_all()
        refreshed = crud_managed_agent.get_for_account(
            db_session,
            account_id=str(test_user.account_id),
            agent_id=str(managed_agent.id),
        )
        assert refreshed is not None
        assert refreshed.control_last_heartbeat_at is not None
        assert refreshed.control_session_mode == "local"
        beat = refreshed.control_last_heartbeat_at
        if beat.tzinfo is None:
            beat = beat.replace(tzinfo=UTC)
        # Fresh enough that a replica with no socket calls this agent online.
        assert control_heartbeat_is_fresh(beat)

    # A clean close retires presence instead of waiting out the window.
    db_session.expire_all()
    after_close = crud_managed_agent.get_for_account(
        db_session,
        account_id=str(test_user.account_id),
        agent_id=str(managed_agent.id),
    )
    assert after_close is not None
    assert after_close.control_last_heartbeat_at is None
    assert control_heartbeat_is_fresh(after_close.control_last_heartbeat_at) is False


def test_agent_control_ws_reconnect_keeps_the_newer_heartbeat(
    client, db_session, test_user
):
    """A late close from an evicted socket must not report the agent offline."""
    token_body = _issue_runtime_token(client, session_source_id="openclaw-hb-evict")
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-hb-evict",
    )
    assert managed_agent is not None
    url = f"/api/v1/agents/control/ws?token={token_body['token']}"

    with client.websocket_connect(url) as ws1:
        assert ws1.receive_json()["type"] == "presence"

        with client.websocket_connect(url) as ws2:
            assert ws2.receive_json()["type"] == "presence"

            # ws1 is evicted and tears down after ws2 already registered.
            with pytest.raises(WebSocketDisconnect):
                ws1.receive_json()

            db_session.expire_all()
            refreshed = crud_managed_agent.get_for_account(
                db_session,
                account_id=str(test_user.account_id),
                agent_id=str(managed_agent.id),
            )
            assert refreshed is not None
            assert refreshed.control_last_heartbeat_at is not None


def test_agent_control_ws_closes_a_socket_that_went_silent(
    client, db_session, test_user
):
    """A half-open socket must be closed so presence can be retired.

    The plugin beats every 30s. Two receive timeouts in a row is 120s of
    silence, past the presence window, so the socket-holding replica has to
    let go: otherwise its in-process registry keeps answering "online" while
    every other replica has already timed the heartbeat out.
    """
    token_body = _issue_runtime_token(client, session_source_id="openclaw-silent")
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id="openclaw-silent",
    )
    assert managed_agent is not None
    url = f"/api/v1/agents/control/ws?token={token_body['token']}"

    # Shrink the window so the test costs milliseconds, not four minutes.
    with patch(
        "preloop.api.endpoints.agent_control.AGENT_CONTROL_RECEIVE_TIMEOUT_SECONDS",
        0.05,
    ):
        with client.websocket_connect(url) as websocket:
            assert websocket.receive_json()["type"] == "presence"
            # First timeout pings, second closes.
            assert websocket.receive_json() == {"type": "ping"}
            with pytest.raises(WebSocketDisconnect):
                websocket.receive_json()

    # The registry entry is gone and the heartbeat with it, so every replica
    # reports the same agent offline.
    assert agent_control_snapshot(str(managed_agent.id)).get("online") is not True
    db_session.expire_all()
    refreshed = crud_managed_agent.get_for_account(
        db_session,
        account_id=str(test_user.account_id),
        agent_id=str(managed_agent.id),
    )
    assert refreshed is not None
    assert refreshed.control_last_heartbeat_at is None


def test_agent_control_ws_stays_open_while_the_agent_talks(
    client, db_session, test_user
):
    """One quiet window is a busy plugin, not a dead one: the counter resets."""
    token_body = _issue_runtime_token(client, session_source_id="openclaw-talkative")
    url = f"/api/v1/agents/control/ws?token={token_body['token']}"

    with patch(
        "preloop.api.endpoints.agent_control.AGENT_CONTROL_RECEIVE_TIMEOUT_SECONDS",
        0.05,
    ):
        with client.websocket_connect(url) as websocket:
            assert websocket.receive_json()["type"] == "presence"
            for index in range(3):
                # Let one window lapse, then speak: the socket must survive.
                assert websocket.receive_json() == {"type": "ping"}
                websocket.send_json(
                    {
                        "type": "heartbeat",
                        "message_id": f"hb-quiet-{index}",
                        "payload": {},
                    }
                )
                ack = websocket.receive_json()
                assert ack["type"] == "ack"
                assert ack["message_id"] == f"hb-quiet-{index}"
