"""Stdlib driver embedded in the hosted container, using OpenCode's live server.

The server owns the native session for its entire lifetime. Short-lived `run
--attach` clients submit turns and format events; they do not restart the agent
server. Control-plane messages and answers use an execution-scoped capability.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING or __package__:
    from .conversation_runtime import (
        ConversationRuntime,
        child_environment,
        control,
        drain,
        request,
    )
else:  # Standalone copy inside the hosted container.
    from conversation_runtime import (
        ConversationRuntime,
        child_environment,
        control,
        drain,
        request,
    )


FINISHED = {"stop", "end_turn"}
RESULT_WAIT_SECONDS = 10.0
SESSION_ID_FILE = Path("/tmp/preloop-cli-session-id")
PLUGIN_PACKAGE = "@opencode-ai/plugin"
# OpenCode accepts a request that arrives while it boots and never answers it.
# A long client timeout turned that one lost request into the whole start-up.
HEALTH_TIMEOUT_SECONDS = 0.5
START_DEADLINE_SECONDS = 60.0
# A changed answer or step is sent at most this often, and the stop request is
# read at least once a second.
SNAPSHOT_SECONDS = 0.3
POLL_SECONDS = 1.0


class OpenCodeRuntimeError(RuntimeError):
    """Driver-authored diagnostics only, never provider or transport output."""


def prepare_plugin_install() -> None:
    """Keep package downloads out of the start of the live server.

    OpenCode downloads its plugin package into the config directory on every
    cold start, for custom tools and plugins kept there. A fresh container has
    none, so record the package as present and OpenCode leaves it alone. An
    image that does keep some there still gets its install, without the audit.
    """
    config_home = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    directory = Path(config_home) / "opencode"
    directory.mkdir(parents=True, exist_ok=True)
    custom = ("package.json", "node_modules", "plugin", "plugins", "tool", "tools")
    if not any((directory / name).exists() for name in custom):
        needs = {"dependencies": {PLUGIN_PACKAGE: "*"}}
        lock = {"lockfileVersion": 3, "packages": {"": needs}}
        (directory / "node_modules").mkdir()
        (directory / "package.json").write_text(json.dumps(needs))
        (directory / "package-lock.json").write_text(json.dumps(lock))
        return
    try:
        with (directory / ".npmrc").open("x") as npmrc:
            npmrc.write("audit=false\n")
    except FileExistsError:
        return


def read_events(stream: Any, events: queue.Queue[dict[str, Any] | None]) -> None:
    """Read the pinned server SSE feed with its native event envelopes."""
    try:
        for line in stream:
            if line.startswith(b"data: "):
                events.put(json.loads(line[6:]))
    except (OSError, ValueError):
        pass
    finally:
        events.put(None)


def connect_tools(server_url: str) -> None:
    """Make the server connect its tools now instead of during the first turn.

    Runs beside the first turn, so an unreachable tool server never delays it.
    """
    try:
        request(server_url + "/mcp")
    except (OSError, ValueError):
        return


class TurnText:
    """Assistant text for this turn, excluding user echoes and child sessions."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.user_message: str | None = None
        self.assistants: set[str] = set()
        self.parts: dict[str, str] = {}
        #: What the agent does now, and the tool it uses while that is "tool".
        self.activity = "connecting"
        self.tool: str | None = None

    def _step(self, part: dict[str, Any]) -> None:
        """Follow the newest part of the reply: a tool, its text or neither."""
        kind = part.get("type")
        status = (part.get("state") or {}).get("status")
        if kind == "tool" and status in {"pending", "running"}:
            self.activity, self.tool = "tool", str(part.get("tool") or "")
        elif kind == "text" and part.get("text"):
            self.activity, self.tool = "writing", None
        elif kind in {"tool", "reasoning", "step-start"}:
            self.activity, self.tool = "thinking", None

    def accept(self, event: dict[str, Any]) -> None:
        """Apply a delta or authoritative snapshot without double appending."""
        properties = event.get("properties") or {}
        if properties.get("sessionID") != self.session_id:
            return
        kind = event.get("type")
        info = properties.get("info") or {}
        if kind == "message.updated":
            if info.get("role") == "user":
                self.user_message = info["id"]
            elif (
                info.get("role") == "assistant"
                and info.get("parentID") == self.user_message
            ):
                if info["id"] not in self.assistants:
                    self.activity, self.tool = "thinking", None
                self.assistants.add(info["id"])
        part = properties.get("part") or {}
        if kind == "message.part.updated" and part.get("messageID") in self.assistants:
            self._step(part)
        if (
            kind == "message.part.updated"
            and part.get("messageID") in self.assistants
            and part.get("type") == "text"
        ):
            self.parts[part["id"]] = part.get("text", "")
        if (
            kind == "message.part.delta"
            and properties.get("messageID") in self.assistants
            and properties.get("field") == "text"
            and properties.get("partID") in self.parts
        ):
            self.parts[properties["partID"]] += properties.get("delta", "")
            self.activity, self.tool = "writing", None

    @property
    def text(self) -> str:
        """Return text in the order its parts first appeared."""
        return "\n".join(self.parts.values())


