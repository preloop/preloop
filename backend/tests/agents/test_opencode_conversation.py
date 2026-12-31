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

from preloop.agents import conversation_runtime, opencode
from preloop.agents import opencode_conversation as driver
from preloop.agents.images import (
    OPENCODE_CONVERSATION_IMAGE,
    OPENCODE_CONVERSATION_VERSIONS,
)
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
    (config / "opencode" / "plugin").mkdir(parents=True)
    driver.prepare_plugin_install()
    npmrc = config / "opencode" / ".npmrc"
    assert npmrc.read_text() == "audit=false\n"
    assert not (workspace / ".npmrc").exists()
    assert not (tmp_path / ".npmrc").exists()
    assert "npm_config_audit" not in child_environment()
    npmrc.write_text("audit=true\n")
    driver.prepare_plugin_install()
    assert npmrc.read_text() == "audit=true\n"


def test_a_fresh_container_downloads_no_plugin_package(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The package reads as present, and a second start changes nothing."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    driver.prepare_plugin_install()
    config = tmp_path / "opencode"
    assert (config / "node_modules").is_dir()
    for name in ("package.json", "package-lock.json"):
        assert "@opencode-ai/plugin" in (config / name).read_text()
    assert not (config / ".npmrc").exists()
    before = (config / "package.json").read_text()
    driver.prepare_plugin_install()
    assert (config / "package.json").read_text() == before


@pytest.mark.parametrize("turn", ["0", "1"])
def test_start_retries_a_lost_health_request_quickly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, turn: str
) -> None:
    """A request the booting server swallows costs half a second, not thirty.

    A workspace that waits for its first message also leaves the tools alone:
    they are granted only while a turn is open.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("PRELOOP_CONVERSATION_TURN", turn)
    monkeypatch.setattr(driver, "SESSION_ID_FILE", tmp_path / "session")
    prompt = tmp_path / "prompt"
    prompt.write_text("Hello")
    monkeypatch.setattr(driver.sys, "argv", ["driver", "model", str(prompt), ""])
    waits: list[float] = []
    posted: list[dict[str, Any]] = []

    def request(url: str, body: Any = None, timeout: float = 30) -> Any:
        """Never answer the first two health requests, as a booting server."""
        if url.endswith("/global/health"):
            waits.append(timeout)
            if len(waits) < 3:
                raise TimeoutError
        return {"id": "ses_example"}

    def control(body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Record posts and stop before any turn is submitted."""
        if body:
            posted.append(body)
        return {"stop": True, "turn": 0, "message": None}

    monkeypatch.setattr(driver, "request", request)
    monkeypatch.setattr(driver, "control", control)
    monkeypatch.setattr(driver.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        driver.urllib.request, "urlopen", lambda *args, **kwargs: BytesIO(b"")
    )
    tools = MagicMock()
    monkeypatch.setattr(driver, "connect_tools", tools)
    with patch.object(driver.subprocess, "Popen") as launch:
        launch.return_value.poll.return_value = None
        assert driver.main() == 0
    assert waits == [driver.HEALTH_TIMEOUT_SECONDS] * 3
    assert driver.HEALTH_TIMEOUT_SECONDS <= 1
    environment = launch.call_args.kwargs["env"]
    assert environment["OPENCODE_DISABLE_AUTOUPDATE"] == "1"
    assert environment["OPENCODE_DISABLE_MODELS_FETCH"] == "1"
    assert posted == ([{"turn": 1, "activity": "connecting"}] if turn == "1" else [])
    assert tools.called is (turn == "1")
    # Nothing was said, so no session is left to save.
    assert not (tmp_path / "session").exists()


