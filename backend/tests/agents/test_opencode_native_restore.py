"""Execute the generated OpenCode setup and restore with a local checkpoint."""

import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from preloop.agents.opencode import OpenCodeAgent
from preloop.agents.session_manifest import pack_session


@pytest.mark.parametrize(
    "case", ["empty", "inherited", "occupied", "dirs", "version", "token"]
)
def test_opencode_native_restore(tmp_path: Path, case: str) -> None:
    """Version probes must leave the dedicated session home untouched."""
    sid = "ses_ab12cd34"
    version = "1.18.29"
    context = {
        "prompt": "repair",
        "execution_id": "exec",
        "flow_name": "fixture",
        "opencode_model": "fixture",
        "trigger_event_data": {
            "_session_thread_id": "thread",
            "_resume": {
                "cli_session": {"agent_type": "opencode", "session_id": sid},
            },
        },
    }
    script = OpenCodeAgent({})._build_opencode_script(context)
    setup = script.split("# Install OpenCode CLI", 1)[1].split(
        "# Write OpenCode configuration", 1
    )[0]
    data = tmp_path / "preloop-harness-data"
    home = data / "opencode"
    if case in {"occupied", "dirs"}:
        (home / "log").mkdir(parents=True)
        (home / "repos").mkdir()
    if case == "occupied":
        (home / "log/private").write_text("preserve")
    npm = tmp_path / "npm"
    npm.write_text("#!/bin/sh\nexit 1\n")
    npm.chmod(0o700)
    cli = tmp_path / "opencode"
    cli.write_text(
        """#!/bin/sh
set -eu
test "$1" = --version
root="${XDG_DATA_HOME:-$HOME/.local/share}/opencode"
mkdir -p "$root/log" "$root/repos"
echo 1.18.29
"""
    )
    cli.chmod(0o700)
    record = f"session/{sid}.json"
    content = b'{"id":"ses_ab12cd34"}'
    archive = tmp_path / "checkpoint"
    archive.write_bytes(
        pack_session(
            {record: content},
            harness="opencode",
            harness_version="1.2.6" if case == "version" else version,
            session_id=sid,
            thread_id="thread",
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    env = {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "PRELOOP_DISABLE_TELEMETRY": "true",
        "PRELOOP_CHECKPOINT_URL": archive.as_uri(),
    }
    if case == "inherited":
        env["XDG_DATA_HOME"] = str(data)
    if case != "token":
        env["PRELOOP_NATIVE_SESSION_GET_TOKEN"] = "fixture"
    result = subprocess.run(
        ["bash", "-e"],
        input=setup.replace("/tmp/", f"{tmp_path}/")
        + '\ntest "$PRELOOP_CLI_SESSION_RESTORED" = 1\n'
        + 'echo "restored $XDG_DATA_HOME"\n',
        env=env,
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert "cold_handoff" not in result.stdout
    if case in {"empty", "inherited"}:
        assert result.returncode == 0, result.stdout + result.stderr
        assert '"mode": "native_resume"' in result.stdout
        assert f"restored {data}" in result.stdout
        assert (home / record).read_bytes() == content
        assert list(home.iterdir()) == [home / "session"]
    else:
        assert result.returncode == 1
        assert '"mode": "resume_failed"' in result.stdout
        assert "restored " not in result.stdout
        if case in {"occupied", "dirs"}:
            assert '"reason": "SessionHomeNotEmptyError"' in result.stdout
            assert set(home.iterdir()) == {home / "log", home / "repos"}
            if case == "occupied":
                assert (home / "log/private").read_text() == "preserve"
        else:
            assert not home.exists()
