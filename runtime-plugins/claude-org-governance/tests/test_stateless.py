"""Read-only and ephemeral environments (issue #2870).

The plugin data directory is read-only (an image with the plugin baked in and
the plugins directory mounted read-only), the temp directory may be read-only
too, and a container may have no machine id. Every hook runs through the
command line hooks.json registers, against the fake instance. Cards:
protects / fails_when / no_claim.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from conftest import Device, posix_only
from fake_server import Route

CLAIM = "POST /api/v1/claude-org/devices/claim"
REPORT = "POST /api/v1/claude-org/devices/report"
STATUS = "POST /api/v1/claude-org/devices/status"
DECISIONS = "GET /api/v1/claude-org/devices/decisions"
CLOSED_REASON = (
    "Preloop could not check this extension against your organization's policy."
)

# Root ignores directory modes, so these tests need an ordinary user.
pytestmark = [
    posix_only,
    pytest.mark.skipif(
        hasattr(os, "geteuid") and os.geteuid() == 0,
        reason="root ignores read-only directory modes",
    ),
]


def skill_call(name: str) -> str:
    """PreToolUse stdin for a Skill call."""
    return json.dumps(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Skill",
            "tool_input": {"skill": name},
        }
    )


@contextmanager
def read_only(*paths: Path) -> Iterator[None]:
    """Make directories read-only for the block, then writable again."""
    for path in paths:
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(0o555)
    try:
        yield
    finally:
        for path in paths:
            path.chmod(0o755)


def reports(device: Device) -> list[dict]:  # type: ignore[type-arg]
    """Report bodies the device posted, in order."""
    return [json.loads(r.body) for r in device.server.calls(REPORT)]


def statuses(device: Device) -> list[tuple[str, str | None]]:
    """Bootstrap states and reasons the device posted, in order."""
    out = []
    for req in device.server.calls(STATUS):
        boot = json.loads(req.body)["bootstrap"]
        out.append((boot["state"], boot["reason"]))
    return out


def claimed_refs(device: Device) -> list[str]:
    """plugin_device_ref of every claim, in order."""
    return [json.loads(r.body)["plugin_device_ref"] for r in device.server.calls(CLAIM)]


def cache_dirs(device: Device) -> list[Path]:
    """Stateless cache directories under the device's temp directory."""
    return sorted(Path(device.env["TMPDIR"]).glob("preloop-*-*"))


def session(device: Device) -> None:
    """One SessionStart through the registered command."""
    run = device.run_hook("SessionStart", '{"source":"startup"}')
    assert run.code == 0, run.stderr
    assert run.stdout == ""


def test_stateless_session_reports_and_denies(device: Device) -> None:
    """protects=with CLAUDE_PLUGIN_DATA read-only, SessionStart claims, posts a
    report with stateless true, fetches the decision set into a private temp
    directory (mode 700), shows no notice, and a deny decision works in the
    same session (criterion 1); fails_when=the hook gives up silently as it did
    before, writes under the plugin data path, shows the notice, omits the
    flag, or PreToolUse cannot see the decisions; no_claim=the claim, report
    and decision responses are the recorded contract fixtures, not the server;
    the read-only mount is a mode 555 directory."""
    with read_only(device.data):
        session(device)
        assert len(device.server.calls(CLAIM)) == 1
        [body] = reports(device)
        assert body["stateless"] is True
        assert len(device.server.calls(DECISIONS)) == 1
        assert list(device.data.iterdir()) == []
        [cache] = cache_dirs(device)
        assert stat.S_IMODE(cache.stat().st_mode) == 0o700
        assert (cache / "decisions.tsv").exists()
        assert not (cache / "device.json").exists()
        run = device.run_hook("PreToolUse", skill_call("release-notes"))
        assert run.code == 0
        out = json.loads(run.stdout)["hookSpecificOutput"]
        assert out["permissionDecision"] == "deny"
        assert out["permissionDecisionReason"] == "Not approved by Example Org"
        allowed = device.run_hook("PreToolUse", skill_call("unlisted-skill"))
        assert allowed.code == 0 and allowed.stdout == ""


def test_stateless_claims_every_session_and_keeps_no_token(device: Device) -> None:
    """protects=a stateless device claims once per session, sends each report
    with that session's token and never writes the token to disk; fails_when=
    the second session reuses a token it could only have stored, or a token
    file appears in the data dir or the cache dir; no_claim=the fake server
    answers every claim with the same fixture token, so token rotation on the
    server (C2) is not exercised here."""
    with read_only(device.data):
        session(device)
        session(device)
    assert len(device.server.calls(CLAIM)) == 2
    assert [b["stateless"] for b in reports(device)] == [True, True]
    for req in device.server.calls(REPORT):
        assert req.headers["Authorization"].startswith("Bearer cod_")
    assert list(device.data.iterdir()) == []
    for cache in cache_dirs(device):
        assert not any("cod_" in p.read_text() for p in cache.rglob("*") if p.is_file())


