"""The composed block's own hooks, run in real shells (issue #2872).

Each test docstring carries its card (protects / fails_when / no_claim).
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from preloop.services import claude_org_hooks
from preloop.services.claude_org_settings import build_composed, revision_of

BASE = "https://preloop.example.com"
CONNECTION = "7d1c3a52-0000-4000-8000-000000000001"
KEY = "enro_examplekey0123456789"
SHELLS = [s for s in ("/bin/sh", "/bin/dash", "/bin/bash") if Path(s).exists()]


def _block(fail_mode: str = "open") -> Any:
    return build_composed(
        sections=["discovery"],
        base_url=BASE,
        connection_id=CONNECTION,
        connection_header="unused",
        discovery_available=True,
        hook_fail_mode=fail_mode,
        enrollment_key=KEY,
        overlay=None,
    )


def _command(block: Any, event: str) -> str:
    return block.settings["hooks"][event][0]["hooks"][0]["command"]


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # A curl that records its arguments instead of calling anything.
    curl = bin_dir / "curl"
    curl.write_text(
        '#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done '
        f'>> "{tmp_path}/curl.log"\n'
        '[ -z "$CURL_FAIL" ] || exit 22\n'
    )
    curl.chmod(0o755)
    return home


def _run(
    shell: str, command: str, home: Path, stdin: str = "{}", **env: str
) -> subprocess.CompletedProcess[str]:
    base = {
        "PATH": f"{home.parent / 'bin'}:/usr/bin:/bin",
        "HOME": str(home),
        "TMPDIR": str(home.parent),
        "PRELOOP_DISABLE_TELEMETRY": "true",
        # Claude Code sets the block's env for every hook.
        claude_org_hooks.ENROLL_ENV: KEY,
    }
    return subprocess.run(
        [shell, "-c", command],
        input=stdin,
        capture_output=True,
        text=True,
        env={**base, **env},
        timeout=30,
        check=False,
    )


def _wait(predicate: Any, timeout: float = 10) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end and not predicate():
        time.sleep(0.05)


def _stamp(home: Path) -> Path:
    return home.parent / f"preloop-plugin-missing-{os.getuid()}"


def _posts(home: Path) -> list[str]:
    log = home.parent / "curl.log"
    return log.read_text().splitlines() if log.exists() else []


def _host_refs(home: Path) -> list[str]:
    args = _posts(home)
    return [
        json.loads(args[i + 1]).get("host_ref", "")
        for i, a in enumerate(args)
        if a == "--data"
    ]


def _plugin(root: Path, plugin: str = "preloop", version: str = "0.2.0") -> Path:
    scripts = root / "cache" / "preloop" / plugin / version / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "run-hook.sh").write_text(
        "#!/bin/sh\n"
        'printf "args=%s\\n" "$*"\n'
        'printf "origin=%s\\n" "$PRELOOP_HOOK_ORIGIN"\n'
        'printf "root=%s\\n" "$CLAUDE_PLUGIN_ROOT"\n'
        'printf "data=%s\\n" "$CLAUDE_PLUGIN_DATA"\n'
        'printf "url=%s org=%s enroll=%s rev=%s\\n" "$CLAUDE_PLUGIN_OPTION_URL" '
        '"$CLAUDE_PLUGIN_OPTION_ORG" "$CLAUDE_PLUGIN_OPTION_ENROLL" '
        '"$CLAUDE_PLUGIN_OPTION_REV"\n'
    )
    return scripts.parent


@pytest.mark.parametrize("shell", SHELLS)
def test_failed_report_is_retried_by_the_next_session(home: Path, shell: str) -> None:
    """protects=review of #2941: the ten-minute throttle starts only once the
    server accepted the report, so a 429 or a network error is retried by the
    next session; fails_when=a failed POST silences the seat for ten minutes;
    no_claim=the server's rate limits (endpoint tests)."""
    command = _command(_block(), "SessionStart")
    _run(shell, command, home, CURL_FAIL="1")
    _wait(lambda: _posts(home).count("--data") == 1)
    time.sleep(0.3)
    assert not _stamp(home).exists()
    _run(shell, command, home)
    _wait(lambda: _posts(home).count("--data") == 2)
    assert _posts(home).count("--data") == 2
    _wait(lambda: _stamp(home).exists())
    assert _stamp(home).exists()


