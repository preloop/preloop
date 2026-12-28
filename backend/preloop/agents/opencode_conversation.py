"""Stdlib driver embedded in the hosted container, using OpenCode's live server.

The server owns the native session for its entire lifetime. Short-lived `run
--attach` clients submit turns and format events; they do not restart the agent
server. Control-plane messages and answers use an execution-scoped capability.
"""

from __future__ import annotations

import contextlib
import gzip
import json
import os
import queue
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, cast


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
# OpenCode repeats a refused model request without end and waits as long as the
# answer's Retry-After says. A person is waiting, so stop well before that.
MODEL_ATTEMPTS = 3
MODEL_WAIT_SECONDS = 20.0
MODEL_RETRY_SECONDS = 60.0
#: Words of the gateway's own refusals, and the code this driver reports.
REFUSALS = (
    ("exceed your daily preloop agent limit", "daily_cap"),
    ("rest of your daily preloop agent limit", "daily_held"),
    ("limit of model requests", "request_limit"),
    ("cannot verify", "model_unavailable"),
    ("allowance", "allowance"),
    ("credit", "allowance"),
    ("budget", "budget"),
)
SESSION_TITLE = "Preloop agent"
#: The name of the tool server in the OpenCode configuration.
TOOL_SERVER = "preloop"
SESSION_ID_FILE = Path("/tmp/preloop-cli-session-id")
PLUGIN_PACKAGE = "@opencode-ai/plugin"
#: Where the Preloop agent reads the public source of Preloop. It is also the
#: server's directory, so everything outside it is outside the project.
SOURCE_ROOT = Path("/tmp/preloop-source")
#: The public repository and no other. The commit the server runs follows.
SOURCE_URL = "https://codeload.github.com/preloop/preloop/tar.gz/"
#: For everything, a second attempt included. The file tools wait a little longer.
SOURCE_SECONDS = 45.0
SOURCE_STALL_SECONDS = 15.0
SOURCE_ATTEMPTS = 2
#: About three times what the repository has. Skipped files count as well.
SOURCE_DOWNLOAD_BYTES = 150 * 1024 * 1024
SOURCE_UNPACKED_BYTES = 500 * 1024 * 1024
SOURCE_ENTRIES = 50_000
SOURCE_FILE_BYTES = 1024 * 1024
SOURCE_CHUNK = 128 * 1024
#: Tells the file tools that the tree is whole.
SOURCE_MARKER = "VERSION"
SOURCE_FILES = frozenset(
    (SOURCE_MARKER, "ARCHITECTURE.md", "README.md", "docker-compose.yml")
)
SOURCE_TREES = (
    "backend/preloop",
    "backend/presets",
    "cli",
    "docs",
    "frontend/src",
    "helm",
    "runtime-plugins",
)
SOURCE_SUFFIXES = frozenset(
    ".css .go .html .j2 .js .json .md .mjs .py .sh .toml .tpl .ts .txt .yaml "
    ".yml".split()
)
#: Generated, vendored, tests and history: large, and no answer is only there.
SOURCE_SKIPPED_DIRECTORIES = frozenset(
    "__pycache__ build dist fixtures generated node_modules static test testdata "
    "test-helpers tests vendor versions".split()
)
#: Not source, or a copy of what the agent reads through its own lookups. A
#: file with instructions for coding agents would be taken as instructions.
SOURCE_SKIPPED_FILES = frozenset(
    "AGENTS.md CLAUDE.md CONTEXT.md GEMINI.md docs_index.json example_session.json "
    "model_prices.json package-lock.json".split()
)
SOURCE_TEST_ENDINGS = (".test.ts", ".test.js", ".test.mjs", "_test.go")
#: Set when the agent first uses one of the tools below. Most conversations
#: never do, and they fetch nothing.
SOURCE_WANTED = threading.Event()
SOURCE_TOOLS = frozenset({"read", "grep", "glob"})
#: What the server is told while one of them runs. It owns the plain words.
SOURCE_TOOL = "preloop_source"
# OpenCode accepts a request that arrives while it boots and never answers it.
# A long client timeout turned that one lost request into the whole start-up.
HEALTH_TIMEOUT_SECONDS = 0.5
START_DEADLINE_SECONDS = 60.0
# How long a turn after one that was cut short waits for each tool request.
CONNECT_WAIT_SECONDS = 5.0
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