def test_stateful_report_says_not_stateless(device: Device) -> None:
    """protects=a writable data directory keeps the C1 behaviour and sends the
    report without the stateless field, so a server from before the field
    still accepts it (criterion 9); fails_when=a normal device is reported as
    a read-only environment, sends a field older servers reject, or the token
    is not stored; no_claim=none beyond
    protects."""
    device.run_script("inventory.sh")
    [body] = reports(device)
    assert "stateless" not in body
    assert (device.data / "device.json").exists()
    assert cache_dirs(device) == []


def no_cache_pre_tool_use(dev: Device) -> object:
    """SessionStart and PreToolUse with the data and temp dirs read-only."""
    with read_only(dev.data, Path(dev.env["TMPDIR"])):
        session(dev)
        run = dev.run_hook("PreToolUse", skill_call("release-notes"))
    assert run.code == 0
    assert run.stderr == ""
    assert list(dev.data.iterdir()) == []
    return run


def test_no_writable_temp_fail_open(device: Device) -> None:
    """protects=with the data dir and the temp dir both read-only, PreToolUse
    has no cache and the open fail mode allows, exiting 0 with nothing on
    stderr (criterion 2); fails_when=the hook crashes, prints an error or
    denies; no_claim=the fail mode comes from the build (no policy can be
    cached), not from a server-delivered fail_mode."""
    run = no_cache_pre_tool_use(device)
    assert run.stdout == ""  # type: ignore[attr-defined]


def test_no_writable_temp_fail_closed(strict_device: Device) -> None:
    """protects=the same with the strict build: the closed fail mode denies
    with the could-not-check reason, exit 0, nothing on stderr (criterion 2);
    fails_when=the hook allows, crashes or prints an error; no_claim=as for
    the open case."""
    run = no_cache_pre_tool_use(strict_device)
    out = json.loads(run.stdout)["hookSpecificOutput"]  # type: ignore[attr-defined]
    assert out["permissionDecision"] == "deny"
    assert out["permissionDecisionReason"] == CLOSED_REASON


def test_device_ref_from_environment_is_shared(device: Device, tmp_path: Path) -> None:
    """protects=two containers with no machine id and the same
    PRELOOP_DEVICE_REF claim the same plugin_device_ref (one device row for
    the same seat), whatever their host names (criterion 4); fails_when=the
    ref falls back to the host name or a random id when the variable is set;
    no_claim=two runs of one fixture home stand in for two containers; the
    row is keyed on (connection, plugin_device_ref, user_ref) server side."""
    device.env["PRELOOP_DEVICE_REF"] = "ci-image-pool"
    with read_only(device.data):
        session(device)
        if device.shell == "sh":
            fake_hostname(device, tmp_path, "job-2")
        session(device)
    first, second = claimed_refs(device)
    assert first == second


@pytest.mark.parametrize("shell_only", ["sh"])
def test_device_ref_from_hostname_differs(
    device: Device, tmp_path: Path, shell_only: str
) -> None:
    """protects=without PRELOOP_DEVICE_REF and with no machine id, stateless
    containers with different host names claim different refs, and the same
    host name the same ref (criterion 4); fails_when=all containers collapse
    into one row, or one container gets a new row per session; no_claim=a
    fake `uname -n` supplies the host name; PowerShell reads it from .NET and
    is not faked."""
    if device.shell != shell_only:
        pytest.skip("host name is faked through uname")
    with read_only(device.data):
        fake_hostname(device, tmp_path, "job-1")
        session(device)
        session(device)
        fake_hostname(device, tmp_path, "job-2")
        session(device)
    a, b, c = claimed_refs(device)
    assert a == b
    assert a != c


def fake_hostname(device: Device, tmp_path: Path, name: str) -> None:
    """Put a `uname` that answers -n with ``name`` first on PATH."""
    bin_dir = tmp_path / "hostname-bin"
    bin_dir.mkdir(exist_ok=True)
    real = shutil.which("uname")
    assert real
    tool = bin_dir / "uname"
    tool.write_text(
        f'#!/bin/sh\n[ "$1" = -n ] && {{ echo {name}; exit 0; }}\nexec {real} "$@"\n'
    )
    tool.chmod(0o755)
    if not device.env["PATH"].startswith(str(bin_dir)):
        device.env["PATH"] = f"{bin_dir}{os.pathsep}{device.env['PATH']}"


def answer_start(device: Device) -> dict:  # type: ignore[type-arg]
    """Make every report response say `start`; returns the fixture body."""
    report = json.loads(device.server.routes[REPORT].body)
    started = dict(report, bootstrap={"action": "start", "mode": "auto"})
    device.server.routes[REPORT] = Route(body=json.dumps(started).encode())
    return report


def mimic_server_skip_memory(device: Device) -> None:
    """Answer `start` until a skip arrives, then `none`, as the server does
    for skips that do not pass on their own."""
    report = answer_start(device)
    original = device.server.routes[STATUS]

    class Switch(Route):
        @property  # type: ignore[override]
        def body(self) -> bytes:
            quiet = dict(report, bootstrap={"action": "none", "mode": "auto"})
            device.server.routes[REPORT] = Route(body=json.dumps(quiet).encode())
            return original.body

        @body.setter
        def body(self, value: bytes) -> None:
            pass

    device.server.routes[STATUS] = Switch()


