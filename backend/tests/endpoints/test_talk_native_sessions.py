"""Native Talk routing through the HTTP endpoints and a real database."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session
from fastapi.testclient import TestClient

from preloop.api.endpoints.agent_control import _mark_control_verified_from_capabilities
from preloop.models.crud.agent_control_connection import AgentControlConnectionContext
from preloop.schemas.agent_control import AgentControlInboundEnvelope
from preloop.models import models
from preloop.models.crud import (
    crud_runtime_session,
    crud_agent_control_command,
    crud_managed_agent_enrollment,
    crud_runtime_session_activity,
)
from preloop.services.agent_session_lineage import register_session_start
from tests.endpoints.test_agent_control_persistence import _setup_controllable_agent


def native_session(
    client: TestClient,
    db: Session,
    user: models.User,
    kind: str = "claude_code",
    talk_capabilities: dict[str, bool] | None = None,
    external_session_id: str = "example-native",
) -> tuple[Any, Any]:
    """Create an enrolled host and one native sidecar conversation."""
    agent, _ = _setup_controllable_agent(
        client, db, user, session_source_id="example-host"
    )
    agent.agent_kind = kind
    agent.session_source_type = kind
    agent.control_last_heartbeat_at = datetime.now(UTC)
    agent.control_reachable_session_ids = []
    agent.control_connection_id = uuid4()
    enrollment = crud_managed_agent_enrollment.get_latest_for_agent_by_type(
        db,
        account_id=user.account_id,
        agent_id=agent.id,
        enrollment_type="runtime_plugin_control",
    )
    if enrollment is None:
        enrollment = crud_managed_agent_enrollment.get_latest_for_agent_by_type(
            db,
            account_id=user.account_id,
            agent_id=agent.id,
            enrollment_type="cli_managed_config",
        )
    enrollment.validation_result = {
        **enrollment.validation_result,
        "talk_connection_id": str(agent.control_connection_id),
        # The user-facing list never names command_session; the features
        # map does, as the real plugins send it.
        "control_capability_ids": ["send_text_prompt", "start_new_session"],
        "talk_capabilities": talk_capabilities
        if talk_capabilities is not None
        else {
            "start_directory": True,
            "command_session": True,
            "followup_prompts": True,
        },
    }
    db.commit()
    result = register_session_start(
        db,
        account_id=user.account_id,
        principal_type=kind,
        principal_id=agent.session_source_id,
        principal_name="Example agent",
        external_session_id=external_session_id,
        cwd="/tmp/example project",
        control_owned=True,
    )
    session = crud_runtime_session.get_account_session(
        db, account_id=user.account_id, runtime_session_id=result.runtime_session_id
    )
    session.turn_state = "your_turn"
    db.commit()
    return agent, session


@pytest.mark.parametrize("endpoint", ["note", "prompt"])
def test_idle_input_resumes_exact_native_session(
    client: TestClient, db_session: Session, test_user: models.User, endpoint: str
) -> None:
    agent, session = native_session(client, db_session, test_user)
    with patch(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        new_callable=AsyncMock,
        return_value=True,
    ) as send:
        if endpoint == "note":
            response = client.post(
                "/api/v1/operator-notes",
                json={
                    "text": "Continue the example",
                    "runtime_session_id": str(session.id),
                },
            )
        else:
            response = client.post(
                f"/api/v1/agents/{agent.id}/control/prompts",
                json={
                    "message": "Continue the example",
                    "target_session_id": str(session.id),
                },
            )
    assert response.status_code in {201, 202}, response.text
    command = crud_agent_control_command.get_by_command_id(
        db_session,
        account_id=test_user.account_id,
        command_id=response.json()["command_id"],
    )
    assert command.kind == "command"
    assert command.runtime_session_id == session.id
    payload = send.call_args.kwargs["envelope"].payload
    assert payload["session_source_id"] == "example-native"
    assert payload["working_directory"] == "/tmp/example project"


@pytest.mark.parametrize("interrupt", [False, True])
def test_opencode_existing_session_is_addressed_by_its_ses_id(
    client: TestClient, db_session: Session, test_user: models.User, interrupt: bool
) -> None:
    """OpenCode addresses a session only by its bare ``ses_`` id."""
    agent, session = native_session(
        client,
        db_session,
        test_user,
        "opencode",
        external_session_id="ses_example123",
    )
    assert session.session_source_id.endswith(":ses_example123")
    # The OpenCode plugin does not report a reachable-session list.
    agent.control_reachable_session_ids = None
    db_session.commit()
    with patch(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        new_callable=AsyncMock,
        return_value=True,
    ) as send:
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/commands",
            json={
                "message": "Interrupt" if interrupt else "Continue the example",
                "interrupt": interrupt,
                "target_session_id": str(session.id),
            },
        )
    assert response.status_code in {201, 202}, response.text
    payload = send.call_args.kwargs["envelope"].payload
    assert payload["session_source_id"] == "ses_example123"


@pytest.mark.parametrize("state,owned", [("working", True), ("your_turn", False)])
def test_busy_owned_prompt_and_interactive_note(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    state: str,
    owned: bool,
) -> None:
    agent, session = native_session(client, db_session, test_user)
    session.turn_state, session.control_owned = state, owned
    db_session.commit()
    with patch(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        new_callable=AsyncMock,
        return_value=True,
    ) as send:
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={"message": "Example follow-up", "target_session_id": str(session.id)},
        )
    assert response.status_code == 202, response.text
    body = response.json()
    # Never a note: a busy turn queues the prompt, a terminal session queues
    # it for its hooks.
    assert body["note_id"] is None
    assert body["delivery"] == "queued"
    if owned:
        send.assert_called_once()
    else:
        send.assert_not_called()


def test_offline_idle_note_refuses_with_local_resume_command(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    agent, session = native_session(client, db_session, test_user)
    agent.control_last_heartbeat_at = datetime.now(UTC).replace(
        tzinfo=None
    ) - timedelta(hours=1)
    db_session.commit()
    response = client.post(
        "/api/v1/operator-notes",
        json={"text": "Continue", "runtime_session_id": str(session.id)},
    )
    assert response.status_code == 409, response.text
    assert (
        response.json()["detail"]["resume_command"]
        == "cd '/tmp/example project' && claude --resume example-native"
    )


def test_resume_cancels_only_pending_notes(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    agent, session = native_session(client, db_session, test_user)
    notes = []
    for state in ("pending", "delivered"):
        note = crud_agent_control_command.create_note(
            db_session,
            account_id=test_user.account_id,
            managed_agent_id=agent.id,
            runtime_session_id=session.id,
            note_id=str(uuid4()),
            body="Earlier example",
            envelope={},
            author_display="Jane Doe",
            author_auth_method="session",
            created_by_user_id=test_user.id,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        note.status = state
        db_session.commit()
        notes.append(note)
    with patch(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        new_callable=AsyncMock,
        return_value=True,
    ):
        response = client.post(
            "/api/v1/operator-notes",
            json={"text": "Resume the example", "runtime_session_id": str(session.id)},
        )
    assert response.status_code == 201, response.text
    for note in notes:
        db_session.refresh(note)
    assert [note.status for note in notes] == ["cancelled", "delivered"]


@pytest.mark.parametrize("kind", ["claude_code", "codex", "opencode", "custom"])
def test_new_command_binds_hook_session_among_other_live_sessions(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    kind: str,
) -> None:
    """The hook, command, progress and result share one native conversation."""
    from types import SimpleNamespace
    from preloop.api.endpoints import agent_control
    from preloop.schemas.agent_control import AgentControlInboundEnvelope

    agent, unrelated = native_session(client, db_session, test_user, kind)
    if kind == "custom":
        agent.agent_kind = "codex"
        db_session.commit()
    with patch.object(
        agent_control.agent_control_manager,
        "send_to_agent",
        new_callable=AsyncMock,
        return_value=True,
    ):
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={
                "message": "A separate example",
                "start_new_session": True,
                "working_directory": "/tmp/second-example",
            },
        )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["runtime_session_id"] is None
    assert body["target_session_id"] is None
    command = crud_agent_control_command.get_by_command_id(
        db_session, account_id=test_user.account_id, command_id=body["command_id"]
    )
    assert command.runtime_session_id is None
    hook = register_session_start(
        db_session,
        account_id=test_user.account_id,
        principal_type=kind,
        principal_id=agent.session_source_id,
        principal_name="Example agent",
        external_session_id="second-native",
        cwd="/tmp/second-example",
        control_owned=True,
    )
    crud_agent_control_command.mark_delivered(
        db_session,
        account_id=test_user.account_id,
        managed_agent_id=agent.id,
        command_id=command.command_id,
        delivered_at=datetime.now(UTC),
    )
    context = SimpleNamespace(
        account_id=test_user.account_id,
        managed_agent_id=agent.id,
        agent_kind=agent.agent_kind,
        managed_agent_session_source_type=kind,
        managed_agent_session_source_id=agent.session_source_id,
    )
    # The first prompt of a new conversation carried an image.
    image_id = str(uuid4())
    command.envelope = {
        **command.envelope,
        "payload": {
            **command.envelope.get("payload", {}),
            "attachments": [
                {
                    "attachment_id": image_id,
                    "filename": "example.png",
                    "content_type": "image/png",
                }
            ],
        },
    }
    db_session.flush()
    inbound = AgentControlInboundEnvelope(
        type="event",
        name="command_session",
        payload={
            "command_id": command.command_id,
            "native_session_id": "second-native",
            "working_directory": "/tmp/second-example",
        },
    )
    with patch.object(agent_control, "emit_account_event"):
        agent_control._bind_command_session(db_session, context, inbound)
    db_session.refresh(command)
    assert str(command.runtime_session_id) == hook.runtime_session_id
    assert command.runtime_session_id != unrelated.id
    assert agent_control._resolve_command_progress_target(
        db_session, context, command.command_id
    ) == (str(test_user.account_id), hook.runtime_session_id)
    bound = crud_runtime_session.get_account_session(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=hook.runtime_session_id,
    )
    assert bound.start_directory == "/tmp/second-example"
    assert bound.control_owned is True
    # The prompt row written at bind time keeps the thumbnail.
    prompt = crud_runtime_session_activity.command_message(
        db_session, account_id=test_user.account_id, command_id=command.command_id
    )
    assert prompt is not None
    [entry] = prompt.metadata_["attachments"]
    assert entry["attachment_id"] == image_id
    assert entry["kind"] == "image"
    assert entry["preview_url"].endswith(f"/attachments/{image_id}/preview")


def test_old_opencode_plugin_new_command_keeps_a_tracking_session(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
) -> None:
    """A plugin that never reports command_session still gets a session row."""
    from preloop.api.endpoints import agent_control

    agent, _ = native_session(
        client,
        db_session,
        test_user,
        "opencode",
        talk_capabilities={"start_directory": True},
    )
    with patch.object(
        agent_control.agent_control_manager,
        "send_to_agent",
        new_callable=AsyncMock,
        return_value=True,
    ):
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={"message": "An example", "start_new_session": True},
        )
    assert response.status_code == 202, response.text
    assert response.json()["target_session_id"] is not None


def test_polling_a_queued_expired_command_is_terminal(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An offline sidecar is not needed to expire a queued prompt."""
    from tests.endpoints.test_agent_control_persistence import _persist_command

    agent, _ = native_session(client, db_session, test_user)
    record = _persist_command(
        db_session,
        test_user,
        agent,
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    response = client.get(
        f"/api/v1/agents/{agent.id}/control/commands/{record.command_id}"
    )
    assert response.status_code == 200
    assert response.json()["delivery_state"] == "expired"
    assert response.json()["terminal"] is True


@pytest.mark.parametrize("reopened", [False, True])
def test_new_command_rejects_a_preexisting_native_identity(
    client: TestClient, db_session: Session, test_user: models.User, reopened: bool
) -> None:
    """Even an erroneous sidecar startup frame cannot reassign old history."""
    from types import SimpleNamespace
    from preloop.api.endpoints import agent_control
    from preloop.schemas.agent_control import AgentControlInboundEnvelope

    agent, existing = native_session(client, db_session, test_user)
    # Naive UTC columns must precede the command even on a non-UTC server.
    before = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)
    existing.created_at = existing.started_at = before
    db_session.commit()
    with patch.object(
        agent_control.agent_control_manager,
        "send_to_agent",
        new_callable=AsyncMock,
        return_value=True,
    ):
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={"message": "Separate example", "start_new_session": True},
        )
    command_id = response.json()["command_id"]
    if reopened:
        existing.created_at = before - timedelta(days=1)
        existing.started_at = datetime.now(UTC).replace(tzinfo=None)
        db_session.commit()
    crud_agent_control_command.mark_delivered(
        db_session,
        account_id=test_user.account_id,
        managed_agent_id=agent.id,
        command_id=command_id,
        delivered_at=datetime.now(UTC),
    )
    context = SimpleNamespace(
        account_id=test_user.account_id,
        managed_agent_id=agent.id,
        managed_agent_session_source_type="claude_code",
        managed_agent_session_source_id=agent.session_source_id,
    )
    inbound = AgentControlInboundEnvelope(
        type="event",
        name="command_session",
        payload={"command_id": command_id, "native_session_id": "example-native"},
    )
    with patch.object(agent_control, "emit_account_event"):
        agent_control._bind_command_session(db_session, context, inbound)
    command = crud_agent_control_command.get_by_command_id(
        db_session, account_id=test_user.account_id, command_id=command_id
    )
    assert command.runtime_session_id is None
    assert command.status == "failed"