def last_message_id(server_url: str, session_id: str) -> str:
    """Mark where the session ends, so a turn is judged only by newer messages."""
    messages = request(server_url + f"/session/{session_id}/message?limit=1") or []
    return str(messages[-1]["info"]["id"]) if messages else ""


def finished_turn(
    server_url: str, session_id: str, previous: str
) -> tuple[dict[str, str], bool]:
    """Read the stored result of the turn that was submitted after ``previous``.

    ``run --attach`` exits when the prompt call returns, without waiting for its
    own event reader, so the last text and finish events never reach its output.
    The server has already stored them.

    Args:
        server_url: The live OpenCode server.
        session_id: The parent session. Child sessions have their own messages.
        previous: Last message before the turn, empty for a new session.

    Returns:
        The reply's text parts by id, and whether the reply really finished. A
        stored error, or no finished reply within the wait, is not finished.
    """
    deadline = time.monotonic() + RESULT_WAIT_SECONDS
    parts: dict[str, str] = {}
    while True:
        try:
            messages = request(server_url + f"/session/{session_id}/message") or []
        except (OSError, ValueError):
            messages = []
        ids = [message["info"]["id"] for message in messages]
        if not previous or previous in ids:
            start = ids.index(previous) + 1 if previous else 0
            replies = [
                message
                for message in messages[start:]
                if message["info"].get("role") == "assistant"
                and not message["info"].get("summary")
            ]
            parts = {
                part["id"]: part["text"]
                for message in replies
                for part in message.get("parts") or []
                if part.get("type") == "text" and part.get("text")
            }
            last = replies[-1]["info"] if replies else {}
            if last.get("error"):
                return parts, False
            if last.get("finish") in FINISHED:
                return parts, True
        if time.monotonic() >= deadline:
            return parts, False
        time.sleep(0.25)


def run_turn(
    server_url: str,
    model: str,
    prompt: str,
    turn: int,
    session_id: str,
    events: queue.Queue[dict[str, Any] | None],
) -> str:
    """Submit a turn to the existing server and durably publish answer snapshots."""
    command = [
        "opencode",
        "run",
        "--attach",
        server_url,
        "--format",
        "json",
        "--model",
        model,
    ]
    if session_id:
        command.extend(["--session", session_id])
    lines: queue.Queue[str | None] = queue.Queue()
    while not events.empty():
        if events.get_nowait() is None:
            raise OpenCodeRuntimeError("OpenCode event stream disconnected")
    streamed = TurnText(session_id)
    if turn > 1:
        streamed.activity = "thinking"
    previous = last_message_id(server_url, session_id) if session_id else ""
    final_parts: dict[str, str] = {}
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=child_environment(),
    ) as process:
        assert process.stdin is not None
        process.stdin.write(prompt)
        process.stdin.close()
        threading.Thread(target=drain, args=(process, lines), daemon=True).start()
        answer = ""
        interrupted = False
        last_poll = last_sent = 0.0
        sent: tuple[str, str, str | None] | None = None
        while True:
            while not events.empty():
                event = events.get_nowait()
                if event is None:
                    process.terminate()
                    raise OpenCodeRuntimeError("OpenCode event stream disconnected")
                streamed.accept(event)
            answer = streamed.text or "\n".join(final_parts.values())
            now = time.monotonic()
            snapshot = (answer, streamed.activity, streamed.tool)
            poll = now - last_poll >= POLL_SECONDS
            if poll or (snapshot != sent and now - last_sent >= SNAPSHOT_SECONDS):
                last_sent, sent = now, snapshot
                try:
                    control(
                        {
                            "turn": turn,
                            "answer": answer,
                            "activity": streamed.activity,
                            "tool": streamed.tool,
                        }
                    )
                    if poll:
                        last_poll = now
                    asked = control() if poll else {}
                    if asked.get("stop") or asked.get("interrupt"):
                        if session_id:
                            request(server_url + f"/session/{session_id}/abort", {})
                        process.terminate()
                        interrupted = True
                        break
                except (OSError, ValueError):
                    process.terminate()
                    raise
            try:
                line = lines.get(timeout=0.1)
            except queue.Empty:
                continue
            if line is None:
                break
            try:
                event = json.loads(line)
            except ValueError:
                continue
            kind = event.get("type")
            current_id = event.get("sessionID")
            if current_id and kind in {
                "step_start",
                "text",
                "step_finish",
                "error",
                "tool_use",
            }:
                if session_id and session_id != current_id:
                    continue
                session_id = current_id
                SESSION_ID_FILE.write_text(session_id)
            if kind == "text":
                text = (event.get("part") or {}).get("text", "")
                final_parts[(event.get("part") or {})["id"]] = text
                print(text, flush=True)
        code = process.wait(timeout=30)
    failed = False
    if not interrupted:
        completed = False
        if session_id:
            stored, completed = finished_turn(server_url, session_id, previous)
            for part_id, text in stored.items():
                if part_id not in final_parts:
                    print(text, flush=True)
            final_parts = stored or final_parts
        failed = code != 0 or not completed
    answer = "\n".join(final_parts.values()) or streamed.text
    control(
        {
            "turn": turn,
            "answer": answer,
            "finished": True,
            "error": failed,
            "interrupted": interrupted,
        }
    )
    if failed:
        raise OpenCodeRuntimeError("OpenCode did not finish the conversation turn")
    print("PRELOOP_AGENT_SESSION opencode " + session_id, flush=True)
    return session_id


