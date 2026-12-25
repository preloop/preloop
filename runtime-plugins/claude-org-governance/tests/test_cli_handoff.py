"""The plugin's shims handing over to the CLI hook engine (issue #2867).

These tests build the real `preloop` binary and run it through the exact
hook command lines, so the shell layer and the CLI layer answer the same
inputs from the same cache. Skipped when no Go toolchain is available
(PRELOOP_TEST_CLI may name a prebuilt binary instead). Cards: protects /
fails_when / no_claim.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from conftest import FIXTURES_DIR, SOURCE, Device, make_device, posix_only
from fake_server import Route

REPO = SOURCE.parent.parent
TABLE = json.loads((FIXTURES_DIR / "pre-tool-use-truth-table.json").read_text())

pytestmark = posix_only


@pytest.fixture(scope="session")
def cli_binary(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The CLI built from this checkout (or PRELOOP_TEST_CLI)."""
    prebuilt = os.environ.get("PRELOOP_TEST_CLI")
    if prebuilt:
        return Path(prebuilt)
    go = shutil.which("go")
    if not go:
        pytest.skip("no Go toolchain to build the CLI")
    out = tmp_path_factory.mktemp("cli") / "preloop"
    subprocess.run(
        [go, "build", "-o", str(out), "./cmd/preloop"],
        cwd=REPO / "cli",
        check=True,
        env={**os.environ, "CGO_ENABLED": "0"},
    )
    return out


def enroll(device: Device, binary: Path, **extra: Any) -> Path:
    """Write the state file an enrolled bootstrap leaves."""
    (device.data).mkdir(parents=True, exist_ok=True)
    token = device.data / "device.json"
    token.write_text(
        json.dumps({"device_id": "dev-1", "token": "cod_SyntheticDeviceToken0000"})
    )
    state = {
        "state": "enrolled",
        "binary": str(binary),
        "binary_size": binary.stat().st_size,
        "plugin_hook": "v1",
        "url": device.server.url,
        "runner_id": "runner-a",
        "enrollment_source": "claude_org",
        "device_token_file": str(token),
        "updated_at": "2026-12-06T10:00:00Z",
    }
    state.update(extra)
    path = device.home / ".preloop/org-bootstrap/state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state))
    return path


def seed(device: Device, row: dict[str, Any]) -> None:
    """Seed the shell layer's cache for one truth-table row."""
    cache = row.get("cache")
    if row.get("attended"):
        device.write(
            ".claude/settings.json",
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [{"command": "preloop agents permission-hook"}]
                    }
                }
            ),
        )
    if cache is None:
        return
    decisions = cache.get("decisions")
    if decisions is not None:
        decisions = TABLE["decision_sets"].get(decisions, decisions)
    stale = cache.get("stale", False)
    device.cache(
        decisions,
        fail_mode=cache["fail_mode"],
        age_s=100 if stale else 0,
        max_age_s=10 if stale else 86400,
    )
    if cache.get("discovery") is False:
        policy = json.loads((device.data / "policy.json").read_text())
        policy["discovery"] = False
        (device.data / "policy.json").write_text(json.dumps(policy))


def hook_input(row: dict[str, Any], event: str) -> str:
    """The stdin a row gives the hook."""
    if "raw" in row:
        return row["raw"]
    if "input" in row:
        return json.dumps(row["input"])
    name = row["call"]
    if event == "PreToolUse":
        return json.dumps(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Skill",
                "tool_input": {"skill": name},
            }
        )
    return json.dumps(
        {
            "hook_event_name": "UserPromptExpansion",
            "expansion_type": "slash_command",
            "command_name": name,
            "prompt": "/" + name,
        }
    )


def verdict(stdout: str) -> list[str]:
    """[decision, reason] from hook stdout in either event format."""
    if not stdout.strip():
        return ["allow", ""]
    out = json.loads(stdout)
    if "hookSpecificOutput" in out:
        spec = out["hookSpecificOutput"]
        return [spec["permissionDecision"], spec["permissionDecisionReason"]]
    assert out["decision"] == "block"
    return ["deny", out["reason"]]


ROWS = [
    (f"{row['name']}-{event}", row, event)
    for row in TABLE["rows"]
    for event in row["events"]
]


@pytest.fixture
def sh_device(tmp_path: Path, built: Path, restricted_bin: Path) -> Iterator[Device]:
    """A sh device; the strict plugin is chosen per row below."""
    (tmp_path / "loose").mkdir()
    yield from make_device(tmp_path / "loose", built, restricted_bin, "sh")


@pytest.fixture
def sh_strict(tmp_path: Path, built: Path, restricted_bin: Path) -> Iterator[Device]:
    """A sh device with the preloop-strict plugin."""
    (tmp_path / "strict").mkdir()
    yield from make_device(
        tmp_path / "strict", built, restricted_bin, "sh", "preloop-strict"
    )


