"""Pinned OpenCode event semantics and hosted launcher integration."""

import json
import queue
import subprocess
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from preloop.agents import opencode_conversation as driver
from preloop.agents.opencode import OpenCodeAgent
from preloop.agents.opencode_conversation import (
    TurnText,
    child_environment,
    read_events,
)


def event(kind: str, **properties: Any) -> dict[str, Any]:
    """Build a synthetic event in the pinned 1.18.29 SSE envelope."""
    return {"type": kind, "properties": {"sessionID": "ses_example", **properties}}


def test_streams_only_current_assistant_text_and_deduplicates_snapshot() -> None:
    """User text, reasoning and child session output must never become the reply."""
    text = TurnText("ses_example")
    text.accept(event("message.updated", info={"id": "msg_user", "role": "user"}))
    text.accept(
        event(
            "message.part.updated",
            part={
                "id": "prt_user",
                "messageID": "msg_user",
                "type": "text",
                "text": "User input",
            },
        )
    )
    text.accept(
        event(
            "message.updated",
            info={"id": "msg_assistant", "role": "assistant", "parentID": "msg_user"},
        )
    )
    text.accept(
        event(
            "message.part.updated",
            part={
                "id": "prt_answer",
                "messageID": "msg_assistant",
                "type": "text",
                "text": "",
            },
        )
    )
    text.accept(
        event(
            "message.part.delta",
            messageID="msg_assistant",
            partID="prt_answer",
            field="text",
            delta="Amber",
        )
    )
    assert text.text == "Amber"
    text.accept(
        event(
            "message.part.updated",
            part={
                "id": "prt_answer",
                "messageID": "msg_assistant",
                "type": "text",
                "text": "Amber",
            },
        )
    )
    text.accept(
        event(
            "message.part.delta",
            sessionID="ses_child",
            messageID="msg_assistant",
            partID="prt_answer",
            field="text",
            delta="wrong",
        )
    )
    text.accept(
        event(
            "message.part.updated",
            part={
                "id": "prt_reasoning",
                "messageID": "msg_assistant",
                "type": "reasoning",
                "text": "private reasoning",
            },
        )
    )
    assert text.text == "Amber"


@pytest.mark.parametrize("xdg", [True, False])
def test_plugin_install_is_scoped_to_opencode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, xdg: bool
) -> None:
    """Use only the cold plugin directory, never the checkout or npm environment."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("npm_config_audit", raising=False)
    config = tmp_path / ".config"
    if xdg:
        config = tmp_path / "settings"
        monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    workspace = tmp_path / "repo"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    driver.prepare_plugin_install()
    npmrc = config / "opencode" / ".npmrc"
    assert npmrc.read_text() == "audit=false\n"
    assert not (workspace / ".npmrc").exists()
    assert not (tmp_path / ".npmrc").exists()
    assert "npm_config_audit" not in child_environment()
    npmrc.write_text("audit=true\n")
    driver.prepare_plugin_install()
    assert npmrc.read_text() == "audit=true\n"


def test_startup_error_exposes_only_driver_diagnostics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Report a known startup failure but never arbitrary transport details."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(driver.sys, "argv", ["driver", "fixture", "prompt", ""])
    with patch.object(driver.subprocess, "Popen") as launch:
        launch.return_value.poll.return_value = 1
        assert driver.main() == 1
        assert capsys.readouterr().out == (
            "PRELOOP_CONVERSATION_FAILED RuntimeError: "
            "OpenCode server exited during startup\n"
        )
        launch.side_effect = RuntimeError("private transport detail")
        assert driver.main() == 1
        assert capsys.readouterr().out == "PRELOOP_CONVERSATION_FAILED RuntimeError\n"


def test_sse_disconnect_is_visible() -> None:
    """A disconnected stream signals failure rather than claiming a live phase."""
    events: queue.Queue[dict[str, Any] | None] = queue.Queue()
    read_events(BytesIO(b'data: {"type":"server.connected"}\n\n'), events)
    assert events.get_nowait() == {"type": "server.connected"}
    assert events.get_nowait() is None


def test_agent_cannot_inherit_runtime_write_capability(monkeypatch: Any) -> None:
    """Child environments omit the capability; same-UID /proc access is separate."""
    monkeypatch.setenv("PRELOOP_CONVERSATION_TOKEN", "synthetic-capability")
    monkeypatch.setenv("PRELOOP_DISABLE_TELEMETRY", "true")
    assert "PRELOOP_CONVERSATION_TOKEN" not in child_environment()
    assert child_environment()["PRELOOP_DISABLE_TELEMETRY"] == "true"


def test_interactive_launcher_uses_live_driver_and_native_checkpoint() -> None:
    """The hosted shell invokes the persistent server driver before checkpointing."""
    script = OpenCodeAgent({})._build_opencode_script(
        {
            "prompt": "Ask about a repository",
            "opencode_model": "flash",
            "execution_id": "example",
            "flow_name": "Questions",
            "trigger_event_data": {
                "_conversation_id": "example-conversation",
                "_session_thread_id": "example-conversation",
            },
        }
    )
    assert "opencode-ai@1.18.29" in script
    assert "python3 /tmp/preloop-opencode-conversation.py" in script
    assert "python3 /tmp/preloop-native-session.py pack" in script
    assert "opencode run $OPENCODE_RESUME_ARGS" not in script
    result = subprocess.run(
        ["bash", "-n"], input=script, text=True, capture_output=True, check=False
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("reason", ["stop", "end_turn"])
@pytest.mark.parametrize(
    "tail", [[], [{"type": "step_finish", "part": {"reason": "tool-calls"}}]]
)
def test_recovered_error_publishes_completed_answer(
    reason: str, tail: list[dict[str, Any]]
) -> None:
    """The last successful terminal step supersedes a recovered error."""
    events = [
        {"type": "error"},
        {"type": "text", "part": {"id": "part-example", "text": "Recovered answer."}},
        {"type": "step_finish", "part": {"reason": reason}},
        *tail,
    ]
    process = MagicMock()
    process.__enter__.return_value = process
    process.stdin = StringIO()
    process.stdout = StringIO("".join(json.dumps(item) + "\n" for item in events))
    process.wait.return_value = 0
    with (
        patch.object(driver.subprocess, "Popen", return_value=process),
        patch.object(driver, "control", return_value={"stop": False}) as control,
    ):
        result = driver.run_turn(
            "http://localhost:4096",
            "synthetic",
            "Continue",
            2,
            "ses_example",
            queue.Queue(),
        )
    assert result == "ses_example"
    assert control.call_args.args[0] == {
        "turn": 2,
        "answer": "Recovered answer.",
        "finished": True,
        "error": False,
        "interrupted": False,
    }
