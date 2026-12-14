"""Regression tests for the disposable journey launcher, without a real stack."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SUITE = Path(__file__).resolve().parents[1] / "governed_tools"


def test_feature_expectations(monkeypatch: pytest.MonkeyPatch) -> None:
    """Compatibility mode skips absent features, strict mode fails."""
    monkeypatch.syspath_prepend(str(SUITE))
    from journey_requirements import missing_feature

    monkeypatch.delenv("JOURNEY_STRICT", raising=False)
    with pytest.raises(pytest.skip.Exception, match="missing route"):
        missing_feature("missing route")
    monkeypatch.setenv("JOURNEY_STRICT", "1")
    with pytest.raises(pytest.fail.Exception, match="missing route"):
        missing_feature("missing route")


@pytest.fixture
def launcher(tmp_path: Path) -> Path:
    """Exercise the actual shell trap with inert commands in an isolated tree."""
    target = tmp_path / "scripts/e2e-rig/governed_tools/run.sh"
    target.parent.mkdir(parents=True)
    shutil.copy(SUITE / "run.sh", target)
    programs = {
        "docker": 'cat >/dev/null; if [[ " $* " == *" down "* ]]; then exit "$DOWN"; fi',
        "curl": "exit 0",
        "openssl": "echo sample",
        ".venv/bin/python": "cat >/dev/null",
        ".venv/bin/pytest": 'exit "$TESTS"',
        "frontend/node_modules/.bin/vite": "exec sleep 10",
    }
    for name, body in programs.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)
    return target


def invoke(launcher: Path, **options: str) -> subprocess.CompletedProcess[str]:
    """Never use the developer's Docker installation or external settings."""
    root = launcher.parents[3]
    return subprocess.run(
        [str(launcher)],
        env={
            "PATH": f"{root}:{os.defpath}",
            "TMPDIR": str(root),
            "JOURNEY_IMAGE": "example",
            "PRELOOP_DISABLE_TELEMETRY": "true",
            "TESTS": "0",
            "DOWN": "0",
            **options,
        },
        capture_output=True,
        text=True,
        timeout=15,
    )


@pytest.mark.parametrize(
    "tests,down,code", [(0, 0, 0), (0, 1, 1), (5, 0, 5), (5, 1, 5)]
)
def test_exit_status(launcher: Path, tests: int, down: int, code: int) -> None:
    """A failed teardown cannot turn a green run into a false success."""
    assert invoke(launcher, TESTS=str(tests), DOWN=str(down)).returncode == code


@pytest.mark.parametrize(
    "missing", ["JOURNEY_RESTART", "JOURNEY_CHAT", "JOURNEY_CHAT_CA"]
)
def test_external_requirements(launcher: Path, missing: str) -> None:
    """Name the missing setting before starting any external test."""
    options = dict(
        JOURNEY_URL="https://example.com",
        JOURNEY_RESTART="/example/restart",
        JOURNEY_CHAT="https://chat.example.com",
        JOURNEY_CHAT_CA="/example/ca.pem",
    )
    del options[missing]
    result = invoke(launcher, **options)
    assert result.returncode == 2 and missing in result.stderr
