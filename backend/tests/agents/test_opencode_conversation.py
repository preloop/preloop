"""Pinned OpenCode event semantics and hosted launcher integration."""

import json
import queue
import time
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


def message(
    number: int, role: str = "assistant", text: str = "", **info: Any
) -> dict[str, Any]:
    """Build one stored message as the pinned server returns it."""
    parts = [{"id": f"prt_{number}", "type": "text", "text": text}] if text else []
    return {"info": {"id": f"msg_{number}", "role": role, **info}, "parts": parts}


OLD = [
    message(1, "user", "Hello"),
    message(2, text="Earlier answer.", finish="stop"),
]
ASK = message(3, "user", "Continue")


def submit(
    monkeypatch: pytest.MonkeyPatch,
    stored: list[list[dict[str, Any]]],
    *,
    events: list[dict[str, Any]] | None = None,
    code: int = 0,
    before: list[dict[str, Any]] | None = None,
    feed: list[dict[str, Any]] | None = None,
    late: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], int]:
    """Run one turn whose client prints ``events`` and then exits.

    ``stored`` is what each read of the session messages returns. The last
    entry repeats. ``feed`` is what the server's event stream says during the
    turn, and ``late`` what it says as the client exits. Returns the published result and the number of reads.
    """
    process = MagicMock()
    process.__enter__.return_value = process
    process.stdin = StringIO()
    printed = [{"type": "step_start", "part": {}}] if events is None else events
    process.stdout = StringIO("".join(json.dumps(item) + "\n" for item in printed))
    clock = iter(range(1000))
    reads = 0

    def request(url: str, body: Any = None) -> list[dict[str, Any]]:
        """Serve the session's messages."""
        nonlocal reads
        if url.endswith("/session/ses_example/abort"):
            return []
        if url.endswith("/session/ses_example/message?limit=1"):
            return (OLD if before is None else before)[-1:]
        assert url.endswith("/session/ses_example/message")
        reads += 1
        return stored[min(reads, len(stored)) - 1]

    monkeypatch.setattr(driver, "request", request)
    monkeypatch.setattr(driver.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(driver.time, "monotonic", lambda: float(next(clock)))
    stream: queue.Queue[dict[str, Any] | None] = queue.Queue()

    def start(*args: Any, **kwargs: Any) -> MagicMock:
        """Open the feed with the turn: older events are discarded."""
        for item in feed or []:
            stream.put(item)
        return process

    def leave(**kwargs: Any) -> int:
        """Exit, with events the loop above did not see."""
        for item in late or []:
            stream.put(item)
        return code

    process.wait.side_effect = leave
    with (
        patch.object(driver.subprocess, "Popen", side_effect=start),
        patch.object(driver, "control", return_value={"stop": False}) as control,
    ):
        try:
            driver.run_turn(
                "http://localhost:4096",
                "synthetic",
                "Continue",
                2,
                "ses_example",
                stream,
            )
        except driver.OpenCodeRuntimeError:
            assert control.call_args.args[0]["error"] is True
    return control.call_args.args[0], reads


@pytest.mark.parametrize("reason", ["stop", "end_turn"])
@pytest.mark.parametrize("first_turn", [True, False])
def test_reply_is_read_from_the_server_when_the_client_exits_early(
    monkeypatch: pytest.MonkeyPatch, reason: str, first_turn: bool
) -> None:
    """The attached client drops its last events, but the turn did finish."""
    before = [] if first_turn else OLD
    stored = [
        *before,
        ASK,
        message(4, finish="tool-calls"),
        message(5, text="Amber", finish=reason),
    ]
    result, _ = submit(monkeypatch, [stored], before=before)
    assert result == {
        "turn": 2,
        "answer": "Amber",
        "finished": True,
        "error": False,
        "interrupted": False,
    }


def test_recovered_error_publishes_completed_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stored finish supersedes an error the client printed on the way."""
    events: list[dict[str, Any]] = [
        {"type": "error"},
        {"type": "text", "part": {"id": "prt_4", "text": "Recovered answer."}},
    ]
    stored = [*OLD, ASK, message(4, text="Recovered answer.", finish="stop")]
    result, _ = submit(monkeypatch, [stored], events=events)
    assert result["answer"] == "Recovered answer." and result["error"] is False


def test_a_reply_that_is_stored_late_is_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A short delay on the server does not fail the turn."""
    late = [*OLD, ASK, message(4, text="Am")]
    done = [*OLD, ASK, message(4, text="Amber", finish="stop")]
    result, reads = submit(monkeypatch, [[], late, done])
    assert (result["answer"], result["error"], reads) == ("Amber", False, 3)


@pytest.mark.parametrize(
    "reply",
    [
        [],
        [message(4, text="Partial")],
        [message(4, finish="tool-calls")],
        [message(4, text="Partial", finish="length")],
        [message(4, text="Summary", finish="stop", summary=True)],
    ],
)
def test_an_unfinished_turn_fails_after_a_bounded_wait(
    monkeypatch: pytest.MonkeyPatch, reply: list[dict[str, Any]]
) -> None:
    """An earlier finished answer never stands in for the current turn."""
    result, reads = submit(monkeypatch, [[*OLD, ASK, *reply]])
    assert result["error"] is True and result["finished"] is True
    assert result["answer"] in {"", "Partial"}
    assert 1 < reads <= driver.RESULT_WAIT_SECONDS + 1


def test_a_stored_error_fails_the_turn_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A provider error is reported even if the client printed nothing."""
    failed = message(4, text="Partial", finish="stop", error={"name": "APIError"})
    result, reads = submit(monkeypatch, [[*OLD, ASK, failed]])
    assert (result["error"], reads) == (True, 1)


def test_a_failed_client_fails_the_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-zero exit is a failure whatever the server stored."""
    stored = [*OLD, ASK, message(4, text="Amber", finish="stop")]
    result, _ = submit(monkeypatch, [stored], code=1)
    assert result["error"] is True


def retrying(message: str, *, attempt: int = 1, wait: float = 2) -> dict[str, Any]:
    """The event of a model request the client will repeat."""
    status = {
        "type": "retry",
        "attempt": attempt,
        "message": message,
        "next": (time.time() + wait) * 1000,
    }
    properties = {"sessionID": "ses_example", "status": status}
    return {"type": "session.status", "properties": properties}


def failed(code: int, message: str = "Synthetic") -> dict[str, Any]:
    """The event of a model request the client gave up."""
    error = {"name": "APIError", "data": {"message": message, "statusCode": code}}
    properties = {"sessionID": "ses_example", "error": error}
    return {"type": "session.error", "properties": properties}


FULL = "This request would exceed your daily Preloop agent limit."
HELD = (
    "Requests still in progress are holding the rest of your daily Preloop "
    "agent limit. Nothing more was spent. Try again when they finish."
)


@pytest.mark.parametrize(
    ("event", "waited", "reason"),
    [
        (retrying(FULL, wait=3600), 0, "daily_cap"),
        (retrying(HELD, wait=5), 0, None),
        (
            retrying("This turn reached its limit of model requests.", attempt=3),
            10,
            "turn_limit",
        ),
        (retrying(HELD, attempt=3, wait=5), 10, "daily_held"),
        (retrying("Budget limit reached", wait=3600), 0, "budget"),
        (retrying("Upstream unavailable"), 0, None),
        (retrying("Upstream unavailable", attempt=3), 6, "model_unavailable"),
        (retrying("Upstream timed out"), 90, "model_unavailable"),
        (failed(402), 0, "allowance"),
        (failed(503), 0, "model_unavailable"),
        (failed(400), 0, None),
        ({"type": "session.idle", "properties": {"sessionID": "ses_example"}}, 0, None),
    ],
)
def test_refusal_names_why_the_model_cannot_answer(
    event: dict[str, Any], waited: float, reason: str | None
) -> None:
    """Only a wait nobody should sit through ends the turn."""
    assert driver.refusal(event, "ses_example", waited) == reason
    assert driver.refusal(event, "ses_child", waited) is None


def test_refused_turn_ends_without_waiting_for_the_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The person hears the reason. Other conversations keep their retries."""
    stored = [*OLD, ASK, message(4, text="Amber", finish="stop")]
    feed = [retrying(FULL, wait=3600)]
    result, _ = submit(monkeypatch, [stored], feed=feed)
    assert result["error"] is False and "reason" not in result
    monkeypatch.setenv("PRELOOP_CONVERSATION_BOUNDED", "1")
    result, reads = submit(monkeypatch, [stored], feed=feed)
    assert result["error"] is True and result["finished"] is True
    assert (result["reason"], reads) == ("daily_cap", 0)


def test_last_event_of_a_failed_client_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The client can exit before its error reaches the loop."""
    monkeypatch.setenv("PRELOOP_CONVERSATION_BOUNDED", "1")
    broken = message(4, error={"name": "APIError"})
    result, _ = submit(monkeypatch, [[*OLD, ASK, broken]], late=[failed(402)])
    assert result["reason"] == "allowance"


def test_reasons_match_the_server() -> None:
    """The driver is a standalone file, so nothing else ties the two together."""
    from inspect import getsource
    from typing import get_args

    from preloop.models.crud import agent_reservation, flow_conversation
    from preloop.schemas.flow_conversation import RuntimeTurnUpdate

    annotation = RuntimeTurnUpdate.model_fields["reason"].annotation
    accepted = {code for part in get_args(annotation) for code in get_args(part)}
    assert accepted == set(flow_conversation.TURN_FAILURES)
    assert {code for _, code in driver.REFUSALS} <= accepted
    ledger = "".join(getsource(agent_reservation).replace('"', "").split())
    for text in (FULL, HELD):
        assert "".join(text.split()) in ledger
