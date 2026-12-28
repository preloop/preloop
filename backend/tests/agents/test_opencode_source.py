"""The Preloop agent reads the public source of Preloop and nothing beside it."""

import gzip
import io
import json
import shutil
import subprocess
import tarfile
import threading
from pathlib import Path
from typing import Any

import pytest
from preloop.agents import opencode
from preloop.agents import opencode_conversation as driver
from preloop.agents.opencode import OpenCodeAgent
from preloop.services import agent_source

HOOK = Path(opencode.__file__).with_name("opencode_source_tools.mjs")
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is required")
FILES = {
    "backend/preloop/config.py": "SWITCH = 'PRELOOP_EXAMPLE'\n",
    "VERSION": "1.2.3\n",
}


def _archive(files: dict[str, str], link: str | None = None) -> bytes:
    """Build an archive in memory."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        if link:
            entry = tarfile.TarInfo("backend/link.py")
            entry.type, entry.linkname = tarfile.SYMTYPE, link
            tar.addfile(entry)
        for name, text in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(text)
            tar.addfile(entry, io.BytesIO(text.encode()))
    return buffer.getvalue()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """The empty directory the live server runs in."""
    path = tmp_path / "source"
    path.mkdir()
    return path


@pytest.fixture
def capability(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the driver a synthetic control address and a wish for the source."""
    monkeypatch.setenv(
        "PRELOOP_CONVERSATION_URL", "http://example.com/flow-conversations/c/runtime"
    )
    monkeypatch.setenv("PRELOOP_CONVERSATION_TOKEN", "synthetic")
    monkeypatch.setattr(driver.time, "sleep", lambda seconds: None)
    wanted = threading.Event()
    wanted.set()
    monkeypatch.setattr(driver, "SOURCE_WANTED", wanted)


def test_the_archive_becomes_read_only_files(root: Path) -> None:
    """The directory itself stays, because the server already runs in it."""
    before = root.stat().st_ino
    driver.unpack_source(io.BytesIO(_archive(FILES)), root)
    assert root.stat().st_ino == before
    for name, text in FILES.items():
        assert (root / name).read_text() == text
        assert (root / name).stat().st_mode & 0o777 == 0o444
    assert sorted(item.name for item in root.parent.iterdir()) == ["source"]


@pytest.mark.parametrize(
    "bad",
    [
        _archive({"../outside.py": "x", **FILES}),
        _archive({"/tmp/outside.py": "x", **FILES}),
        _archive(FILES, link="/proc/self/environ"),
        _archive({"backend/preloop/config.py": "x"}),
        _archive(FILES)[:-30],
        gzip.compress(b"not an archive"),
    ],
    ids=["parent", "absolute", "link", "no marker", "cut", "other"],
)
def test_a_bad_archive_leaves_no_tree(root: Path, bad: bytes) -> None:
    """Nothing lands outside, and a search never sees a part of the source."""
    with pytest.raises((ValueError, EOFError, OSError, tarfile.TarError)):
        driver.unpack_source(io.BytesIO(bad), root)
    assert not list(root.iterdir())
    assert not (root.parent / "outside.py").exists()


def test_the_source_comes_from_the_server_that_started_the_workspace(
    root: Path, capability: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One lost request is repeated. The capability is the conversation's own."""
    asked: list[Any] = []

    def urlopen(request: Any, timeout: float) -> io.BytesIO:
        asked.append(request)
        if len(asked) == 1:
            raise TimeoutError
        return io.BytesIO(_archive(FILES))

    monkeypatch.setattr(driver.urllib.request, "urlopen", urlopen)
    driver.fetch_source(root)
    assert (root / "VERSION").exists()
    assert asked[-1].full_url == "http://example.com/flow-conversations/c/source"
    assert asked[-1].headers["Authorization"] == "Bearer synthetic"
    assert not root.with_name("source.failed").exists()


def test_without_the_source_the_tools_are_told(
    root: Path, capability: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An older server or a broken download leaves a mark, not an empty tree."""

    def urlopen(request: Any, timeout: float) -> io.BytesIO:
        raise OSError("not found")

    monkeypatch.setattr(driver.urllib.request, "urlopen", urlopen)
    driver.fetch_source(root)
    assert root.with_name("source.failed").exists()
    assert not list(root.iterdir())


def test_a_conversation_that_never_looks_fetches_nothing(
    root: Path, capability: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fetch waits for the first use of one of the file tools."""
    monkeypatch.setattr(driver, "SOURCE_WANTED", threading.Event())
    asked = threading.Event()

    def urlopen(request: Any, timeout: float) -> io.BytesIO:
        asked.set()
        return io.BytesIO(_archive(FILES))

    monkeypatch.setattr(driver.urllib.request, "urlopen", urlopen)
    fetch = threading.Thread(target=driver.fetch_source, args=(root,), daemon=True)
    fetch.start()
    assert not asked.wait(0.2)
    driver.SOURCE_WANTED.set()
    fetch.join(10)
    assert (root / "VERSION").exists()


def test_the_step_names_the_source_only_where_it_is_the_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another flow's file tools read its own repository."""
    monkeypatch.setenv("PRELOOP_CONVERSATION_SOURCE", "1")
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
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Every rule set begins with a denial, and no tool that writes is there."""
    archive = tmp_path / "preloop-source.tar.gz"
    monkeypatch.setattr(agent_source, "ARCHIVE", archive)
    without = _config(True)
    assert "read" not in without["permission"] and "plugin" not in without
    archive.touch()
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
    driver.unpack_source(io.BytesIO(_archive(FILES)), root)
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
    [answer] = _hook(root, [{"tool": "grep", "args": {"pattern": "x"}}])
    assert "not available in this workspace" in answer["error"]
    assert "Do not conclude" in answer["error"]