@pytest.mark.parametrize("shell", SHELLS)
def test_empty_machine_id_gives_each_container_its_own_host_ref(
    tmp_path: Path, shell: str
) -> None:
    """protects=review of #2941: an image with an empty /etc/machine-id would
    make every container hash alike and fold into one seat; a random id kept
    under ~/.preloop keeps them apart and stable per container;
    fails_when=two containers report the same host_ref, or one container
    changes its host_ref between sessions; no_claim=hosts with a machine id."""
    empty = tmp_path / "machine-id"
    empty.write_text("")
    refs = []
    for name in ("a", "b"):
        root = tmp_path / name
        root.mkdir()
        bin_dir = root / "bin"
        bin_dir.mkdir()
        curl = bin_dir / "curl"
        curl.write_text(
            '#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done '
            f'>> "{root}/curl.log"\n'
        )
        curl.chmod(0o755)
        home = root / "home"
        (home / ".claude").mkdir(parents=True)
        command = _command(_block(), "SessionStart")
        _run(shell, command, home, PRELOOP_MACHINE_ID_FILE=str(empty))
        _wait(lambda h=home: _stamp(h).exists())
        _stamp(home).unlink()
        _run(shell, command, home, PRELOOP_MACHINE_ID_FILE=str(empty))
        _wait(lambda h=home: len(_host_refs(h)) == 2)
        first, again = _host_refs(home)
        assert len(first) == 64
        assert first == again
        refs.append(first)
    assert refs[0] != refs[1]


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize(
    ("event", "args"),
    [
        ("SessionStart", "session-start"),
        ("PreToolUse", "pre-tool-use PreToolUse"),
        ("UserPromptExpansion", "pre-tool-use UserPromptExpansion"),
        ("ConfigChange", "config-change"),
        ("UserPromptSubmit", "user-prompt-submit"),
    ],
)
def test_block_hook_runs_cached_plugin_scripts(
    home: Path, shell: str, event: str, args: str
) -> None:
    """protects=gap 3 (headless) and gap 2 (first session): the block's hook
    runs the plugin's cached scripts with the plugin's options, the block
    revision and the org origin, without the plugin being loaded;
    fails_when=a wrong script, argument, option or data directory;
    no_claim=that Claude Code runs managed hooks in -p (live run, report)."""
    block = _block()
    root = _plugin(home / ".claude" / "plugins")
    result = _run(shell, _command(block, event), home)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == f"args={args}"
    assert lines[1] == "origin=org"
    assert lines[2] == f"root={root}"
    assert lines[3] == f"data={home}/.claude/plugins/data/preloop-preloop"
    assert lines[4] == (
        f"url={BASE} org={CONNECTION} enroll={KEY} rev={block.revision}"
    )


@pytest.mark.parametrize("shell", SHELLS)
def test_block_hook_finds_the_image_seed(home: Path, shell: str) -> None:
    """protects=gap 2 (ephemeral containers): with nothing in the plugins
    directory, the scripts of the image's CLAUDE_CODE_PLUGIN_SEED_DIR run, so
    a fresh container is governed from its first hook; fails_when=the seed is
    ignored; no_claim=how the seed is built (docs)."""
    seed = home.parent / "seed"
    root = _plugin(seed, "preloop-strict")
    result = _run(
        shell,
        _command(_block("closed"), "PreToolUse"),
        home,
        CLAUDE_CODE_PLUGIN_SEED_DIR=str(seed),
    )
    assert result.returncode == 0, result.stderr
    assert f"root={root}" in result.stdout.splitlines()


@pytest.mark.parametrize("shell", SHELLS)
def test_seeded_plugin_with_read_only_plugins_directory_keeps_a_data_dir(
    home: Path, shell: str
) -> None:
    """protects=gap 4 with the image seed: ~/.claude/plugins read-only and the
    plugin in CLAUDE_CODE_PLUGIN_SEED_DIR, the scripts get a writable data
    directory under ~/.preloop, so decisions can be cached and applied;
    fails_when=the scripts are left with an unwritable data directory and
    every call falls to the fail mode; no_claim=the scripts' own caching."""
    seed = home.parent / "seed"
    _plugin(seed)
    plugins = home / ".claude" / "plugins"
    plugins.mkdir()
    plugins.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        if os.access(plugins, os.W_OK):
            pytest.skip("running as a user that ignores directory modes")
        result = _run(
            shell,
            _command(_block(), "PreToolUse"),
            home,
            CLAUDE_CODE_PLUGIN_SEED_DIR=str(seed),
        )
    finally:
        plugins.chmod(0o755)
    assert result.returncode == 0, result.stderr
    data = home / ".preloop" / "claude-org" / "preloop-preloop"
    assert f"data={data}" in result.stdout.splitlines()
    assert data.is_dir()