@pytest.mark.parametrize("endpoint", ["note", "prompt"])
def test_resume_refuses_unknown_start_directory(
    client: TestClient, db_session: Session, test_user: models.User, endpoint: str
) -> None:
    """A last-seen cwd cannot substitute for the original launch directory."""
    agent, session = native_session(client, db_session, test_user)
    session.start_directory = None
    session.cwd = "/tmp/changed-directory"
    db_session.commit()
    if endpoint == "note":
        response = client.post(
            "/api/v1/operator-notes",
            json={"text": "Continue", "runtime_session_id": str(session.id)},
        )
    else:
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={"message": "Continue", "target_session_id": str(session.id)},
        )
    assert response.status_code == 409, response.text
    assert "original working directory" in response.json()["detail"]["message"]


def test_stale_unknown_session_refuses_a_prompt(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A Talk prompt needs a resumable run, so an unconfirmed one is refused."""
    agent, session = native_session(client, db_session, test_user)
    session.control_owned = None
    session.last_activity_at = datetime.now(UTC) - timedelta(days=1)
    db_session.commit()
    response = client.post(
        f"/api/v1/agents/{agent.id}/control/prompts",
        json={"message": "Continue", "target_session_id": str(session.id)},
    )
    assert response.status_code == 409, response.text
    assert "confirm" in response.json()["detail"]["message"]


def test_stale_unknown_session_queues_a_bounded_note(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A note waits for the run's next hook, and expires if none comes."""
    _agent, session = native_session(client, db_session, test_user)
    session.control_owned = None
    session.last_activity_at = datetime.now(UTC) - timedelta(days=1)
    db_session.commit()
    response = client.post(
        "/api/v1/operator-notes",
        json={"text": "Continue", "runtime_session_id": str(session.id)},
    )
    assert response.status_code == 201, response.text
    note = response.json()
    assert note["state"] == "pending" and note["command_id"] is None
    expires_at = datetime.fromisoformat(note["expires_at"].replace("Z", "+00:00"))
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    assert expires_at <= datetime.now(UTC) + timedelta(hours=24, minutes=1)


def _pending_note(db: Session, user: models.User, agent: Any, session: Any) -> Any:
    note = crud_agent_control_command.create_note(
        db,
        account_id=user.account_id,
        managed_agent_id=agent.id,
        runtime_session_id=session.id,
        note_id=str(uuid4()),
        body="Earlier example",
        envelope={},
        author_display="Jane Doe",
        author_auth_method="session",
        created_by_user_id=user.id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    db.commit()
    return note


def test_failed_prompt_delivery_keeps_pending_notes(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    agent, session = native_session(client, db_session, test_user)
    note = _pending_note(db_session, test_user, agent, session)
    with (
        patch(
            "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
            new_callable=AsyncMock,
            return_value=False,
        ),
        patch(
            "preloop.api.endpoints.agent_control._publish_command",
            new_callable=AsyncMock,
            return_value=None,
        ),
    ):
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={"message": "Resume", "target_session_id": str(session.id)},
        )
    # An offline agent keeps the prompt queued for its reconnect.
    assert response.status_code == 202, response.text
    assert response.json()["delivery"] == "queued"
    db_session.refresh(note)
    assert note.status == "pending"


def test_prompt_note_does_not_need_a_live_binding(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    agent, session = native_session(client, db_session, test_user)
    agent.runtime_session_id = None
    session.turn_state = "working"
    session.control_owned = False
    db_session.commit()
    response = client.post(
        f"/api/v1/agents/{agent.id}/control/prompts",
        json={"message": "Example follow-up", "target_session_id": str(session.id)},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["note_id"] is None
    assert body["delivery"] == "queued"
    assert body["command_envelope"]["runtime_session_id"] == str(session.id)


def test_non_native_terminal_session_is_refused(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    agent, _ = native_session(client, db_session, test_user)
    agent.agent_kind = agent.session_source_type = "hermes"
    db_session.commit()
    result = register_session_start(
        db_session,
        account_id=test_user.account_id,
        principal_type="hermes",
        principal_id=agent.session_source_id,
        principal_name="Example agent",
        external_session_id="example-terminal",
        cwd="/tmp/example",
        control_owned=False,
    )
    session = crud_runtime_session.get_account_session(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=result.runtime_session_id,
    )
    with patch(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        new_callable=AsyncMock,
    ) as send:
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={"message": "Example", "target_session_id": str(session.id)},
        )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "terminal_session"
    send.assert_not_called()


def report_owned(db: Session, agent: models.ManagedAgent, owned: list[str]) -> None:
    """Deliver the ownership presence emitted by native sidecars."""
    context = AgentControlConnectionContext(
        account_id=str(agent.account_id),
        managed_agent_id=str(agent.id),
        runtime_session_id=str(agent.runtime_session_id),
        session_source_type=agent.session_source_type,
        session_source_id=agent.session_source_id,
        managed_agent_session_source_type=agent.session_source_type,
        managed_agent_session_source_id=agent.session_source_id,
        agent_kind=agent.agent_kind,
        connection_id=str(agent.control_connection_id),
    )
    _mark_control_verified_from_capabilities(
        db,
        context,
        AgentControlInboundEnvelope(
            type="presence", name="session_mode", payload={"owned_session_ids": owned}
        ),
    )


def test_old_sidecar_start_directory_is_refused(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A replaced old process must not start in an ignored directory."""
    agent, _ = native_session(client, db_session, test_user)
    enrollment = crud_managed_agent_enrollment.get_latest_for_agent_by_type(
        db_session,
        account_id=str(agent.account_id),
        agent_id=str(agent.id),
        enrollment_type="cli_managed_config",
    ) or crud_managed_agent_enrollment.get_latest_for_agent_by_type(
        db_session,
        account_id=str(agent.account_id),
        agent_id=str(agent.id),
        enrollment_type="runtime_plugin_control",
    )
    enrollment.validation_result = {
        **enrollment.validation_result,
        "talk_capabilities": {},
    }
    agent.control_session_mode = "remote"
    agent.control_reachable_session_ids = ["first", "second", "local-launcher"]
    report_owned(db_session, agent, ["first", "second"])
    db_session.commit()
    with patch(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        new_callable=AsyncMock,
    ) as send:
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={
                "message": "Example task",
                "start_new_session": True,
                "working_directory": "/tmp/example",
            },
        )
    assert response.status_code == 409
    assert "working directories" in response.text
    assert "Restarting will stop 2 owned sessions" in response.text
    assert response.json()["detail"].endswith("Run preloop update.")
    assert "npm " not in response.text
    assert "git clone" not in response.text
    send.assert_not_called()


def test_start_options_exposes_current_sidecar_features(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The phone picker reads capability and directory choices before a send."""
    agent, _ = native_session(client, db_session, test_user)
    response = client.get(f"/api/v1/agents/{agent.id}/control/start-options")
    assert response.status_code == 200, response.text
    options = response.json()
    assert "owned_session_ids" not in options
    assert options["capabilities"]["start_directory"] is True
    assert options["recent_directories"] == ["/tmp/example project"]
    assert options["projects"] == []


def test_prompt_delivery_receipts_update_the_transcript(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Socket acknowledgement does not pretend a queued SDK prompt has run."""
    from preloop.models.crud.talk_delivery import record_prompt_delivery
    from preloop.models.crud import crud_runtime_session_activity

    agent, session = native_session(client, db_session, test_user)
    with patch(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        new_callable=AsyncMock,
        return_value=True,
    ):
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={"message": "Example follow-up", "target_session_id": str(session.id)},
        )
    assert response.status_code == 202
    command_id = response.json()["command_id"]
    for state in ("queued", "sent"):
        record_prompt_delivery(
            db_session,
            account_id=test_user.account_id,
            agent_id=agent.id,
            command_id=command_id,
            state=state,
        )
        db_session.commit()
        status = client.get(f"/api/v1/agents/{agent.id}/control/commands/{command_id}")
        assert status.json()["prompt_delivery"] == state
        activity = crud_runtime_session_activity.command_message(
            db_session, account_id=test_user.account_id, command_id=command_id
        )
        assert activity.metadata_["prompt_delivery"] == state


@pytest.mark.parametrize("shared", [False, True])
def test_one_result_does_not_end_another_queued_prompt(
    client: TestClient, db_session: Session, test_user: models.User, shared: bool
) -> None:
    """Concurrent prompt receipts keep the conversation working until all settle."""
    agent, session = native_session(client, db_session, test_user)
    commands = []
    with patch(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        new_callable=AsyncMock,
        return_value=True,
    ):
        for text in ("Example first prompt", "Example second prompt"):
            response = client.post(
                f"/api/v1/agents/{agent.id}/control/prompts",
                json={"message": text, "target_session_id": str(session.id)},
            )
            assert response.status_code == 202
            command = crud_agent_control_command.get_by_command_id(
                db_session,
                account_id=test_user.account_id,
                command_id=response.json()["command_id"],
            )
            command.status = "acked"
            commands.append(command)
    if shared:
        from preloop.models.crud import crud_account

        owner = crud_account.create(
            db_session, obj_in={"organization_name": "Example owner"}
        )
        for command in commands:
            command.account_id = owner.id
            command.consuming_account_id = test_user.account_id
    session.turn_state = "working"
    db_session.commit()
    for index, command in enumerate(commands):
        crud_agent_control_command.mark_terminal_result(
            db_session,
            account_id=command.account_id,
            managed_agent_id=agent.id,
            command_id=command.command_id,
            result_payload={"status": "completed"},
        )
        crud_runtime_session.record_control_turn(
            db_session,
            account_id=test_user.account_id,
            runtime_session_id=session.id,
            completed=True,
        )
        assert session.turn_state == ("working" if index == 0 else "your_turn")


@pytest.mark.parametrize("targeted", [True, False])
def test_old_sidecar_interrupt_does_not_require_prompt_features(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    targeted: bool,
) -> None:
    """An explicit interrupt keeps working before a prompt-capable update."""
    agent, session = native_session(client, db_session, test_user)
    agent.control_connection_id = uuid4()
    db_session.commit()
    payload: dict[str, Any] = {"message": "Interrupt", "interrupt": True}
    if targeted:
        payload["target_session_id"] = str(session.id)
    with patch(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        new_callable=AsyncMock,
        return_value=True,
    ) as send:
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts", json=payload
        )
    assert response.status_code == 202, response.text
    assert send.call_args.kwargs["envelope"].payload["interrupt"] is True


@pytest.mark.parametrize("legacy", [False, True])
def test_expired_acknowledged_prompt_does_not_keep_session_working(
    client: TestClient, db_session: Session, test_user: models.User, legacy: bool
) -> None:
    """A lost result from an old process cannot block later turn completion."""
    agent, session = native_session(client, db_session, test_user)
    with patch(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        new_callable=AsyncMock,
        return_value=True,
    ):
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={"message": "Example prompt", "target_session_id": str(session.id)},
        )
    command = crud_agent_control_command.get_by_command_id(
        db_session,
        account_id=test_user.account_id,
        command_id=response.json()["command_id"],
    )
    command.status = "acked"
    command.expires_at = None if legacy else datetime.now(UTC) - timedelta(minutes=1)
    command.created_at = datetime.now(UTC) - timedelta(minutes=11)
    session.turn_state = "working"
    db_session.commit()
    crud_runtime_session.record_control_turn(
        db_session,
        account_id=test_user.account_id,
        runtime_session_id=session.id,
        completed=True,
    )
    assert session.turn_state == "your_turn"


def test_legacy_plain_start_uses_sidecar_workspace(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A suggested recent directory is optional for a plain start."""
    agent, _ = native_session(client, db_session, test_user)
    agent.control_connection_id = uuid4()
    db_session.commit()
    with patch(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        new_callable=AsyncMock,
        return_value=True,
    ) as send:
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={"message": "Example task", "start_new_session": True},
        )
    assert response.status_code == 202, response.text
    assert not send.call_args.kwargs["envelope"].payload.get("working_directory")


@pytest.mark.parametrize(
    "owned,state,expected",
    [
        (True, "working", "delivered_now"),
        (True, "your_turn", "resumes_session"),
        (False, "working", "next_step"),
    ],
)
def test_session_delivery_preview(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    owned: bool,
    state: str,
    expected: str,
) -> None:
    """The preview describes the route the prompt endpoint will take."""
    _, session = native_session(client, db_session, test_user)
    session.turn_state, session.control_owned = state, owned
    db_session.commit()
    control = client.get(f"/api/v1/runtime-sessions/{session.id}/control").json()
    assert control["delivery_preview"]["state"] == expected
    assert control["delivery_preview"]["description"]


def test_invalid_start_options_id(client: TestClient) -> None:
    """Malformed ids fail at the path boundary."""
    response = client.get("/api/v1/agents/abc/control/start-options")
    assert response.status_code in (404, 422)


def test_live_legacy_owner_receives_a_prompt(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
) -> None:
    """A sidecar's current ownership report supports sessions predating ownership hooks."""
    agent, session = native_session(client, db_session, test_user)
    agent.control_session_mode = "remote"
    agent.control_reachable_session_ids = ["example-native"]
    report_owned(db_session, agent, ["example-native"])
    session.control_owned = None
    session.start_directory = None
    session.turn_state = "working"
    db_session.commit()
    with patch(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        new_callable=AsyncMock,
        return_value=True,
    ) as send:
        control = client.get(f"/api/v1/runtime-sessions/{session.id}/control").json()
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={"message": "Continue", "target_session_id": str(session.id)},
        )
    assert control["delivery_preview"]["state"] == "delivered_now"
    assert response.status_code == 202, response.text
    assert response.json()["note_id"] is None
    assert (
        send.call_args.kwargs["envelope"].payload["session_source_id"]
        == "example-native"
    )


@pytest.mark.parametrize("has_parent", [True, False])
def test_ended_subagent_cannot_receive_a_prompt(
    client: TestClient, db_session: Session, test_user: models.User, has_parent: bool
) -> None:
    """A completed worker does not become a new command target."""
    agent, parent = native_session(client, db_session, test_user)
    child = crud_runtime_session.upsert_by_source(
        db_session,
        account_id=test_user.account_id,
        session_source_type="claude_code",
        session_source_id=agent.session_source_id + ":example-worker",
        runtime_principal_type="claude_code",
        runtime_principal_id=agent.session_source_id,
        parent_session_id=parent.id if has_parent else None,
        started_at=datetime.now(UTC),
        ended_at=datetime.now(UTC),
    )
    if not has_parent:
        crud_runtime_session.update(
            db_session, db_obj=child, obj_in={"subagent_role": "worker"}, commit=False
        )
    crud_runtime_session.record_start_directory(
        db_session, session=child, cwd="/work/example", control_owned=True
    )
    db_session.commit()
    control = client.get(f"/api/v1/runtime-sessions/{child.id}/control").json()
    assert control["delivery_preview"]["state"] == "unavailable"
    for command in ({"message": "Continue"}, {"message": "Stop", "interrupt": True}):
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={**command, "target_session_id": str(child.id)},
        )
        assert response.status_code == 409, response.text
        assert "parent session" in response.text
        assert not response.json()["detail"].get("resume_command")


def report_daemon(
    db: Session,
    agent: models.ManagedAgent,
    ids: list[str],
    *,
    frame: str = "session_mode",
) -> AgentControlConnectionContext:
    """Announce shared Codex daemon threads on this connection only."""
    context = AgentControlConnectionContext(
        account_id=str(agent.account_id),
        managed_agent_id=str(agent.id),
        runtime_session_id=str(agent.runtime_session_id),
        session_source_type=agent.session_source_type,
        session_source_id=agent.session_source_id,
        managed_agent_session_source_type=agent.session_source_type,
        managed_agent_session_source_id=agent.session_source_id,
        agent_kind=agent.agent_kind,
        connection_id=str(agent.control_connection_id),
    )
    _mark_control_verified_from_capabilities(
        db,
        context,
        AgentControlInboundEnvelope(
            type="status" if frame == "heartbeat" else "presence",
            name=frame,
            payload={"daemon_thread_ids": ids, "owned_session_ids": []},
        ),
    )
    return context


@pytest.mark.parametrize("turn", ["working", "your_turn", "waiting_for_approval"])
@pytest.mark.parametrize("source", ["codex", "custom"])
def test_codex_daemon_thread_is_live_without_becoming_sdk_owned(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    turn: str,
    source: str,
) -> None:
    native = str(uuid4())
    agent, session = native_session(
        client, db_session, test_user, source, external_session_id=native
    )
    agent.agent_kind = "codex"
    session.control_owned = False
    session.turn_state = turn
    agent.control_session_mode = None
    agent.control_reachable_session_ids = [native]
    db_session.commit()
    report_daemon(db_session, agent, [native], frame="capabilities")
    control = client.get(f"/api/v1/runtime-sessions/{session.id}/control").json()
    assert control["mode"] == "command", control
    assert control["delivery_preview"]["state"] == "delivered_now"
    with patch(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        new_callable=AsyncMock,
        return_value=True,
    ) as send:
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={"message": "Continue", "target_session_id": str(session.id)},
        )
    assert response.status_code == 202, response.text
    payload = send.call_args.kwargs["envelope"].payload
    assert (
        payload["session_source_id"]
        == payload["metadata"]["daemon_thread_id"]
        == native
    )
    assert payload["target_session_id"] == str(session.id)
    assert payload["metadata"]["daemon_connection_id"] == str(
        agent.control_connection_id
    )
    assert not payload.get("hold_until_idle")
    db_session.refresh(session)
    assert session.control_owned is False


@pytest.mark.parametrize("source", ["codex", "custom"])
def test_daemon_route_requires_current_explicit_live_reachability(
    client: TestClient, db_session: Session, test_user: models.User, source: str
) -> None:
    native = str(uuid4())
    agent, session = native_session(
        client, db_session, test_user, source, external_session_id=native
    )
    agent.agent_kind = "codex"
    session.control_owned = False
    agent.control_reachable_session_ids = [native]
    db_session.commit()

    def mode() -> str:
        return client.get(f"/api/v1/runtime-sessions/{session.id}/control").json()[
            "mode"
        ]

    assert mode() == "note"
    report_daemon(db_session, agent, [native])
    assert mode() == "command"
    report_daemon(db_session, agent, [], frame="heartbeat")
    assert mode() == "note"
    report_daemon(db_session, agent, [native], frame="heartbeat")
    assert mode() == "command"
    agent.control_reachable_session_ids = []
    db_session.commit()
    assert mode() == "note"
    agent.control_reachable_session_ids = [native]
    agent.control_last_heartbeat_at = datetime.now(UTC) - timedelta(days=1)
    db_session.commit()
    assert mode() == "note"
    agent.control_last_heartbeat_at = datetime.now(UTC)
    agent.control_connection_id = uuid4()
    db_session.commit()
    assert mode() == "note"


def test_daemon_prompt_is_never_replayed_to_a_replacement_plugin(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    from dataclasses import replace
    from preloop.api.endpoints.agent_control import _releasable_commands

    native = str(uuid4())
    agent, session = native_session(
        client, db_session, test_user, "codex", external_session_id=native
    )
    session.control_owned = False
    agent.control_reachable_session_ids = [native]
    db_session.commit()
    context = report_daemon(db_session, agent, [native])
    with (
        patch(
            "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
            new_callable=AsyncMock,
            return_value=False,
        ),
        patch(
            "preloop.api.endpoints.agent_control._publish_command",
            new_callable=AsyncMock,
            return_value=None,
        ),
    ):
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={
                "message": "Continue",
                "target_session_id": str(session.id),
                "metadata": {
                    "daemon_thread_id": "forged",
                    "daemon_connection_id": "forged",
                },
            },
        )
    assert response.status_code == 202, response.text
    command = crud_agent_control_command.get_by_command_id(
        db_session,
        account_id=test_user.account_id,
        command_id=response.json()["command_id"],
    )
    assert command.envelope["payload"]["metadata"]["daemon_thread_id"] == native
    assert _releasable_commands(db_session, context, [command]) == [command]
    assert (
        _releasable_commands(
            db_session, replace(context, connection_id=str(uuid4())), [command]
        )
        == []
    )
    assert command.status == "failed"


def test_daemon_route_does_not_override_local_launcher_or_sdk_ownership(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    native = str(uuid4())
    agent, session = native_session(
        client, db_session, test_user, "codex", external_session_id=native
    )
    session.control_owned = False
    agent.control_reachable_session_ids = [native]
    agent.control_session_mode = "local"
    db_session.commit()
    report_daemon(db_session, agent, [native])
    assert (
        client.get(f"/api/v1/runtime-sessions/{session.id}/control").json()["mode"]
        == "note"
    )
    session.control_owned = True
    agent.control_session_mode = "remote"
    db_session.commit()
    with patch(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        new_callable=AsyncMock,
        return_value=True,
    ) as send:
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={
                "message": "Continue",
                "target_session_id": str(session.id),
                "metadata": {
                    "daemon_thread_id": native,
                    "daemon_connection_id": "fake",
                },
            },
        )
    assert response.status_code == 202, response.text
    metadata = send.call_args.kwargs["envelope"].payload["metadata"]
    assert "daemon_thread_id" not in metadata
    assert "daemon_connection_id" not in metadata


def test_daemon_preserves_explicit_notes_and_keeps_native_ids_private(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    native = str(uuid4())
    agent, session = native_session(
        client, db_session, test_user, "codex", external_session_id=native
    )
    session.control_owned = False
    session.turn_state = "working"
    agent.control_reachable_session_ids = [native]
    db_session.commit()
    report_daemon(db_session, agent, [native])
    options = client.get(f"/api/v1/agents/{agent.id}/control/start-options")
    assert options.status_code == 200
    assert "daemon_thread_ids" not in options.json()
    with patch(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        new_callable=AsyncMock,
        return_value=True,
    ) as send:
        response = client.post(
            "/api/v1/operator-notes",
            json={"text": "Note", "runtime_session_id": str(session.id)},
        )
        assert response.status_code == 201, response.text
        send.assert_not_called()
        assert response.json()["state"] == "pending"
        note_id = response.json()["note_id"]
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={"message": "Continue", "target_session_id": str(session.id)},
        )
        assert response.status_code == 202, response.text
        send.assert_called_once()
    note = crud_agent_control_command.get_by_command_id(
        db_session, account_id=test_user.account_id, command_id=note_id
    )
    assert note.status == "pending"


@pytest.mark.parametrize("source_id", ["other-host:thread", "example-host"])
def test_custom_codex_rejects_unbound_thread(
    client: TestClient, db_session: Session, test_user: models.User, source_id: str
) -> None:
    """A matching principal alone must never turn another thread into a prompt."""
    agent, session = native_session(client, db_session, test_user, "custom")
    agent.agent_kind = "codex"
    session.session_source_id = source_id
    db_session.commit()
    with patch(
        "preloop.api.endpoints.agent_control.agent_control_manager.send_to_agent",
        new_callable=AsyncMock,
    ) as send:
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={"message": "Continue", "target_session_id": str(session.id)},
        )
    assert response.status_code == 409, response.text
    assert (
        response.json()["detail"]
        == "Select a conversation belonging to this Codex profile"
    )
    send.assert_not_awaited()


@pytest.mark.parametrize("endpoint", ["note", "prompt"])
def test_custom_codex_resume_requires_selected_profile(
    client: TestClient, db_session: Session, test_user: models.User, endpoint: str
) -> None:
    from preloop.api.endpoints.agent_sessions import _session_status

    agent, session = native_session(client, db_session, test_user, "custom")
    agent.agent_kind = "codex"
    agent.control_last_heartbeat_at = datetime.now(UTC) - timedelta(days=1)
    session.ended_at = datetime.now(UTC)
    db_session.commit()
    assert _session_status(session, agent) == "idle"
    assert _session_status(session, None) == "ended"
    if endpoint == "note":
        response = client.post(
            "/api/v1/operator-notes",
            json={"text": "Continue", "runtime_session_id": str(session.id)},
        )
    else:
        response = client.post(
            f"/api/v1/agents/{agent.id}/control/prompts",
            json={"message": "Continue", "target_session_id": str(session.id)},
        )
    if endpoint == "prompt":
        # An offline sidecar can pick up a queued prompt on reconnect.
        assert response.status_code == 202, response.text
        assert response.json()["delivery"] == "queued"
        assert (
            response.json()["command_envelope"]["payload"]["session_source_id"]
            == "example-native"
        )
    else:
        assert response.status_code == 409, response.text
        hint = response.json()["detail"]["resume_command"]
        assert hint.endswith("codex resume example-native")
        assert "CODEX_HOME:?" in hint
    agent.agent_kind = "other"
    assert _session_status(session, agent) == "ended"