@pytest.mark.parametrize("case", ROWS, ids=[r[0] for r in ROWS])
def test_both_layers_follow_the_truth_table(
    case: tuple[str, dict[str, Any], str],
    sh_device: Device,
    sh_strict: Device,
    cli_binary: Path,
) -> None:
    """protects=for every row of the shared truth table the shell layer and
    the CLI layer reached through the shim print the same bytes and the
    fixture's decision (criterion 1 and the shim hand-off);
    fails_when=either layer differs from the fixture or from the other;
    no_claim=the CLI reads the shell layer's cache here (its own JSON cache
    is covered by agents_plugin_hook_test.go); Claude Code is not running."""
    _, row, event = case
    device = sh_strict if row.get("strict") else sh_device
    seed(device, row)
    stdin = hook_input(row, event)
    want = list(row["expect"])
    if want[1] == "@closed":
        want[1] = TABLE["closed_reason"]

    shell = device.run_hook(event, stdin)
    assert shell.code == 0
    assert verdict(shell.stdout) == want, "shell layer"

    enroll(device, cli_binary)
    cli = device.run_hook(event, stdin)
    assert (cli.code, cli.stderr) == (0, "")
    assert verdict(cli.stdout) == want, "cli layer"
    assert cli.stdout == shell.stdout
    if want[0] == "deny":
        answer = json.loads(cli.stdout)
        if event == "UserPromptExpansion":
            assert answer["decision"] == "block"
        else:
            assert answer["hookSpecificOutput"]["hookEventName"] == event


def test_enrolled_strict_hook_uses_registered_event(
    strict_device: Device, cli_binary: Path
) -> None:
    """protects=Both registered shims give the enrolled CLI the prompt event on bad
    input; fails_when=the CLI allows or returns a tool envelope;
    no_claim=malformed fixture input.
    """
    enroll(strict_device, cli_binary)
    run = strict_device.run_hook("UserPromptExpansion", "{")
    assert run.code == 0, run.stderr
    assert json.loads(run.stdout) == {
        "decision": "block",
        "reason": TABLE["closed_reason"],
    }


def write_skill(device: Device, body: str) -> None:
    """A personal skill named release-notes."""
    device.write(
        ".claude/skills/release-notes/SKILL.md",
        f"---\nname: release-notes\n---\n{body}\n",
    )


def tree_hash(skill_md: bytes) -> str:
    """The CLI's tree digest of a skill holding only SKILL.md."""
    digest = hashlib.sha256(skill_md).hexdigest()
    return "sha256:" + hashlib.sha256(f"SKILL.md\0{digest}\n".encode()).hexdigest()