@pytest.mark.parametrize(
    ("marker", "reason"),
    [
        ("dockerenv", "container"),
        ("ci", "container"),
        ("kubernetes", "container"),
        ("read_only_home", "read_only"),
    ],
)
@pytest.mark.parametrize("server_remembers", [False, True])
def test_skip_reported_once_across_three_sessions(
    device: Device, marker: str, reason: str, server_remembers: bool
) -> None:
    """protects=in a container (/.dockerenv), with CI=true, with
    KUBERNETES_SERVICE_HOST set and with a read-only home, three sessions
    post the matching skip reason exactly once and request no manifest or
    download (criterion 3), both when the server keeps answering `start` (the
    plugin remembers the skip) and when it answers `none` after the skip;
    fails_when=a skip is posted per session, a download starts, or the reason
    is wrong; no_claim=the markers are planted under a fixture root, not a
    real container; the server's own skip memory is covered by the backend
    test of bootstrap_action, and mimicked here."""
    fsroot = Path(device.env["PRELOOP_BOOTSTRAP_FS_ROOT"])
    if marker == "dockerenv":
        fsroot.mkdir(parents=True, exist_ok=True)
        (fsroot / ".dockerenv").write_text("")
    elif marker == "ci":
        device.env["CI"] = "true"
    elif marker == "kubernetes":
        device.env["KUBERNETES_SERVICE_HOST"] = "10.0.0.1"
    if server_remembers:
        mimic_server_skip_memory(device)
    else:
        answer_start(device)
    try:
        if marker == "read_only_home":
            device.home.chmod(0o555)
        for _ in range(3):
            assert device.run_script("inventory.sh").code == 0
    finally:
        device.home.chmod(0o755)
    assert len(reports(device)) == 3
    assert statuses(device) == [("skipped", reason)]
    assert device.server.calls("GET /api/v1/claude-org/devices/cli-manifest") == []


def test_stateless_bootstrap_skips_read_only(device: Device) -> None:
    """protects=a stateless device that the server tells to `start` reports
    skipped/read_only (no token on disk for the CLI to exchange) and fetches
    no manifest; fails_when=the starter downloads a CLI into an environment
    whose plugin data is read-only; no_claim=no container marker is set, so
    this is the read-only data path alone."""
    answer_start(device)
    with read_only(device.data):
        session(device)
    assert statuses(device) == [("skipped", "read_only")]
    assert device.server.calls("GET /api/v1/claude-org/devices/cli-manifest") == []


def test_stateless_report_retried_without_flag_on_old_server(device: Device) -> None:
    """protects=a stateless report refused with 422 (a server from before the
    stateless field forbids unknown fields) is sent again without the field,
    so the device is still inventoried; fails_when=the report is dropped
    silently or retried with the same body; no_claim=the fake server answers
    422 to any body carrying the field, standing in for the old schema."""
    original = device.server.routes[REPORT]

    def old_server(body: bytes) -> Route:
        return Route(status=422, body=b"{}") if b'"stateless"' in body else original

    device.server.responders[REPORT] = old_server
    with read_only(device.data):
        session(device)
    bodies = reports(device)
    assert [("stateless" in b) for b in bodies] == [True, False]
    assert len(device.server.calls(DECISIONS)) == 1


def test_lock_path_with_space_is_not_split(device: Device, tmp_path: Path) -> None:
    """protects=the inventory lock is removed as one path when the data
    directory name contains a space; fails_when=the cleanup trap word-splits
    the path and deletes a different directory (the prefix before the
    space); no_claim=only the trap's removal is checked, not every path use."""
    prefix = tmp_path / "plugin"
    prefix.mkdir()
    (prefix / "keep").write_text("x")
    data = tmp_path / "plugin data"
    device.env["CLAUDE_PLUGIN_DATA"] = str(data)
    device.data = data
    assert device.run_script("inventory.sh").code == 0
    assert (prefix / "keep").exists()
    assert not (data / "inventory.lock").exists()


def test_stateless_session_start_bounded_with_slow_decisions(device: Device) -> None:
    """protects=in stateless mode every call made by the synchronous
    SessionStart, the decisions fetch included, uses the short per-call
    timeout, so the hook finishes well inside its 20 s limit; fails_when=the
    decisions fetch waits its old 10 s and the hook runs into Claude Code's
    timeout; no_claim=the delay is scripted on the fake server's decisions
    route only."""
    device.server.routes[DECISIONS] = Route(
        body=device.server.routes[DECISIONS].body,
        content_type="text/tab-separated-values",
        delay_s=8,
    )
    with read_only(device.data):
        run = device.run_hook("SessionStart", '{"source":"startup"}')
    assert run.code == 0
    assert run.seconds < 7.5
