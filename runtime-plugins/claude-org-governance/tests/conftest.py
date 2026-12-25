"""Harness for the organization plugin's hook tests.

Each test gets a fixture home, a plugin data directory, the plugin built as
the marketplace ships it, a fake Preloop instance and a PATH that holds only
the tools the plugin may use. A hook that calls anything else fails with
"not found", which the harness turns into a test failure.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from fake_server import FakePreloop  # noqa: E402

HERE = Path(__file__).parent
FIXTURES_DIR = HERE / "fixtures" / "contract"
SOURCE = HERE.parent

# The only binaries a hook may run on a device (issue #2863), plus `install`,
# `readlink`, `nohup` and the small coreutils the scripts use. `claude` is a
# fake that answers `auth status` and `--version`.
ALLOWED_TOOLS = (
    "sh awk basename cat chmod curl date dirname find grep head id install "
    "mkdir mktemp mv nohup od readlink rm sed sort stat tail tr uname wc"
).split()
SHA_TOOLS = ("shasum", "sha256sum")

FAKE_CLAUDE = """#!/bin/sh
case "$*" in
"auth status --json") printf '%s\\n' '{"loggedIn":true,"email":"jane.doe@example.com","orgId":"00000000-0000-4000-8000-000000000001"}' ;;
"--version") echo "2.1.337 (Claude Code)" ;;
*) exit 1 ;;
esac
"""


def available_shells() -> list[str]:
    """Shells to run every hook test in: sh, plus PowerShell when present.

    PRELOOP_TEST_SHELLS (comma separated) overrides; PRELOOP_PWSH names the
    PowerShell binary (default: pwsh, then powershell, on PATH).
    """
    chosen = os.environ.get("PRELOOP_TEST_SHELLS")
    if chosen:
        return [s.strip() for s in chosen.split(",") if s.strip()]
    shells = ["sh"]
    if pwsh_binary():
        shells.append("powershell")
    return shells


def pwsh_binary() -> str | None:
    """The PowerShell executable the tests use, if any."""
    return (
        os.environ.get("PRELOOP_PWSH")
        or shutil.which("pwsh")
        or shutil.which("powershell")
    )


ORG = "33333333-4444-4555-8666-777777777777"
ENROLL = "enro_FIXTUREenrollmentkey000000000000000000"


@pytest.fixture(scope="session")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the marketplace as CI publishes it."""
    out = tmp_path_factory.mktemp("marketplace")
    script = SOURCE / "build" / "build-marketplace.sh"
    subprocess.run(["sh", script.as_posix(), out.as_posix()], check=True)
    return out


WINDOWS = os.name == "nt"

# Tests whose fakes are sh scripts (the CLI binary, `claude`) or that check
# POSIX modes; on Windows hosts only the rest runs.
posix_only = pytest.mark.skipif(WINDOWS, reason="uses sh fakes or POSIX modes")


@pytest.fixture(scope="session")
def restricted_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Provide the fixture Claude executable and allowed shell tools."""
    bin_dir = tmp_path_factory.mktemp("bin")
    if WINDOWS:
        (bin_dir / "claude.cmd").write_text(
            '@echo off\nif "%1"=="--version" (echo 2.1.337 ^(Claude Code^) & exit /b)\n'
            'echo {"loggedIn":true,"email":"jane.doe@example.com",'
            '"orgId":"00000000-0000-4000-8000-000000000001"}\n'
        )
        return bin_dir
    for tool in ALLOWED_TOOLS:
        found = shutil.which(tool)
        assert found, f"test host lacks {tool}"
        (bin_dir / tool).symlink_to(found)
    sha = [t for t in SHA_TOOLS if shutil.which(t)]
    assert sha, "test host has no SHA-256 tool"
    for tool in sha:
        (bin_dir / tool).symlink_to(shutil.which(tool))  # type: ignore[arg-type]
    claude = bin_dir / "claude"
    claude.write_text(FAKE_CLAUDE)
    claude.chmod(0o755)
    return bin_dir


@dataclass
class Run:
    """Result of one hook run."""

    code: int
    stdout: str
    stderr: str
    seconds: float


@dataclass
class Device:
    """A fixture device: home, plugin data dir, options and a fake server."""

    root: Path
    home: Path
    data: Path
    plugin: Path
    bin_dir: Path
    server: FakePreloop
    shell: str = "sh"
    env: dict[str, str] = field(default_factory=dict)

    def hook_command(self, event: str) -> str:
        """The command line hooks.json registers for ``event``."""
        hooks = json.loads((self.plugin / "hooks" / "hooks.json").read_text())
        return hooks["hooks"][event][0]["hooks"][0]["command"]

    def run_hook(self, event: str, stdin: str = "", timeout: float = 30) -> Run:
        """Run the hook as Claude Code does: `sh -c <command>`, or the same
        command line in PowerShell where Git Bash is missing."""
        command = self.hook_command(event)
        if self.shell == "powershell":
            argv = [
                str(pwsh_binary()),
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                command,
            ]
        else:
            argv = ["sh", "-c", command]
        return self._run(argv, stdin, timeout)

    def run_script(self, name: str, *args: str, timeout: float = 120) -> Run:
        """Run one script directly (background jobs, in the foreground)."""
        if self.shell == "powershell":
            script = self.plugin / "scripts" / name.replace(".sh", ".ps1")
            argv = [
                str(pwsh_binary()),
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
                *args,
            ]
        else:
            argv = ["sh", str(self.plugin / "scripts" / name), *args]
        return self._run(argv, "", timeout)

    def popen_script(self, name: str, *args: str) -> subprocess.Popen[bytes]:
        """Start one script without waiting (lock tests)."""
        if self.shell == "powershell":
            script = self.plugin / "scripts" / name.replace(".sh", ".ps1")
            argv = [
                str(pwsh_binary()),
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
                *args,
            ]
        else:
            argv = ["sh", str(self.plugin / "scripts" / name), *args]
        return subprocess.Popen(argv, env=self.env)

    def _run(self, argv: list[str], stdin: str, timeout: float) -> Run:
        started = time.monotonic()
        proc = subprocess.run(
            argv,
            input=stdin,
            capture_output=True,
            text=True,
            env=self.env,
            timeout=timeout,
            cwd=self.root,
        )
        run = Run(proc.returncode, proc.stdout, proc.stderr, time.monotonic() - started)
        assert "not found" not in run.stderr, run.stderr
        assert "is not recognized" not in run.stderr, run.stderr
        return run

    def write(self, rel: str, content: str) -> Path:
        """Write a file under the fixture home."""
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def cache(
        self,
        decisions: str | None,
        fail_mode: str = "open",
        age_s: int = 0,
        max_age_s: int = 86400,
    ) -> None:
        """Seed policy.json and decisions.tsv as a past report left them."""
        self.data.mkdir(parents=True, exist_ok=True)
        policy = {
            "discovery": True,
            "fail_mode": fail_mode,
            "decision_max_age_s": max_age_s,
            "unknown_policy": "allow",
            "revision": "sha256:" + "1" * 64,
            "decisions_at": int(time.time()) - age_s,
        }
        (self.data / "policy.json").write_text(json.dumps(policy))
        if decisions is not None:
            (self.data / "decisions.tsv").write_text(decisions)

    def wait_for(self, predicate, timeout: float = 20) -> bool:  # type: ignore[no-untyped-def]
        """Poll ``predicate`` until it is true or ``timeout`` passes."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if predicate():
                return True
            time.sleep(0.1)
        return False