def test_a_lost_poll_does_not_hold_the_persons_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first attempt gives up in seconds; later ones allow for a slow server."""
    waits: list[float] = []

    def request(*args: Any, timeout: float) -> dict[str, Any]:
        waits.append(timeout)
        if len(waits) == 1:
            raise TimeoutError
        return {"stop": False, "turn": 1, "message": "Hello"}

    monkeypatch.setenv("PRELOOP_CONVERSATION_URL", "http://example.com/runtime")
    monkeypatch.setenv("PRELOOP_CONVERSATION_TOKEN", "synthetic")
    monkeypatch.setattr(conversation_runtime, "request", request)
    monkeypatch.setattr(conversation_runtime.time, "sleep", lambda _: None)

    assert conversation_runtime.control()["message"] == "Hello"
    assert waits[0] <= 5
    assert waits[1] >= 30


def test_a_waiting_workspace_takes_its_first_message_into_the_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Later messages are sent as they are, also with the slot's own text."""
    monkeypatch.setenv("PRELOOP_CONVERSATION_TURN", "0")
    slot = conversation_runtime.MESSAGE_SLOT
    states = iter(
        [
            {"stop": False, "turn": 0, "message": None},
            {"stop": False, "turn": 0, "message": None},
            {"stop": False, "turn": 1, "message": "Which agents?"},
            {"stop": False, "turn": 2, "message": slot},
            {"stop": True, "turn": 2, "message": None},
        ]
    )
    monkeypatch.setattr(conversation_runtime.time, "sleep", lambda seconds: None)
    said: list[tuple[str, int]] = []
    conversation_runtime.ConversationRuntime(lambda: next(states)).run(
        f"Be brief.\n{slot}", lambda prompt, turn: said.append((prompt, turn))
    )
    assert said == [("Be brief.\nWhich agents?", 1), (slot, 2)]


@pytest.mark.parametrize("stored", [True, False])
def test_a_stopped_turn_keeps_the_runtime_and_the_instructions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stored: bool
) -> None:
    """Words the server never stored travel with the next message, once."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("PRELOOP_CONVERSATION_TURN", "1")
    monkeypatch.setattr(driver, "SESSION_ID_FILE", tmp_path / "session")
    prompt = tmp_path / "prompt"
    prompt.write_text("Instructions. First question")
    monkeypatch.setattr(driver.sys, "argv", ["driver", "model", str(prompt), ""])
    states = iter(
        [
            {"stop": False, "turn": 1, "message": "First question"},
            {"stop": False, "turn": 2, "message": "Second"},
            {"stop": False, "turn": 3, "message": "Third"},
            {"stop": True, "turn": 3, "message": None},
        ]
    )
    monkeypatch.setattr(
        driver, "control", lambda body=None: {} if body else next(states)
    )
    said: list[str] = []
    log: list[str] = []

    def run_turn(
        url: str, model: str, text: str, turn: int, session: str, events: Any
    ) -> tuple[str, bool]:
        """Store every turn but, in one case, the stopped first one."""
        said.append(text)
        if stored or turn > 1:
            log.append(f"msg_{turn}")
        return session, turn > 1

    monkeypatch.setattr(driver, "run_turn", run_turn)
    monkeypatch.setattr(driver, "last_message_id", lambda *args: log[-1] if log else "")
    monkeypatch.setattr(driver, "request", lambda *a, **k: {"id": "ses_example"})
    monkeypatch.setattr(driver, "connect_tools", MagicMock())
    monkeypatch.setattr(
        driver.urllib.request, "urlopen", lambda *args, **kwargs: BytesIO(b"")
    )
    with patch.object(driver.subprocess, "Popen") as launch:
        launch.return_value.poll.return_value = None
        assert driver.main() == 0
    first = "Instructions. First question"
    second = "Second" if stored else f"{first}\n\nSecond"
    assert said == [first, second, "Third"]


@pytest.mark.parametrize(
    ("replies", "connected"),
    [
        ([{}, {}, {"preloop": {"status": "connected"}}], True),
        ([{}, {}, {"preloop": {"status": "failed"}}], False),
        ([{}, {}, None], False),
        ([OSError()], False),
    ],
)
def test_reconnecting_reads_the_tools_again(
    monkeypatch: pytest.MonkeyPatch, replies: list[Any], connected: bool
) -> None:
    """Only a server that says it is connected has read a new list."""
    asked: list[str] = []
    left = iter(replies)

    def request(url: str, *args: Any, **kwargs: Any) -> Any:
        asked.append(url)
        reply = next(left)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(driver, "request", request)
    assert driver.reconnect_tools("http://example.com") is connected
    paths = ["/mcp/preloop/disconnect", "/mcp/preloop/connect", "/mcp"]
    assert asked == ["http://example.com" + path for path in paths[: len(replies)]]


@pytest.mark.parametrize("bounded", [True, False])
def test_only_a_bounded_session_is_named_by_the_driver(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bounded: bool
) -> None:
    """The client pays for a name with one model request of the turn."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("PRELOOP_CONVERSATION_BOUNDED", "1" if bounded else "0")
    monkeypatch.setenv("PRELOOP_CONVERSATION_TURN", "1")
    monkeypatch.setattr(driver, "SESSION_ID_FILE", tmp_path / "session")
    prompt = tmp_path / "prompt"
    prompt.write_text("First question")
    monkeypatch.setattr(driver.sys, "argv", ["driver", "model", str(prompt), ""])
    monkeypatch.setattr(driver, "control", lambda body=None: {"stop": True, "turn": 1})
    created: list[Any] = []

    def request(url: str, body: Any = None, **_: Any) -> dict[str, Any]:
        """Keep what the session is created with."""
        if url.endswith("/session"):
            created.append(body)
        return {"id": "ses_example"}

    monkeypatch.setattr(driver, "request", request)
    monkeypatch.setattr(driver, "run_turn", lambda *args: ("ses_example", True))
    monkeypatch.setattr(driver, "last_message_id", lambda *args: "")
    monkeypatch.setattr(driver, "connect_tools", MagicMock())
    monkeypatch.setattr(
        driver.urllib.request, "urlopen", lambda *args, **kwargs: BytesIO(b"")
    )
    with patch.object(driver.subprocess, "Popen") as launch:
        launch.return_value.poll.return_value = None
        assert driver.main() == 0
    assert created == [{"title": driver.SESSION_TITLE} if bounded else {}]


