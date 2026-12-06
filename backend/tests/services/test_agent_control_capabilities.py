"""Capabilities from plugin reports, offline reasons, and held prompts."""

from datetime import UTC, datetime
from types import SimpleNamespace

from preloop.api.endpoints.account import _managed_agent_control_fields
from preloop.api.endpoints.agent_control import AgentControlConnectionManager
from preloop.services.agent_control_dispatch import (
    HOLD_UNTIL_IDLE_KEY,
    SessionControlMode,
    build_control_capabilities,
    held_prompt_is_releasable,
    offline_reason_code,
    reported_choices,
)

_CONFIGURED = {
    "validation_result": {
        "control_channel_configured": True,
        "control_plugin_verified": True,
        "control_ws_url_ok": True,
        "control_bearer_token_ok": True,
    },
    "managed_config": {},
}


def _summary(kind: str = "codex") -> dict:
    return {
        "agent_kind": kind,
        "session_source_type": kind,
        "lifecycle_state": "active",
        "runtime_session_id": "runtime-example",
    }


def test_reported_ids_are_intersected_with_server_ids() -> None:
    capabilities = build_control_capabilities(
        ["send_text_prompt", "set_model", "attachments_image", "teleport"]
    )
    assert capabilities == [
        "send_text_prompt",
        "queue_prompt",
        "set_model",
        "attachments_image",
    ]


def test_missing_report_falls_back_to_minimal_set() -> None:
    assert build_control_capabilities(None) == [
        "send_text_prompt",
        "target_existing_session",
        "queue_prompt",
    ]


def test_approval_scopes_come_from_the_server_not_the_plugin() -> None:
    capabilities = build_control_capabilities(
        ["send_text_prompt"], approvals_through_preloop=True
    )
    assert "approval_scope_session" in capabilities
    assert "approval_scope_always" in capabilities


def test_excluded_kinds_never_advertise_new_sessions() -> None:
    capabilities = build_control_capabilities(
        ["start_new_session", "send_voice_transcript"],
        excluded=frozenset({"start_new_session", "send_voice_transcript"}),
    )
    assert "start_new_session" not in capabilities
    assert "send_voice_transcript" not in capabilities


def test_reported_choices_normalize_and_dedupe() -> None:
    assert reported_choices(
        None,
        ["fast", {"id": "deep", "label": "Deep"}, {"id": "fast"}, {"label": "x"}],
    ) == [{"id": "fast", "label": "fast"}, {"id": "deep", "label": "Deep"}]


def test_agent_fields_use_presence_report(monkeypatch) -> None:
    monkeypatch.setattr(
        "preloop.api.endpoints.agent_control.agent_control_snapshot",
        lambda _agent_id: {
            "online": True,
            "capability_ids": ["send_text_prompt", "set_model", "set_mode"],
            "models": [{"id": "model-a", "label": "Model A"}],
            "modes": [{"id": "plan", "label": "Plan"}],
            "current_model": "model-a",
            "current_mode": "plan",
        },
    )
    fields = _managed_agent_control_fields(
        {**_summary(), "id": "agent-1", "control_last_heartbeat_at": None},
        _CONFIGURED,
    )
    assert "set_model" in fields["control_capabilities"]
    assert "start_new_session" not in fields["control_capabilities"]
    assert fields["control_models"] == [{"id": "model-a", "label": "Model A"}]
    assert fields["control_modes"] == [{"id": "plan", "label": "Plan"}]
    assert fields["control_current_model"] == "model-a"
    assert fields["control_current_mode"] == "plan"
    assert fields["control_offline_reason"] is None


def test_offline_reason_per_kind() -> None:
    heartbeat = datetime.now(UTC)
    assert offline_reason_code(agent_kind="codex", online=True, configured=True) is None
    assert (
        offline_reason_code(agent_kind="codex", online=False, configured=False)
        == "not_installed"
    )
    assert (
        offline_reason_code(agent_kind="codex", online=False, configured=True)
        == "never_connected"
    )
    assert (
        offline_reason_code(
            agent_kind="opencode",
            online=False,
            configured=True,
            last_heartbeat_at=heartbeat,
        )
        == "sidecar_stopped"
    )
    assert (
        offline_reason_code(
            agent_kind="claude_code",
            online=False,
            configured=True,
            last_heartbeat_at=heartbeat,
        )
        == "sidecar_stopped"
    )
    assert (
        offline_reason_code(
            agent_kind="hermes",
            online=False,
            configured=True,
            last_heartbeat_at=heartbeat,
        )
        == "disconnected"
    )
    assert (
        offline_reason_code(
            agent_kind="codex", online=False, configured=True, active=False
        )
        == "agent_inactive"
    )