def offers_source() -> bool:
    """Whether the server that started this workspace named a commit to read."""
    return bool(os.environ.get("PRELOOP_CONVERSATION_SOURCE"))


class BoundedStream:
    """Bytes that stop with an error past a size or a point in time."""

    def __init__(
        self, read: Callable[[int], bytes], limit: int, deadline: float
    ) -> None:
        """Wrap ``read``, which may return less than it is asked for."""
        self._read = read
        self._left = limit
        self._deadline = deadline

    def read(self, size: int = -1) -> bytes:
        """Read at most one chunk."""
        if time.monotonic() > self._deadline:
            raise TimeoutError("The source took too long")
        data = self._read(min(size, SOURCE_CHUNK) if size > 0 else SOURCE_CHUNK)
        self._left -= len(data)
        if self._left < 0:
            raise ValueError("The source is larger than expected")
        return data


def keeps_source(path: PurePosixPath) -> bool:
    """Whether a file of the repository is source text the agent reads."""
    name = path.name
    if path.as_posix() in SOURCE_FILES:
        return True
    return (
        any(path.is_relative_to(tree) for tree in SOURCE_TREES)
        and not any(
            part.startswith(".") or part in SOURCE_SKIPPED_DIRECTORIES
            for part in path.parts[:-1]
        )
        and not name.startswith((".", "test_"))
        and name not in SOURCE_SKIPPED_FILES
        and not name.endswith(SOURCE_TEST_ENDINGS)
        and path.suffix in SOURCE_SUFFIXES
    )


def unpack_source(
    read: Callable[[int], bytes], commit: str, root: Path, deadline: float
) -> None:
    """Put the source text of one commit below ``root``, the marker last.

    Only plain files are written. A path outside the commit's own directory
    refuses the whole archive. The file tools wait for the marker, so a search
    never sees a part of the tree.

    Args:
        read: Reads the compressed archive.
        commit: The commit it has to be of.
        root: The empty directory the live server already runs in.
        deadline: When to give up, on the monotonic clock.

    Raises:
        ValueError: It is another commit, too large, or not what GitHub sends.
    """
    staging = root.with_name(root.name + ".part")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    packed = BoundedStream(read, SOURCE_DOWNLOAD_BYTES, deadline)
    content = BoundedStream(
        gzip.GzipFile(fileobj=cast(Any, packed), mode="rb").read,
        SOURCE_UNPACKED_BYTES,
        deadline,
    )
    with tarfile.open(
        fileobj=cast(Any, content), mode="r|", bufsize=SOURCE_CHUNK
    ) as archive:
        # Git writes the commit it packed into the header of the archive.
        if archive.pax_headers.get("comment") != commit:
            raise ValueError("The archive is of another commit")
        for count, entry in enumerate(archive, start=1):
            top, *inside = PurePosixPath(entry.name).parts
            if top != f"preloop-{commit}" or ".." in inside or count > SOURCE_ENTRIES:
                raise ValueError("Unexpected entry in the source archive")
            path = PurePosixPath(*inside)
            if (
                not entry.isreg()
                or entry.size > SOURCE_FILE_BYTES
                or not keeps_source(path)
            ):
                continue
            file = archive.extractfile(entry)
            assert file is not None
            target = staging / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(file.read())
            target.chmod(0o444)
    # The checksum of the whole comes last.
    while content.read():
        pass
    marker = staging / SOURCE_MARKER
    if not marker.is_file():
        raise ValueError("The source archive is not complete")
    for item in staging.iterdir():
        if item != marker:
            item.rename(root / item.name)
    marker.rename(root / marker.name)
    staging.rmdir()


class RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """Take the source from the address above or not at all."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        """Turn a redirect into the error of its status."""
        return None


def fetch_source(root: Path = SOURCE_ROOT) -> None:
    """Download the source from GitHub when the agent first looks for it.

    The request carries no credential. The file tools wait for the tree. When
    it cannot be had, a mark tells them to say so, and the conversation goes on
    without it.
    """
    SOURCE_WANTED.wait()
    commit = os.environ["PRELOOP_CONVERSATION_SOURCE"]
    deadline = time.monotonic() + SOURCE_SECONDS
    opener = urllib.request.build_opener(RefuseRedirects)
    reason = ""
    for attempt in range(SOURCE_ATTEMPTS):
        left = deadline - time.monotonic()
        if left <= 0:
            break
        try:
            with opener.open(
                SOURCE_URL + commit, timeout=min(left, SOURCE_STALL_SECONDS)
            ) as response:
                # One network read at a time, so a trickle meets the deadline.
                unpack_source(response.read1, commit, root, deadline)
            return
        except Exception as exc:  # Without the mark, the file tools would wait.
            reason = type(exc).__name__
            if isinstance(exc, (ValueError, urllib.error.HTTPError)):
                break  # GitHub answered. It would answer the same again.
        if attempt + 1 < SOURCE_ATTEMPTS:
            time.sleep(1)
    root.with_name(root.name + ".failed").touch()
    shutil.rmtree(root.with_name(root.name + ".part"), ignore_errors=True)
    print(f"PRELOOP_AGENT_SOURCE unavailable {reason}", flush=True)


def reported_tool(tool: str | None) -> str | None:
    """Name the step for the server: its file tools only ever read the source."""
    return SOURCE_TOOL if tool in SOURCE_TOOLS and offers_source() else tool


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


def reconnect_tools(server_url: str) -> bool:
    """Make the live server read its tools again, before the next model request.

    Tools are granted only while a turn is open, and the server keeps the list
    it read first. A list read after a Stop is empty, so every later turn would
    reach the model without tools and it would write its calls as text.

    Returns:
        Whether the server connected again, so the list belongs to this turn.
    """
    try:
        for action in ("disconnect", "connect"):
            request(
                server_url + f"/mcp/{TOOL_SERVER}/{action}",
                {},
                timeout=CONNECT_WAIT_SECONDS,
            )
        status = request(server_url + "/mcp", timeout=CONNECT_WAIT_SECONDS) or {}
    except (OSError, ValueError):
        return False
    return (status.get(TOOL_SERVER) or {}).get("status") == "connected"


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


def progressed(event: dict[str, Any], session_id: str) -> bool:
    """Whether this event shows that the model answered or a tool ran.

    The start of a model request is not progress, so a request that is silent
    or fails keeps the time it began to wait.
    """
    properties = event.get("properties") or {}
    part = properties.get("part") or {}
    if session_id != (properties.get("sessionID") or part.get("sessionID")):
        return False
    return event.get("type") == "message.part.delta" or (
        event.get("type") == "message.part.updated"
        and part.get("type") in {"text", "reasoning", "tool", "step-finish"}
    )


def refusal(event: dict[str, Any], session_id: str, waited: float) -> str | None:
    """Say why the model request of this turn cannot succeed soon.

    Args:
        event: One event of the server's feed.
        session_id: The turn's session. Child sessions report their own.
        waited: Seconds since the turn was submitted or last made progress.

    Returns:
        A reason code, or None while the turn can still finish.
    """
    properties = event.get("properties") or {}
    if properties.get("sessionID") != session_id:
        return None
    if event.get("type") == "session.status":
        status = properties.get("status") or {}
        if status.get("type") != "retry":
            return None
        wait = float(status.get("next") or 0) / 1000 - time.time()
        if (
            int(status.get("attempt") or 0) < MODEL_ATTEMPTS
            and wait <= MODEL_WAIT_SECONDS
            and waited < MODEL_RETRY_SECONDS
        ):
            return None
        message = status.get("message")
    elif event.get("type") == "session.error":
        error = properties.get("error") or {}
        if error.get("name") != "APIError":
            return None
        data = error.get("data") or {}
        code = data.get("statusCode")
        if code == 402:
            return "allowance"
        if code and code != 429 and code < 500:
            # The model was reached and refused this request itself.
            return None
        message = data.get("message")
    else:
        return None
    words = str(message).lower()
    return next((code for text, code in REFUSALS if text in words), "model_unavailable")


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
) -> tuple[str, bool]:
    """Submit a turn to the existing server and durably publish answer snapshots.

    Returns:
        The native session, and whether the turn came to its own end.
    """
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
        reason: str | None = None
        waiting_since = time.monotonic()
        bounded = os.environ.get("PRELOOP_CONVERSATION_BOUNDED") == "1"
        last_poll = last_sent = 0.0
        sent: tuple[str, str, str | None] | None = None
        while True:
            while not events.empty():
                event = events.get_nowait()
                if event is None:
                    process.terminate()
                    raise OpenCodeRuntimeError("OpenCode event stream disconnected")
                streamed.accept(event)
                if streamed.tool in SOURCE_TOOLS:
                    SOURCE_WANTED.set()
                if progressed(event, session_id):
                    waiting_since = time.monotonic()
                if bounded and reason is None:
                    waited = time.monotonic() - waiting_since
                    reason = refusal(event, session_id, waited)
            if reason is not None:
                with contextlib.suppress(OSError, ValueError):
                    request(server_url + f"/session/{session_id}/abort", {})
                process.terminate()
                break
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
                            "tool": reported_tool(streamed.tool),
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
    if reason is not None:
        failed = True
    elif not interrupted:
        completed = False
        if session_id:
            stored, completed = finished_turn(server_url, session_id, previous)
            for part_id, text in stored.items():
                if part_id not in final_parts:
                    print(text, flush=True)
            final_parts = stored or final_parts
        failed = code != 0 or not completed
        while failed and bounded and reason is None and not events.empty():
            # The client can exit before its last event was read above.
            reason = refusal(
                events.get_nowait() or {},
                session_id,
                time.monotonic() - waiting_since,
            )
    answer = "\n".join(final_parts.values()) or streamed.text
    control(
        {
            "turn": turn,
            "answer": answer,
            "finished": True,
            "error": failed,
            "interrupted": interrupted,
            **({"reason": reason} if reason else {}),
        }
    )
    if failed and not bounded:
        raise OpenCodeRuntimeError("OpenCode did not finish the conversation turn")
    # Where a person waits, only the turn failed: the live server takes the next.
    print("PRELOOP_AGENT_SESSION opencode " + session_id, flush=True)
    return session_id, not (failed or interrupted)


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
        source = offers_source()
        if source:
            SOURCE_ROOT.mkdir(exist_ok=True)
        server = subprocess.Popen(
            ["opencode", "serve", "--hostname", "127.0.0.1", "--port", "4096"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=SOURCE_ROOT if source else None,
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
            # OpenCode asks the model to name an unnamed session. Here every
            # request counts against the person's turn, and nobody sees the name.
            named = os.environ.get("PRELOOP_CONVERSATION_BOUNDED") == "1"
            title = {"title": SESSION_TITLE} if named else {}
            session_id = request(server_url + "/session", title)["id"]
        SESSION_ID_FILE.write_text(session_id)
        if source:
            threading.Thread(target=fetch_source, daemon=True).start()
        connecting: threading.Thread | None = None
        if first_turn:
            # A waiting workspace must not do this: its tools are granted only
            # while a turn is open, and the server keeps the list it reads first.
            connecting = threading.Thread(
                target=connect_tools, args=(server_url,), daemon=True
            )
            connecting.start()
        print("PRELOOP_AGENT_SESSION opencode " + session_id, flush=True)
        events: queue.Queue[dict[str, Any] | None] = queue.Queue()
        stream = urllib.request.urlopen(server_url + "/event", timeout=30)
        threading.Thread(target=read_events, args=(stream, events), daemon=True).start()

        used = False
        unread = ""
        # The last turn was cut short, so its tool list may have been read late.
        stale_tools = False

        def submit(prompt: str, turn: int) -> None:
            """Submit through the existing OpenCode transport."""
            nonlocal session_id, used, unread, stale_tools
            used = True
            if stale_tools:
                if connecting is not None:
                    # Its answer must not arrive after the new list.
                    connecting.join(CONNECT_WAIT_SECONDS)
                stale_tools = not reconnect_tools(server_url)
            before = last_message_id(server_url, session_id)
            prompt = unread + prompt
            session_id, completed = run_turn(
                server_url, model, prompt, turn, session_id, events
            )
            stale_tools = stale_tools or not completed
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