def test_stop_aborts_the_request_and_reports_an_interrupted_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The turn ends without an error, so the container takes the next one."""
    process = MagicMock()
    process.__enter__.return_value = process
    process.stdin, process.stdout = StringIO(), StringIO("")
    calls: list[str] = []

    def request(url: str, body: Any = None, timeout: float = 30) -> Any:
        """Record what the driver asks of the server."""
        calls.append(url.rsplit("/", 1)[-1])
        return []

    monkeypatch.setattr(driver, "request", request)
    posted: list[dict[str, Any]] = []

    def control(body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Answer the first poll with the person's Stop."""
        if body:
            posted.append(body)
        return {"stop": False, "interrupt": True}

    monkeypatch.setattr(driver, "control", control)
    with patch.object(driver.subprocess, "Popen", return_value=process):
        events: queue.Queue[dict[str, Any] | None] = queue.Queue()
        ended = driver.run_turn("http://x", "m", "Hi", 2, "ses_a", events)
    assert ended == ("ses_a", False)
    assert "abort" in calls and process.terminate.called
    assert posted[-1]["interrupted"] is True
    assert (posted[-1]["finished"], posted[-1]["error"]) == (True, False)


def test_the_step_follows_the_reply() -> None:
    """Thinking, a tool, thinking again and then the words."""
    text = TurnText("ses_a")
    assert text.activity == "connecting"
    info = {"id": "u", "role": "user", "sessionID": "ses_a"}
    text.accept(event("message.updated", sessionID="ses_a", info=info))
    reply = {"id": "a", "role": "assistant", "parentID": "u"}
    text.accept(event("message.updated", sessionID="ses_a", info=reply))
    assert text.activity == "thinking"
    steps = [
        ({"type": "tool", "tool": "read", "state": {"status": "running"}}, "tool"),
        (
            {"type": "tool", "tool": "read", "state": {"status": "completed"}},
            "thinking",
        ),
        ({"type": "text", "text": "Hi"}, "writing"),
    ]
    for number, (part, expected) in enumerate(steps):
        body = {"id": f"p{number}", "messageID": "a", **part}
        text.accept(event("message.part.updated", sessionID="ses_a", part=body))
        assert text.activity == expected
        assert text.tool == ("read" if expected == "tool" else None)
    other = {"id": "x", "messageID": "a", "type": "reasoning"}
    text.accept(event("message.part.updated", sessionID="ses_child", part=other))
    assert text.activity == "writing"


@pytest.mark.parametrize(
    ("config", "resume", "expected"),
    [
        ({"management_only": True, "opencode_cli_version": "1.18.29"}, None, None),
        ({}, None, None),
        ({"opencode_cli_version": "1.18.29"}, None, ["1.18.29"]),
        ({"management_only": True}, "1.18.29", ["1.18.29"]),
    ],
)
def test_accepted_releases(
    config: dict[str, Any], resume: str | None, expected: list[str] | None
) -> None:
    """A saved session and a flow's own pin keep their release."""
    details: dict[str, Any] = {"_conversation_id": "example"}
    if resume:
        details["_resume"] = {"cli_session": {"harness_version": resume}}
    context = {"trigger_event_data": details, "agent_config": config}
    assert opencode._accepted_versions(context, "1.18.29") == (
        expected or list(OPENCODE_CONVERSATION_VERSIONS)
    )
    assert opencode._accepted_versions({"agent_config": config}, "1.2.6") == ["1.2.6"]