def main() -> int:
    """Run one live server until idle expiry, an explicit end or a limit."""
    model, prompt_path, session_id = sys.argv[1:]
    # The port is loopback-only within an isolated container, never published.
    server_url = "http://127.0.0.1:4096"
    server = None
    try:
        first_turn = int(os.environ["PRELOOP_CONVERSATION_TURN"])
        if first_turn:
            control({"turn": first_turn, "activity": "connecting"})
        prepare_plugin_install()
        server = subprocess.Popen(
            ["opencode", "serve", "--hostname", "127.0.0.1", "--port", "4096"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={
                **child_environment(),
                "OPENCODE_DISABLE_AUTOUPDATE": "1",
                "OPENCODE_DISABLE_MODELS_FETCH": "1",
            },
        )
        deadline = time.monotonic() + START_DEADLINE_SECONDS
        while time.monotonic() < deadline:
            if server.poll() is not None:
                raise OpenCodeRuntimeError("OpenCode server exited during startup")
            try:
                request(server_url + "/global/health", timeout=HEALTH_TIMEOUT_SECONDS)
                break
            except OSError:
                time.sleep(0.05)
        else:
            raise OpenCodeRuntimeError("OpenCode server did not become ready")
        if session_id:
            try:
                restored = request(server_url + f"/session/{session_id}")
            except OSError as exc:
                raise OpenCodeRuntimeError(
                    "The saved OpenCode session could not be restored"
                ) from exc
            if restored.get("id") != session_id:
                raise OpenCodeRuntimeError(
                    "The restored OpenCode session identity does not match"
                )
        else:
            session_id = request(server_url + "/session", {})["id"]
        SESSION_ID_FILE.write_text(session_id)
        if first_turn:
            # A waiting workspace must not do this: its tools are granted only
            # while a turn is open, and the server keeps the list it reads first.
            threading.Thread(
                target=connect_tools, args=(server_url,), daemon=True
            ).start()
        print("PRELOOP_AGENT_SESSION opencode " + session_id, flush=True)
        events: queue.Queue[dict[str, Any] | None] = queue.Queue()
        stream = urllib.request.urlopen(server_url + "/event", timeout=30)
        threading.Thread(target=read_events, args=(stream, events), daemon=True).start()

        used = False
        unread = ""

        def submit(prompt: str, turn: int) -> None:
            """Submit through the existing OpenCode transport."""
            nonlocal session_id, used, unread
            used = True
            before = last_message_id(server_url, session_id)
            prompt = unread + prompt
            session_id = run_turn(server_url, model, prompt, turn, session_id, events)
            # A turn stopped before the server stored it would take its words,
            # and the first one the agent's instructions, out of the session.
            kept = last_message_id(server_url, session_id) != before
            unread = "" if kept else prompt + "\n\n"

        ConversationRuntime(control).run(Path(prompt_path).read_text(), submit)
        if not used:
            # Nobody wrote here, so there is no session worth a checkpoint.
            SESSION_ID_FILE.unlink(missing_ok=True)
        print("FLOW_EXECUTION_SUCCESS", flush=True)
        return 0
    except OpenCodeRuntimeError as exc:
        print(f"PRELOOP_CONVERSATION_FAILED RuntimeError: {exc}", flush=True)
        return 1
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        # Exception type only: urllib exceptions can contain transport details.
        print("PRELOOP_CONVERSATION_FAILED " + type(exc).__name__, flush=True)
        return 1
    finally:
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


if __name__ == "__main__":
    sys.exit(main())