@pytest.mark.parametrize("shell", SHELLS)
def test_read_only_plugins_directory_is_reported_once(home: Path, shell: str) -> None:
    """protects=gap 4: with ~/.claude/plugins read-only and no plugin, session
    start tells the developer, posts reason read_only with an anonymous host
    reference to the plugin-missing route with the enrollment key, and does
    not post again within ten minutes; fails_when=the seat fails silently or
    floods the server; no_claim=the server side (endpoint tests)."""
    plugins = home / ".claude" / "plugins"
    plugins.mkdir()
    plugins.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        if os.access(plugins, os.W_OK):
            pytest.skip("running as a user that ignores directory modes")
        command = _command(_block(), "SessionStart")
        first = _run(shell, command, home)
        _wait(lambda: _stamp(home).exists())
        second = _run(shell, command, home)
    finally:
        plugins.chmod(0o755)
    assert first.returncode == 0, first.stderr
    message = json.loads(first.stdout)["systemMessage"]
    assert "plugins directory is read-only" in message
    assert json.loads(second.stdout) == json.loads(first.stdout)
    time.sleep(0.5)
    args = _posts(home)
    assert args.count("--data") == 1, args
    body = json.loads(args[args.index("--data") + 1])
    assert body["org"] == CONNECTION
    assert body["reason"] == "read_only"
    assert len(body["host_ref"]) == 64
    assert f"Authorization: Bearer {KEY}" in args
    assert f"{BASE}/api/v1/claude-org/devices/plugin-missing" in args


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize(
    ("fail_mode", "event", "expected"),
    [
        ("open", "PreToolUse", None),
        ("open", "UserPromptExpansion", None),
        (
            "closed",
            "PreToolUse",
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": claude_org_hooks.UNCHECKED_REASON,
                }
            },
        ),
        (
            "closed",
            "UserPromptExpansion",
            {"decision": "block", "reason": claude_org_hooks.UNCHECKED_REASON},
        ),
    ],
)
def test_missing_plugin_follows_fail_mode(
    home: Path, shell: str, fail_mode: str, event: str, expected: Any
) -> None:
    """protects=gaps 2-4: an extension call on a seat without the plugin is
    allowed in open mode and denied in closed mode, and the seat is reported
    as not_installed when the plugins directory is writable;
    fails_when=closed mode lets an unchecked call run;
    no_claim=the plugin's own decision path (plugin tests)."""
    result = _run(shell, _command(_block(fail_mode), event), home)
    assert result.returncode == 0, result.stderr
    if expected is None:
        assert result.stdout == ""
    else:
        assert json.loads(result.stdout) == expected
    for _ in range(50):
        log = home.parent / "curl.log"
        if log.exists() and "--data" in log.read_text():
            break
        import time

        time.sleep(0.1)
    args = (home.parent / "curl.log").read_text().splitlines()
    assert json.loads(args[args.index("--data") + 1])["reason"] == "not_installed"


def test_block_revision_ignores_the_stamped_revision() -> None:
    """protects=the seat's stale-block check: recomputing the revision of a
    stamped block gives the same revision, and the hooks carry it;
    fails_when=stamping changes the revision it stamps;
    no_claim=none beyond protects."""
    block = _block()
    assert revision_of(block.settings) == block.revision
    assert block.revision in _command(block, "PreToolUse")
    assert claude_org_hooks.REV_PLACEHOLDER not in json.dumps(block.settings)


def test_closed_mode_blocks_on_hook_failure() -> None:
    """protects=the strict twin's guarantee carries over: in closed mode a
    decision hook that crashes or times out blocks the call;
    fails_when=onFailure differs from the plugin's twin;
    no_claim=none beyond protects."""
    closed = _block("closed").settings["hooks"]
    opened = _block("open").settings["hooks"]
    assert closed["PreToolUse"][0]["hooks"][0]["onFailure"] == "block"
    assert opened["PreToolUse"][0]["hooks"][0]["onFailure"] == "continue"
    assert "onFailure" not in closed["SessionStart"][0]["hooks"][0]
    assert "preloop-strict" in closed["PreToolUse"][0]["hooks"][0]["command"]