def make_device(
    tmp_path: Path,
    built: Path,
    restricted_bin: Path,
    shell: str,
    plugin: str = "preloop",
) -> Iterator[Device]:
    """Create a device with its own fake server."""
    server = FakePreloop()
    server.defaults()
    server.start()
    home = tmp_path / "home"
    home.mkdir()
    data = tmp_path / "plugin-data"
    project = tmp_path / "project"
    project.mkdir()
    device = Device(
        root=tmp_path,
        home=home,
        data=data,
        plugin=built / "plugins" / plugin,
        bin_dir=restricted_bin,
        server=server,
        shell=shell,
    )
    device.env = {
        "PATH": (
            f"{restricted_bin}{os.pathsep}{os.environ['PATH']}"
            if WINDOWS
            else str(restricted_bin)
        ),
        "SystemRoot": os.environ.get("SystemRoot", ""),
        "HOME": str(home),
        "TMPDIR": str(tmp_path),
        "CLAUDE_PLUGIN_ROOT": str(device.plugin),
        "CLAUDE_PLUGIN_DATA": str(data),
        "CLAUDE_PROJECT_DIR": str(project),
        "CLAUDE_CODE_SESSION_ID": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
        "CLAUDE_PLUGIN_OPTION_URL": server.url,
        "CLAUDE_PLUGIN_OPTION_ORG": ORG,
        "CLAUDE_PLUGIN_OPTION_ENROLL": ENROLL,
        "CLAUDE_PLUGIN_OPTION_REV": "sha256:" + "2" * 64,
        "PRELOOP_DISABLE_TELEMETRY": "true",
        "LC_ALL": "C",
    }
    if WINDOWS:
        device.env.update(
            USERPROFILE=str(home),
            LOCALAPPDATA=str(tmp_path / "local"),
            TEMP=str(tmp_path),
            TMP=str(tmp_path),
            **{
                name: os.environ[name]
                for name in ("COMSPEC", "PATHEXT", "WINDIR", "PROCESSOR_ARCHITECTURE")
            },
        )
    if shell == "powershell":
        # PowerShell keeps its own module cache under XDG dirs (Windows:
        # LOCALAPPDATA); keep the runtime's files out of the fixture home.
        xdg = tmp_path / "pwsh-runtime"
        xdg.mkdir()
        device.env["TMPDIR"] = str(xdg)
        for var in ("XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME"):
            device.env[var] = str(xdg / var.lower())
    # Fixture homes are not containers or CI, whatever the test host is.
    device.env["PRELOOP_BOOTSTRAP_FS_ROOT"] = str(tmp_path / "fsroot")
    try:
        yield device
    finally:
        server.stop()


@pytest.fixture(params=available_shells())
def device(
    request: pytest.FixtureRequest, tmp_path: Path, built: Path, restricted_bin: Path
) -> Iterator[Device]:
    """A device with the fail-open plugin, once per shell."""
    yield from make_device(tmp_path, built, restricted_bin, request.param)


@pytest.fixture(params=available_shells())
def strict_device(
    request: pytest.FixtureRequest, tmp_path: Path, built: Path, restricted_bin: Path
) -> Iterator[Device]:
    """A device with the preloop-strict plugin, once per shell."""
    yield from make_device(
        tmp_path, built, restricted_bin, request.param, "preloop-strict"
    )


@pytest.fixture(autouse=True)
def _no_telemetry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRELOOP_DISABLE_TELEMETRY", "true")