@pytest.mark.parametrize(
    ("image", "chat", "swapped"),
    [(None, True, True), (None, False, False), ("example.com/own:1", True, False)],
)
@pytest.mark.asyncio
async def test_only_default_conversations_use_the_prepared_image(
    monkeypatch: pytest.MonkeyPatch, image: str | None, chat: bool, swapped: bool
) -> None:
    """An operator's image and every other flow stay as they are."""
    if image:
        monkeypatch.setenv("OPENCODE_IMAGE", image)
    else:
        monkeypatch.delenv("OPENCODE_IMAGE", raising=False)
    runner = OpenCodeAgent({})
    before = runner.image

    async def started(self: Any, context: dict[str, Any]) -> str:
        """Stand in for the container start."""
        return "example"

    monkeypatch.setattr(opencode.ContainerAgentExecutor, "start", started)
    await runner.start(
        {
            "model_identifier": "example",
            "model_provider": "openai",
            "trigger_event_data": {"_conversation_id": "example"} if chat else {},
        }
    )
    assert (runner.image == OPENCODE_CONVERSATION_IMAGE) is swapped
    assert swapped or runner.image == before


def test_startup_error_exposes_only_driver_diagnostics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Report a known startup failure but never arbitrary transport details."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("PRELOOP_CONVERSATION_TURN", "0")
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
    # The conversation image holds the first release, so nothing is installed.
    assert (
        "in 1.18.32|1.18.29) ;; *) preloop_retry_npm npm install -g opencode-ai@1.18.32"
    ) in script
    assert script.index("export OPENCODE_CONFIG") < script.index(
        "python3 /tmp/preloop-opencode-conversation.py"
    )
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
    raises: list[Exception] | None = None,
) -> tuple[dict[str, Any], int]:
    """Run one turn whose client prints ``events`` and then exits.

    ``stored`` is what each read of the session messages returns. The last
    entry repeats. ``feed`` is what the server's event stream says during the
    turn, and ``late`` what it says as the client exits. ``raises`` collects an
    error that ends the runtime. Returns the published result and the number of
    reads.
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
        except driver.OpenCodeRuntimeError as exc:
            assert control.call_args.args[0]["error"] is True
            if raises is not None:
                raises.append(exc)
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


def test_a_failed_turn_ends_only_an_unattended_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A person who waits goes on in the same workspace."""
    broken = [*OLD, ASK, message(4, error={"name": "APIError"})]
    ended: list[Exception] = []
    submit(monkeypatch, [broken], raises=ended)
    assert len(ended) == 1
    monkeypatch.setenv("PRELOOP_CONVERSATION_BOUNDED", "1")
    result, _ = submit(monkeypatch, [broken], raises=ended)
    assert len(ended) == 1 and result["error"] is True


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
            "request_limit",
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
    # The turn is over and reported. The runtime stays for the next message.
    assert result["error"] is True and result["finished"] is True
    assert (result["reason"], reads) == ("daily_cap", 0)


def part_event(kind: str) -> dict[str, Any]:
    """The event of one part of the turn's session."""
    part = {"id": "prt_example", "type": kind, "messageID": "msg_4"}
    properties = {"sessionID": "ses_example", "part": part}
    return {"type": "message.part.updated", "properties": properties}


@pytest.mark.parametrize("kind", ["text", "reasoning", "tool", "step-finish"])
def test_long_turn_that_made_progress_keeps_its_retries(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The limit is on waiting for the model, not on working for a long time."""
    stored = [*OLD, ASK, message(4, text="Amber", finish="stop")]
    monkeypatch.setenv("PRELOOP_CONVERSATION_BOUNDED", "1")
    # Every event takes a second on this clock.
    monkeypatch.setattr(driver, "MODEL_RETRY_SECONDS", 5)
    silent = [part_event("step-start")] * 10
    once = retrying("Upstream unavailable")
    result, _ = submit(monkeypatch, [stored], feed=[*silent, once])
    assert result["reason"] == "model_unavailable"
    result, _ = submit(monkeypatch, [stored], feed=[*silent, part_event(kind), once])
    assert result["error"] is False and "reason" not in result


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
    # The server alone decides that an answer was none.
    assert accepted == set(flow_conversation.TURN_FAILURES) - {"no_answer"}
    assert {code for _, code in driver.REFUSALS} <= accepted
    ledger = "".join(getsource(agent_reservation).replace('"', "").split())
    for text in (FULL, HELD):
        assert "".join(text.split()) in ledger
