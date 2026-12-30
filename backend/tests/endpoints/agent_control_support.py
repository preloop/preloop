"""Create enrolled agents and durable commands for agent control tests."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_agent_control_command,
    crud_managed_agent,
    crud_managed_agent_enrollment,
)


# CI tracks dotted module references in tests. Consumers exercise this
# endpoint over HTTP and WebSockets without importing its implementation.
HTTP_DEPENDENCIES = ("preloop.api.endpoints.agent_control",)


def _issue_runtime_token(
    client: TestClient, *, session_source_id: str
) -> dict[str, Any]:
    """Start a runtime session using the same API as the agent."""
    response = client.post(
        "/api/v1/auth/runtime-sessions/token",
        json={
            "session_source_type": "openclaw",
            "session_source_id": session_source_id,
            "session_reference": "/tmp/openclaw.json",
            "runtime_principal_name": "OpenClaw Persistence Agent",
        },
    )
    assert response.status_code == 201
    return response.json()


def _mark_agent_control_configured(
    db_session: Session, test_user: models.User, managed_agent: models.ManagedAgent
) -> None:
    """Record a validated control configuration for an enrolled agent."""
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
        validation_result={
            "control_channel_configured": True,
            "control_ws_url_ok": True,
            "control_bearer_token_ok": True,
        },
    )


def _setup_controllable_agent(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    *,
    session_source_id: str,
) -> tuple[models.ManagedAgent, dict[str, Any]]:
    """Return a controllable agent and its runtime token response."""
    token_body = _issue_runtime_token(client, session_source_id=session_source_id)
    managed_agent = crud_managed_agent.get_by_source(
        db_session,
        account_id=str(test_user.account_id),
        session_source_type="openclaw",
        session_source_id=session_source_id,
    )
    assert managed_agent is not None
    _mark_agent_control_configured(db_session, test_user, managed_agent)
    return managed_agent, token_body


def _persist_command(
    db_session: Session,
    test_user: models.User,
    managed_agent: models.ManagedAgent,
    *,
    command_id: str | None = None,
    text: str = "persisted command",
    expires_at: datetime | None = None,
) -> models.AgentControlCommand:
    """Persist a pending command for the agent's current session."""
    command_id = command_id or str(uuid.uuid4())
    envelope = {
        "type": "command",
        "name": "send_message",
        "message_id": command_id,
        "account_id": str(test_user.account_id),
        "managed_agent_id": str(managed_agent.id),
        "runtime_session_id": str(managed_agent.runtime_session_id),
        "session_source_type": managed_agent.session_source_type,
        "session_source_id": managed_agent.session_source_id,
        "timestamp": datetime.now(UTC).isoformat(),
        "payload": {"text": text, "session_mode": "current"},
    }
    return crud_agent_control_command.create_command(
        db_session,
        account_id=test_user.account_id,
        managed_agent_id=managed_agent.id,
        runtime_session_id=managed_agent.runtime_session_id,
        command_id=command_id,
        envelope=envelope,
        source="console",
        created_by_user_id=test_user.id,
        expires_at=expires_at or (datetime.now(UTC) + timedelta(hours=1)),
    )
