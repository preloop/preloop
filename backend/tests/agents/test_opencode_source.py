"""The Preloop agent reads the public source of Preloop and nothing beside it."""

import contextlib
import gzip
import http.server
import io
import json
import shutil
import socket
import subprocess
import tarfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from preloop.agents import opencode
from preloop.agents import opencode_conversation as driver
from preloop.agents.opencode import OpenCodeAgent
from preloop.services import agent_source

HOOK = Path(opencode.__file__).with_name("opencode_source_tools.mjs")
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is required")
COMMIT = "a1" * 20
OTHER = "b2" * 20
FILES = {
    "backend/preloop/config.py": "SWITCH = 'PRELOOP_EXAMPLE'\n",
    "VERSION": "1.2.3\n",
}
Answer = Callable[[http.server.BaseHTTPRequestHandler], None]


def _archive(
    files: dict[str, str],
    *,
    commit: str = COMMIT,
    top: str | None = None,
    special: tuple[bytes, str] | None = None,
) -> bytes:
    """Build an archive as GitHub does: one directory, the commit in the header."""
    top = f"preloop-{commit}/" if top is None else top
    buffer = io.BytesIO()
    with tarfile.open(
        fileobj=buffer,
        mode="w:gz",
        format=tarfile.PAX_FORMAT,
        pax_headers={"comment": commit},
    ) as tar:
        directory = tarfile.TarInfo(top or ".")
        directory.type = tarfile.DIRTYPE
        tar.addfile(directory)
        if special:
            entry = tarfile.TarInfo(top + "backend/preloop/special.py")
            entry.type, entry.linkname = special
            tar.addfile(entry)
        for name, text in files.items():
            entry = tarfile.TarInfo(top + name)
            entry.size = len(text)
            tar.addfile(entry, io.BytesIO(text.encode()))
    return buffer.getvalue()


def _unpack(data: bytes, root: Path) -> None:
    """Unpack bytes that are already here."""
    driver.unpack_source(io.BytesIO(data).read, COMMIT, root, time.monotonic() + 30)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """The empty directory the live server runs in."""
    path = tmp_path / "source"
    path.mkdir()
    return path


@pytest.fixture
def wanted(monkeypatch: pytest.MonkeyPatch) -> None:
    """A workspace whose agent has just looked for the source."""
    monkeypatch.setenv("PRELOOP_CONVERSATION_SOURCE", COMMIT)
    monkeypatch.setenv("PRELOOP_CONVERSATION_TOKEN", "synthetic-capability")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(driver, "SOURCE_WANTED", threading.Event())
    driver.SOURCE_WANTED.set()


@contextlib.contextmanager
def _github(monkeypatch: pytest.MonkeyPatch, answer: Answer) -> Iterator[list[Any]]:
    """Stand in for GitHub on this machine and record what it is asked."""
    asked: list[Any] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            asked.append((self.path, dict(self.headers)))
            with contextlib.suppress(OSError):
                answer(self)

        def log_message(self, *args: Any) -> None:
            """Keep the test output quiet."""

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_port}/preloop/preloop/tar.gz/"
    monkeypatch.setattr(driver, "SOURCE_URL", address)
    try:
        yield asked
    finally:
        server.shutdown()
        server.server_close()


def _sends(data: bytes, status: int = 200, **headers: str) -> Answer:
    """Answer every request with the same bytes."""

    def answer(handler: http.server.BaseHTTPRequestHandler) -> None:
        handler.send_response(status)
        for name, value in headers.items():
            handler.send_header(name, value)
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    return answer


def _is_marked_unavailable(root: Path) -> bool:
    """Whether the tools are told, and nothing of an archive is left."""
    left = sorted(item.name for item in root.parent.iterdir())
    return left == ["source", "source.failed"] and not list(root.iterdir())


def test_the_archive_becomes_read_only_files(root: Path) -> None:
    """The directory itself stays, because the server already runs in it."""
    before = root.stat().st_ino
    _unpack(_archive(FILES), root)
    assert root.stat().st_ino == before
    for name, text in FILES.items():
        assert (root / name).read_text() == text
        assert (root / name).stat().st_mode & 0o777 == 0o444
    assert sorted(item.name for item in root.parent.iterdir()) == ["source"]