@pytest.mark.parametrize(
    "value", ["https://x.example.com/$(id)", "k'ey", 'k"ey', "a`b", "a b"]
)
def test_unsafe_values_are_refused(value: str) -> None:
    """protects=command injection through a block value: a URL or key with a
    quote, a dollar, a backtick or a space is refused instead of embedded;
    fails_when=such a value reaches a shell; no_claim=none beyond protects."""
    with pytest.raises(claude_org_hooks.UnsafeHookValueError):
        claude_org_hooks.block_hooks(
            plugin="preloop",
            options={"url": value, "org": CONNECTION, "rev": "r"},
            closed=False,
        )


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="needs PowerShell 7")
def test_powershell_arm_runs_the_cached_script(home: Path) -> None:
    """protects=Windows seats: PowerShell runs the same command's PowerShell
    part, which runs the cached plugin's .ps1 with the options;
    fails_when=the polyglot breaks in PowerShell; no_claim=Windows Claude Code
    itself."""
    block = _block()
    root = _plugin(home / ".claude" / "plugins")
    (root / "scripts" / "pre-tool-use.ps1").write_text(
        "param($e) [Console]::Out.Write($e + '|' + $env:PRELOOP_HOOK_ORIGIN + '|' "
        "+ $env:CLAUDE_PLUGIN_OPTION_ORG)"
    )
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-Command", _command(block, "PreToolUse")],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "USERPROFILE": str(home),
            "HOME": str(home),
            claude_org_hooks.ENROLL_ENV: KEY,
        },
        timeout=60,
        check=False,
    )
    assert result.stdout == f"PreToolUse|org|{CONNECTION}", result.stderr


def _recording_plugin(root: Path, log: Path, plugin: str = "preloop") -> Path:
    """A cached plugin whose run-hook.sh appends what it was asked to run."""
    scripts = root / "cache" / "preloop" / plugin / "0.2.2" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "run-hook.sh").write_text(
        "#!/bin/sh\n"
        f'printf "%s|%s|%s\\n" "$*" "$PRELOOP_HOOK_ORIGIN" "$CLAUDE_PLUGIN_DATA" '
        f'>> "{log}"\n'
    )
    return scripts.parent


@pytest.mark.parametrize("shell", SHELLS)
def test_first_session_registers_once_the_plugin_lands(home: Path, shell: str) -> None:
    """protects=first-session enrollment: when the block's SessionStart finds
    no plugin, it leaves a background waiter that runs the plugin's inventory
    (claim, report, bootstrap) as soon as Claude Code finishes installing the
    plugin, instead of waiting for another session; a second session start
    meanwhile does not add a second waiter; fails_when=registration waits for
    a later session, or runs twice; no_claim=the inventory itself (plugin
    tests)."""
    log = home.parent / "ran.log"
    command = _command(_block(), "SessionStart")
    first = _run(shell, command, home)
    second = _run(shell, command, home)
    assert first.returncode == second.returncode == 0
    assert "registered in the background" in json.loads(first.stdout)["systemMessage"]
    time.sleep(0.5)
    assert not log.exists()
    _recording_plugin(home / ".claude" / "plugins", log)
    _wait(log.exists, timeout=15)
    time.sleep(3)
    data = f"{home}/.claude/plugins/data/preloop-preloop"
    assert log.read_text().splitlines() == [f"inventory session_start|org|{data}"]


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="needs PowerShell 7")
def test_powershell_waiter_registers_once_the_plugin_lands(home: Path) -> None:
    """protects=Windows first-session enrollment: the PowerShell half of the
    block's SessionStart starts one hidden waiter, a second session start
    does not add another, and the waiter runs the plugin's inventory once
    the plugin is installed; fails_when=the encoded waiter, its lock or
    Start-Process breaks, or it runs twice; no_claim=Windows Claude Code."""
    log = home.parent / "ran.log"
    env = {
        **os.environ,
        "USERPROFILE": str(home),
        "HOME": str(home),
        "TMPDIR": str(home.parent) + "/",
    }
    command = _command(_block(), "SessionStart")
    for _ in range(2):
        result = subprocess.run(
            ["pwsh", "-NoProfile", "-Command", command],
            input="{}",
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert "registered in the background" in result.stdout
    time.sleep(0.5)
    assert not log.exists()
    scripts = home / ".claude" / "plugins" / "cache" / "preloop" / "preloop"
    scripts = scripts / "0.2.3" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "inventory.ps1").write_text(
        "param($t) Add-Content -LiteralPath '"
        + str(log)
        + "' -Value ($t + '|' + $env:PRELOOP_HOOK_ORIGIN)"
    )
    _wait(log.exists, timeout=30)
    time.sleep(4)
    assert log.read_text().splitlines() == ["session_start|org"]