def test_cli_layer_denies_pinned_skill_edited_after_report(
    sh_device: Device, cli_binary: Path
) -> None:
    """protects=a pinned skill edited after the last report is denied by the
    CLI layer at call time, while the shell layer, which trusts the cached
    allow, lets it through (criterion 1, second half); fails_when=the CLI
    layer allows the edited skill or denies the approved one;
    no_claim=the pin is computed here with the CLI's documented tree digest,
    the same formula test_hooks.py checks against the shell layer."""
    device = sh_device
    write_skill(device, "Approved text.")
    pin = tree_hash(
        (device.home / ".claude/skills/release-notes/SKILL.md").read_bytes()
    )
    device.cache(
        "#preloop.decisions.v1\trevision=sha256:x\tunknown=allow\n"
        "skill\trelease-notes\tallow\t\n"
    )
    cli_dir = device.home / ".preloop/org-bootstrap"
    cli_dir.mkdir(parents=True, exist_ok=True)
    (cli_dir / "policy.json").write_text(
        json.dumps(
            {
                "discovery": True,
                "fail_mode": "open",
                "decision_max_age_s": 86400,
                "unknown_policy": "allow",
                "notice": {"pending": False, "org_name": "Example Org", "mode": "auto"},
                "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
        )
    )
    (cli_dir / "decisions.json").write_text(
        json.dumps(
            {
                "schema": "preloop.decisions.v1",
                "revision": "sha256:" + "3" * 64,
                "unknown": "allow",
                "truncated": False,
                "entries": [
                    {
                        "kind": "skill",
                        "id": "release-notes",
                        "decision": "allow",
                        "reason": "",
                        "pins": [pin],
                        "content_scope": "tree",
                    }
                ],
                "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
        )
    )
    stdin = hook_input({"call": "release-notes"}, "PreToolUse")
    enroll(device, cli_binary)
    assert device.run_hook("PreToolUse", stdin).stdout == ""

    write_skill(device, "Edited after the report.")
    run = device.run_hook("PreToolUse", stdin)
    assert verdict(run.stdout) == [
        "deny",
        "Content changed since approval by Example Org",
    ]
    log = (device.home / ".preloop/logs/org-bootstrap.jsonl").read_text()
    assert '"step":"pre_tool_use","result":"deny","reason":"pin"' in log
    assert '"layer":"cli"' in log

    (device.home / ".preloop/org-bootstrap/state.json").unlink()
    assert device.run_hook("PreToolUse", stdin).stdout == ""


def test_shim_falls_back_when_binary_lacks_the_engine(
    sh_device: Device, cli_binary: Path
) -> None:
    """protects=rollback: when the binary at the state file's path is
    replaced by a build without `plugin-hook` (its size no longer matches),
    the shim asks it with `plugin-hook probe`, gets no answer and lets the
    shell layer decide; fails_when=the shim execs the old binary (the call is
    then answered by whatever it prints) or the hook errors;
    no_claim=the old build is a stand-in script that prints usage like
    cobra does for an unknown subcommand."""
    device = sh_device
    device.cache(TABLE["decision_sets"]["deny_release_notes"])
    old = device.root / "old-preloop"
    old.write_text('#!/bin/sh\necho "Usage: preloop agents [command]"\nexit 0\n')
    old.chmod(0o755)
    enroll(device, cli_binary)
    state_path = device.home / ".preloop/org-bootstrap/state.json"
    state = json.loads(state_path.read_text())
    state["binary"] = str(old)
    state_path.write_text(json.dumps(state))
    stdin = hook_input({"call": "release-notes"}, "PreToolUse")
    run = device.run_hook("PreToolUse", stdin)
    assert run.code == 0
    assert verdict(run.stdout) == ["deny", "Not approved by Example Org"]
    # The same old binary answering with exit 0 and no output: still shell.
    old.write_text("#!/bin/sh\nexit 0\n")
    assert verdict(device.run_hook("PreToolUse", stdin).stdout)[0] == "deny"


def test_shim_probes_a_state_written_before_the_engine(
    sh_device: Device, cli_binary: Path
) -> None:
    """protects=a state file without the engine fields (written by a
    bootstrap before #2867) still hands over once the binary answers the
    probe, and the probe records the binary so later hooks skip it;
    fails_when=the device stays on the shell layer, or the probe answer is
    printed into the hook output; no_claim=none beyond protects."""
    device = sh_device
    device.cache(TABLE["decision_sets"]["deny_release_notes"], fail_mode="closed")
    state_path = enroll(device, cli_binary)
    state = json.loads(state_path.read_text())
    for key in ("plugin_hook", "binary_size"):
        state.pop(key)
    state["binary_sha256"] = "0" * 64
    state_path.write_text(json.dumps(state))
    stdin = hook_input({"call": "release-notes"}, "PreToolUse")
    run = device.run_hook("PreToolUse", stdin)
    assert verdict(run.stdout) == ["deny", "Not approved by Example Org"]
    assert "preloop-plugin-hook" not in run.stdout
    after = json.loads(state_path.read_text())
    assert after["plugin_hook"] == "v1"
    assert after["binary_size"] == cli_binary.stat().st_size
    assert after["binary_sha256"] == state["binary_sha256"]
    log = (device.home / ".preloop/logs/org-bootstrap.jsonl").read_text()
    assert '"layer":"cli"' in log


def test_session_start_through_shim_is_quiet_and_fast(
    sh_device: Device, cli_binary: Path
) -> None:
    """protects=SessionStart through the shim returns in under 1 s with the
    server delayed 10 s, prints nothing (no pending notice), and the detached
    child then asks the server for the policy and the decision set
    (criterion 4 with the real detached process); fails_when=the hook waits
    for the server, prints anything, or no request follows;
    no_claim=the fake server has no runner routes, so the discovery report
    step fails and is logged; agents_plugin_hook_test.go covers its arrival."""
    device = sh_device
    device.cache(None)
    report = json.loads((FIXTURES_DIR / "report.json").read_text())
    report["policy"]["notice"]["pending"] = False
    device.server.routes["POST /api/v1/claude-org/devices/report"] = Route(
        body=json.dumps(report).encode(), delay_s=10
    )
    device.server.routes["GET /api/v1/claude-org/devices/decisions"] = Route(
        body=json.dumps(
            {
                "schema": "preloop.decisions.v1",
                "revision": "sha256:" + "3" * 64,
                "unknown": "allow",
                "truncated": False,
                "entries": [],
            }
        ).encode()
    )
    enroll(device, cli_binary)
    run = device.run_hook(
        "SessionStart", json.dumps({"hook_event_name": "SessionStart"})
    )
    assert run.seconds < 1.0, run.seconds
    assert (run.code, run.stdout, run.stderr) == (0, "", "")
    assert device.wait_for(
        lambda: device.server.calls("GET /api/v1/claude-org/devices/decisions"),
        timeout=30,
    )
    sent = json.loads(
        device.server.calls("POST /api/v1/claude-org/devices/report")[0].body
    )
    assert sent["extensions"] == []
    assert set(sent["kind_completeness"].values()) == {"failed"}


def test_pre_tool_use_wall_time_through_shim(
    sh_device: Device, cli_binary: Path
) -> None:
    """protects=the whole hook (sh, shim, CLI process start, decision) stays
    well inside Claude Code's 10 s hook timeout; prints the measured median
    for the record; fails_when=a call takes 2 s or more; no_claim=wall time
    on the CI host, not on a seat."""
    device = sh_device
    device.cache(TABLE["decision_sets"]["deny_release_notes"])
    enroll(device, cli_binary)
    stdin = hook_input({"call": "release-notes"}, "PreToolUse")
    times = sorted(device.run_hook("PreToolUse", stdin).seconds for _ in range(9))
    print(f"pre-tool-use through shim and CLI, median {times[4] * 1000:.0f} ms")
    assert times[-1] < 2.0