def test_source_docs_and_chart_are_kept_and_the_rest_is_not(root: Path) -> None:
    """Tests crowd out answers. Instruction files would be taken as such."""
    kept = {
        *FILES,
        "README.md",
        "backend/presets/one.yaml",
        "cli/main.go",
        "docs/guide/index.md",
        "frontend/src/app.ts",
        "helm/preloop/templates/_helpers.tpl",
        "helm/preloop/values.yaml",
    }
    left_out = {
        "AGENTS.md",
        "openapi.yaml",
        "backend/tests/test_config.py",
        "backend/preloop/CLAUDE.md",
        "backend/preloop/.env",
        "backend/preloop/versions/one.py",
        "cli/main_test.go",
        "cli/testdata/one.json",
        "docs/.hidden/one.md",
        "docs/assets/one.png",
        "frontend/src/app.test.ts",
        "frontend/src/large.ts",
    }
    files = dict.fromkeys(kept | left_out, "x")
    files["frontend/src/large.ts"] = "x" * (driver.SOURCE_FILE_BYTES + 1)
    _unpack(_archive(files), root)
    found = {
        path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()
    }
    assert found == kept


@pytest.mark.parametrize(
    "special",
    [
        (tarfile.SYMTYPE, "/proc/self/environ"),
        (tarfile.LNKTYPE, "/etc/passwd"),
        (tarfile.CHRTYPE, ""),
        (tarfile.FIFOTYPE, ""),
    ],
    ids=["link", "hard link", "device", "pipe"],
)
def test_only_plain_files_are_written(root: Path, special: tuple[bytes, str]) -> None:
    """The repository has a few links, so they do not refuse the rest."""
    _unpack(_archive(FILES, special=special), root)
    assert (root / "VERSION").exists()
    assert not (root / "backend/preloop/special.py").is_symlink()
    assert not (root / "backend/preloop/special.py").exists()


@pytest.mark.parametrize(
    "bad",
    [
        _archive({"../outside.py": "x", **FILES}),
        _archive({"docs/../../../outside.md": "x", **FILES}),
        _archive(FILES, top="/tmp/"),
        _archive(FILES, top=""),
        _archive(FILES, commit=OTHER),
        _archive(FILES, commit=OTHER, top=f"preloop-{COMMIT}/"),
        _archive(FILES, top=f"preloop-{OTHER}/"),
        _archive({"backend/preloop/config.py": "x"}),
        _archive(FILES)[:-30],
        _archive(FILES)[:-6] + b"000000",
        gzip.compress(b"not an archive"),
        b"<html>Sign in to this network</html>",
    ],
    ids=[
        "parent",
        "deep parent",
        "absolute",
        "no directory",
        "other commit",
        "other commit in the header",
        "other commit in the paths",
        "no marker",
        "cut",
        "checksum",
        "other",
        "page",
    ],
)
def test_a_bad_archive_leaves_no_tree(root: Path, bad: bytes) -> None:
    """Nothing lands outside, and a search never sees a part of the source."""
    with pytest.raises((ValueError, EOFError, OSError, tarfile.TarError)):
        _unpack(bad, root)
    assert not list(root.iterdir())
    assert not list(root.parent.rglob("outside.*"))


@pytest.mark.parametrize(
    ("limit", "value"),
    [
        ("SOURCE_DOWNLOAD_BYTES", 200),
        ("SOURCE_UNPACKED_BYTES", 5_000),
        ("SOURCE_ENTRIES", 2),
    ],
)
def test_an_oversized_archive_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch, limit: str, value: int
) -> None:
    """Skipped files count, so a bomb outside the kept directories does too."""
    data = _archive({"openapi.yaml": "x" * 100_000, **FILES})
    monkeypatch.setattr(driver, limit, value)
    with pytest.raises(ValueError):
        _unpack(data, root)
    assert not list(root.iterdir())