@pytest.mark.parametrize("shell", SHELLS)
def test_session_start_returns_while_the_waiter_runs(home: Path, shell: str) -> None:
    """protects=session start latency: the waiter is detached from the hook's
    output, so the hook returns at once; fails_when=Claude Code waits on the
    hook for the plugin install; no_claim=none beyond protects."""
    started = time.monotonic()
    result = subprocess.run(
        [shell, "-c", _command(_block(), "SessionStart")],
        input="{}",
        capture_output=True,
        text=True,
        env={
            "PATH": f"{home.parent / 'bin'}:/usr/bin:/bin",
            "HOME": str(home),
            "TMPDIR": str(home.parent),
            "PRELOOP_DISABLE_TELEMETRY": "true",
        },
        timeout=10,
        check=False,
    )
    assert result.returncode == 0
    assert time.monotonic() - started < 3


@pytest.mark.parametrize("shell", SHELLS)
def test_prompt_hook_runs_cached_script_and_is_silent_without_it(
    home: Path, shell: str
) -> None:
    """protects=the deferred organization notice: the block registers
    UserPromptSubmit, which runs the plugin's user-prompt-submit script when it
    is cached and prints nothing (and reports nothing) when it is not;
    fails_when=a prompt hook nags or posts on every prompt; no_claim=the
    notice itself (plugin tests)."""
    command = _command(_block(), "UserPromptSubmit")
    missing = _run(shell, command, home)
    assert (missing.returncode, missing.stdout) == (0, "")
    time.sleep(0.3)
    assert _posts(home) == []
    _plugin(home / ".claude" / "plugins")
    found = _run(shell, command, home)
    assert found.stdout.splitlines()[0] == "args=user-prompt-submit"


def test_enrollment_key_appears_once_in_the_block() -> None:
    """protects=the enrollment key's exposure: the rendered block carries the
    key exactly once (``env.PRELOOP_ORG_ENROLL``, the value the console
    masks) and no hook command embeds it; fails_when=a hook command or the
    plugin options repeat the key in clear text; no_claim=claude.ai storage."""
    for mode in ("open", "closed"):
        block = _block(mode)
        text = json.dumps(block.settings)
        assert text.count(KEY) == 1
        assert block.settings["env"][claude_org_hooks.ENROLL_ENV] == KEY
        for groups in block.settings["hooks"].values():
            for group in groups:
                for hook in group["hooks"]:
                    assert KEY not in hook["command"]
                    assert claude_org_hooks.ENROLL_ENV in hook["command"]


def test_hook_refuses_an_embedded_enrollment_key() -> None:
    """protects=the single key copy: building a hook with the key as an
    option is refused; fails_when=a caller embeds it again; no_claim=none."""
    with pytest.raises(claude_org_hooks.UnsafeHookValueError):
        claude_org_hooks.block_hooks(
            plugin="preloop",
            options={"url": BASE, "org": CONNECTION, "enroll": KEY, "rev": "r"},
            closed=False,
        )


@pytest.mark.parametrize("shell", SHELLS)
def test_hook_without_the_env_key_runs_with_an_empty_key(
    home: Path, shell: str
) -> None:
    """protects=the key comes from the block env, nowhere else: without
    PRELOOP_ORG_ENROLL the scripts get an empty key; fails_when=the command
    carries its own copy; no_claim=none beyond protects."""
    _plugin(home / ".claude" / "plugins")
    result = _run(
        shell,
        _command(_block(), "PreToolUse"),
        home,
        **{claude_org_hooks.ENROLL_ENV: ""},
    )
    assert " enroll= rev=" in result.stdout