def test_offline_agent_fields_say_why() -> None:
    fields = _managed_agent_control_fields(
        {**_summary("opencode"), "control_last_heartbeat_at": datetime.now(UTC)},
        _CONFIGURED,
        ws_connected=False,
    )
    assert fields["control_online"] is False
    assert fields["control_offline_reason"] == "sidecar_stopped"


def test_held_prompt_waits_for_turn_end() -> None:
    held = {"payload": {"text": "next", HOLD_UNTIL_IDLE_KEY: True}}
    working = SimpleNamespace(ended_at=None, turn_state="working")
    idle = SimpleNamespace(ended_at=None, turn_state="your_turn")
    assert held_prompt_is_releasable(held, working) is False
    assert held_prompt_is_releasable(held, idle) is True
    assert held_prompt_is_releasable({"payload": {"text": "x"}}, working) is True


def test_queued_reasons_are_command_mode() -> None:
    for reason in ("turn_in_progress", "sidecar_update_required", "control_offline"):
        decision = SessionControlMode("command", reason, "queued", object())
        assert decision.queued is True
        assert decision.delivery == "turn"
        preview = decision.preview(SimpleNamespace(session_source_type="codex"))
        assert preview.state == "queued"
    assert (
        SessionControlMode("command", "control_offline", "x").hold_until_idle is False
    )
    assert SessionControlMode("command", "turn_in_progress", "x").hold_until_idle


def test_presence_keeps_reported_ids_across_heartbeats() -> None:
    manager = AgentControlConnectionManager()
    manager.record_presence(
        "agent-1",
        {"capabilities": {}, "capability_ids": ["set_model"], "models": ["m"]},
    )
    manager.record_presence("agent-1", {"online": True})
    snapshot = manager._presence["agent-1"]
    assert snapshot["capability_ids"] == ["set_model"]
    assert snapshot["models"] == ["m"]


def test_presence_keeps_reported_current_mode_across_heartbeats() -> None:
    from preloop.api.endpoints.agent_control import AgentControlConnectionManager

    manager = AgentControlConnectionManager()
    manager.record_presence(
        "agent-1",
        {"capability_ids": ["set_mode"], "current_mode": "plan"},
    )
    manager.record_presence("agent-1", {"session_mode": "remote"})
    assert manager._presence["agent-1"]["current_mode"] == "plan"


def test_snapshot_exposes_reported_ids_models_and_modes() -> None:
    from preloop.api.endpoints.agent_control import AgentControlConnectionManager

    manager = AgentControlConnectionManager()
    manager.record_presence(
        "agent-1",
        {
            "capability_ids": ["send_text_prompt", "set_model", "set_mode"],
            "models": [{"id": "model-a", "label": "Model A"}],
            "modes": [{"id": "plan", "label": "Plan"}],
            "current_model": "model-a",
            "current_mode": "plan",
        },
    )
    snapshot = manager.snapshot("agent-1")
    assert snapshot["capability_ids"] == ["send_text_prompt", "set_model", "set_mode"]
    assert snapshot["models"] == [{"id": "model-a", "label": "Model A"}]
    assert snapshot["modes"] == [{"id": "plan", "label": "Plan"}]
    assert snapshot["current_model"] == "model-a"
    assert snapshot["current_mode"] == "plan"


def test_reported_choices_keep_the_current_model_past_the_cap() -> None:
    """A large catalog must not push the active model out of the picker."""
    catalog = [{"id": f"provider/model-{n}"} for n in range(60)]
    catalog.append({"id": "stub/stub-model", "label": "Stub"})
    choices = reported_choices(catalog, current="stub/stub-model")
    assert len(choices) == 50
    assert choices[0] == {"id": "stub/stub-model", "label": "Stub"}