def test_this_repository_fits_with_room_to_grow(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Git packs this checkout as GitHub does. Half of each limit has to do."""
    checkout = Path(opencode.__file__).resolve().parents[3]
    git = ["git", "-C", str(checkout)]
    head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True)
    if head.returncode or not (checkout / ".git").exists():
        pytest.skip("Not a checkout of the public repository")
    commit = head.stdout.strip()
    packed = subprocess.run(
        [*git, "archive", "--format=tar.gz", f"--prefix=preloop-{commit}/", commit],
        capture_output=True,
        check=True,
    ).stdout
    for name in ("DOWNLOAD_BYTES", "UNPACKED_BYTES", "ENTRIES"):
        limit = f"SOURCE_{name}"
        monkeypatch.setattr(driver, limit, getattr(driver, limit) // 2)
    driver.unpack_source(io.BytesIO(packed).read, commit, root, time.monotonic() + 60)
    for tree in driver.SOURCE_TREES:
        assert any(path.is_file() for path in (root / tree).rglob("*")), tree
    for name in (
        *driver.SOURCE_FILES,
        "backend/preloop/agents/opencode_conversation.py",
        "docs/architecture/flows.md",
        "helm/preloop/values.yaml",
        "helm/preloop/templates/_helpers.tpl",
    ):
        assert (root / name).is_file(), name
    assert not list(root.rglob("CLAUDE.md")) + list(root.rglob("AGENTS.md"))


def test_the_source_comes_from_the_public_repository_at_that_commit(
    root: Path, wanted: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One download, and nothing in it says who asks."""
    assert driver.SOURCE_URL == ("https://codeload.github.com/preloop/preloop/tar.gz/")
    with _github(monkeypatch, _sends(_archive(FILES))) as asked:
        driver.fetch_source(root)
    assert (root / "VERSION").exists()
    assert not root.with_name("source.failed").exists()
    [(path, headers)] = asked
    assert path == f"/preloop/preloop/tar.gz/{COMMIT}"
    assert {name.lower() for name in headers} == {
        "accept-encoding",
        "connection",
        "host",
        "user-agent",
    }
    assert "synthetic-capability" not in str(headers)


@pytest.mark.parametrize(
    "answer",
    [
        _sends(_archive(FILES, commit=OTHER)),
        _sends(b"404: Not Found", status=404),
        _sends(b"", status=302, Location="/elsewhere"),
    ],
    ids=["other commit", "unknown commit", "redirect"],
)
def test_a_final_answer_is_not_asked_again(
    root: Path, wanted: None, monkeypatch: pytest.MonkeyPatch, answer: Answer
) -> None:
    """GitHub was reached. The same 54 MB would not get better."""
    with _github(monkeypatch, answer) as asked:
        driver.fetch_source(root)
    assert len(asked) == 1
    assert _is_marked_unavailable(root)


def test_a_lost_connection_is_tried_once_more(
    root: Path, wanted: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first answer breaks off in the middle of the archive."""
    data = _archive(FILES)
    answers = [data[:60], data]

    def answer(handler: http.server.BaseHTTPRequestHandler) -> None:
        handler.send_response(200)
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(answers.pop(0))

    with _github(monkeypatch, answer) as asked:
        driver.fetch_source(root)
    assert len(asked) == 2
    assert (root / "VERSION").exists()


def test_an_unreachable_host_is_said_and_not_waited_for(
    root: Path, wanted: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing listens there. The tools hear of it within seconds."""
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    monkeypatch.setattr(driver, "SOURCE_URL", f"http://127.0.0.1:{port}/")
    began = time.monotonic()
    driver.fetch_source(root)
    assert time.monotonic() - began < 10
    assert _is_marked_unavailable(root)


@pytest.mark.parametrize("trickle", [True, False], ids=["trickle", "silence"])
def test_a_slow_host_meets_the_deadline(
    root: Path, wanted: None, monkeypatch: pytest.MonkeyPatch, trickle: bool
) -> None:
    """Also one that keeps the connection alive with a byte at a time."""
    over = threading.Event()
    data = _archive(FILES)

    def answer(handler: http.server.BaseHTTPRequestHandler) -> None:
        handler.send_response(200)
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        for byte in data if trickle else b"":
            handler.wfile.write(bytes([byte]))
            if over.wait(0.05):
                return
        over.wait(20)

    monkeypatch.setattr(driver, "SOURCE_SECONDS", 1.0)
    began = time.monotonic()
    with _github(monkeypatch, answer):
        driver.fetch_source(root)
        took = time.monotonic() - began
        over.set()
    assert took < 5
    assert _is_marked_unavailable(root)


def test_the_tools_wait_longer_than_the_driver_tries() -> None:
    """Otherwise a download that succeeds late is reported as impossible."""
    assert f"WAIT_MS = {int(driver.SOURCE_SECONDS) + 5}_000;" in HOOK.read_text()


def test_a_conversation_that_never_looks_fetches_nothing(
    root: Path, wanted: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fetch waits for the first use of one of the file tools."""
    monkeypatch.setattr(driver, "SOURCE_WANTED", threading.Event())
    with _github(monkeypatch, _sends(_archive(FILES))) as asked:
        fetch = threading.Thread(target=driver.fetch_source, args=(root,), daemon=True)
        fetch.start()
        time.sleep(0.2)
        assert not asked
        driver.SOURCE_WANTED.set()
        fetch.join(10)
        assert len(asked) == 1
    assert (root / "VERSION").exists()


def test_the_step_names_the_source_only_where_it_is_the_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another flow's file tools read its own repository."""
    monkeypatch.setenv("PRELOOP_CONVERSATION_SOURCE", COMMIT)
    assert driver.reported_tool("grep") == driver.SOURCE_TOOL
    assert driver.reported_tool("preloop_preloop_call") == "preloop_preloop_call"
    assert driver.reported_tool(None) is None
    monkeypatch.delenv("PRELOOP_CONVERSATION_SOURCE")
    assert driver.reported_tool("grep") == "grep"


def _config(management_only: bool) -> dict[str, Any]:
    """Build the configuration of one workspace."""
    config: dict[str, Any] = OpenCodeAgent({})._build_opencode_config(
        "fixture",
        "openai",
        {"agent_config": {"management_only": management_only}},
        60_000,
    )
    return config


def test_the_rules_allow_the_source_and_deny_the_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every rule set begins with a denial, and no tool that writes is there."""
    monkeypatch.setattr(agent_source, "COMMIT", "")
    without = _config(True)
    assert "read" not in without["permission"] and "plugin" not in without
    monkeypatch.setattr(agent_source, "COMMIT", COMMIT)
    config = _config(True)
    rules = config["permission"]
    assert next(iter(rules)) == "*" and rules["*"] == "deny"
    # The last rule that matches wins, so the denial has to come first.
    for name, base in (("read", "tmp"), ("external_directory", "/tmp")):
        assert list(rules[name].items()) == [
            ("*", "deny"),
            (f"{base}/preloop-source", "allow"),
            (f"{base}/preloop-source/*", "allow"),
        ]
    added = set(rules) - set(without["permission"])
    assert added == {"read", "grep", "glob", "external_directory"}
    assert config["plugin"] == [opencode.SOURCE_TOOLS_PATH]
    assert config["lsp"] is False
    # Any other flow keeps its own tools, whatever this server can offer.
    other = _config(False)
    assert other["permission"] == "allow" and "plugin" not in other


def _hook(root: Path, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Run calls through the real hook, with a stand-in for the harness's tool."""
    script = f"""
import {{ sourceTools }} from {json.dumps(HOOK.as_uri())};
const hooks = sourceTools({json.dumps(str(root))}, 300);
const answers = [];
for (const call of {json.dumps(calls)}) {{
  if (call.tool === "message") await hooks["chat.message"]({{}}, {{}});
  const out = {{ args: call.args }};
  try {{
    await hooks["tool.execute.before"]({{ tool: call.tool }}, out);
    const result = {{ output: call.output ?? "" }};
    await hooks["tool.execute.after"]({{ tool: call.tool }}, result);
    answers.push({{ args: out.args, output: result.output }});
  }} catch (error) {{
    answers.push({{ error: error.message }});
  }}
}}
console.log(JSON.stringify(answers));
"""
    done = subprocess.run(
        # Through stdin: Linux limits one argument to 128 KB.
        ["node", "--input-type=module", "-"],
        input=script,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    answers: list[dict[str, Any]] = json.loads(done.stdout)
    return answers


@pytest.fixture
def filled(root: Path) -> Path:
    """The source as a workspace has it."""
    _unpack(_archive(FILES), root)
    return root


@needs_node
def test_a_path_outside_the_source_is_refused(filled: Path) -> None:
    """Also through a parent, a similar name or a link inside the tree."""
    beside = filled.with_name("source-tools")
    beside.mkdir()
    (filled / "backend/link").symlink_to("/etc")
    outside = [
        ("read", {"filePath": "/proc/self/environ"}),
        ("read", {"filePath": "/workspace/opencode.json"}),
        ("read", {"filePath": f"{filled}/../../etc/passwd"}),
        ("read", {"filePath": "../elsewhere.py"}),
        ("read", {"filePath": str(beside)}),
        ("read", {"filePath": "backend/link/passwd"}),
        ("grep", {"pattern": "token", "path": "/"}),
        ("grep", {"pattern": "token", "path": ".."}),
        ("glob", {"pattern": "*", "path": "/tmp"}),
    ]
    answers = _hook(filled, [{"tool": tool, "args": args} for tool, args in outside])
    assert [answer.get("error") for answer in answers] == [
        "Only the source of Preloop can be read here."
    ] * len(outside)


@needs_node
def test_calls_default_to_the_source_and_reads_are_short(filled: Path) -> None:
    """A session saved elsewhere, or a model that asks for a lot, changes nothing."""
    top = str(filled.resolve())
    asked = [
        {"tool": "grep", "args": {"pattern": "SWITCH"}},
        {"tool": "read", "args": {"filePath": "VERSION", "limit": 9000}},
        {"tool": "read", "args": {"filePath": f"{filled}/VERSION", "limit": 20}},
        {"tool": "preloop_preloop_call", "args": {"operation_id": "x"}},
    ]
    grep, large, small, other = _hook(filled, asked)
    assert grep["args"]["path"] == top
    assert large["args"] == {"filePath": f"{top}/VERSION", "limit": 200}
    assert small["args"]["limit"] == 20
    assert other == {"args": {"operation_id": "x"}, "output": ""}


@needs_node
def test_results_are_short_and_say_what_the_source_cannot_tell(filled: Path) -> None:
    """File and line first. Each result repeats that it shows no live state."""
    matches = "\n".join(
        f"{filled}/backend/preloop/m{number}.py:\n  Line 1: {'x' * 500}\n"
        for number in range(100)
    )
    paths = "\n".join(f"{filled}/f{number}.py" for number in range(100))
    text = "\n".join(f"{number}: {'y' * 90}" for number in range(400))
    listed = {"pattern": "x"}
    grep, glob, read = _hook(
        filled,
        [
            {"tool": "grep", "args": listed, "output": matches},
            {"tool": "glob", "args": listed, "output": paths},
            {"tool": "read", "args": {"filePath": "VERSION"}, "output": text},
        ],
    )
    assert grep["output"].count("  Line ") == 40
    assert "backend/preloop/m0.py:" in grep["output"]
    assert glob["output"].count(".py") == 40
    assert "Read on with offset" in read["output"]
    for answer in (grep, glob, read):
        assert str(filled) not in answer["output"]
        assert len(answer["output"]) < 13_000
        assert "Not whether it is switched on here" in answer["output"]


@needs_node
def test_one_message_reads_a_bounded_amount(filled: Path) -> None:
    """A greedy turn cannot fill the day with source. The next message can read."""
    page = "\n".join(f"{number}: {'y' * 90}" for number in range(400))
    read = {"tool": "read", "args": {"filePath": "VERSION"}, "output": page}
    again = {"tool": "message", "args": {}}
    answers = _hook(filled, [*[read] * 10, again, read])
    refused = ["error" in answer for answer in answers]
    assert refused == [False] * 5 + [True] * 5 + [False, False]
    assert "Answer from it" in answers[6]["error"]


@needs_node
@pytest.mark.parametrize("failed", [True, False])
def test_a_missing_tree_is_never_an_empty_result(root: Path, failed: bool) -> None:
    """ "No files found" would read as "Preloop does not have this"."""
    if failed:
        root.with_name("source.failed").touch()
    look = {"tool": "grep", "args": {"pattern": "x"}}
    began = time.monotonic()
    answers = _hook(root, [look] * 20)
    # Twenty calls share one wait of 0.3 seconds.
    assert time.monotonic() - began < 5
    assert len({answer["error"] for answer in answers}) == 1
    answer = answers[0]
    assert "not available in this workspace" in answer["error"]
    assert "Do not conclude" in answer["error"]
    assert "Say in one sentence that you cannot read the source" in answer["error"]
