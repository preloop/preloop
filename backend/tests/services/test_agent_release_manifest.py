"""The agent release fixture names real tests and fails when one is absent."""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.services import agent_release_fixture as gate

ROOT = Path(__file__).resolve().parents[3]


def _tests(path: str) -> set[str]:
    """Return the top-level test functions defined in a suite."""
    tree = ast.parse((ROOT / path).read_text())
    return {
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and node.name.startswith("test")
    }


def _command() -> str:
    """Return the documented release fixture section of TESTING.md."""
    text = (ROOT / "TESTING.md").read_text()
    match = re.search(r"### Preloop agent release fixture\n(.*?)\n### ", text, re.S)
    assert match, "TESTING.md lost the release fixture section"
    return match.group(1)


def test_every_required_case_names_existing_tests() -> None:
    """A renamed or deleted test cannot leave a case silently uncovered."""
    assert gate.REQUIRED and all(gate.REQUIRED.values())
    for name, cases in gate.REQUIRED.items():
        for path, test in cases:
            assert path in gate.BACKEND_SUITES, (name, path)
            assert test in _tests(path), f"{name}: {path}::{test} not found"
    for path in gate.BROWSER_SUITES:
        assert (ROOT / path).is_file(), path


def test_documented_command_runs_every_suite_with_the_gate() -> None:
    """The release command loads the gate and every mapped suite."""
    section = _command()
    assert "-p tests.services.agent_release_fixture" in section
    assert "PRELOOP_DISABLE_TELEMETRY=true" in section
    for path in (*gate.BACKEND_SUITES, Path(__file__).relative_to(ROOT).as_posix()):
        assert path in section, path
    for path in gate.BROWSER_SUITES:
        assert path.removeprefix("frontend/") in section, path


def test_gate_reports_a_missing_or_failed_case() -> None:
    """Complete evidence passes. Dropping any one test names its case."""
    cases = gate.required_cases()
    assert gate.incomplete(cases) == {}
    for dropped in cases:
        missing = gate.incomplete(cases - {dropped})
        assert missing and all(dropped in c for c in missing.values())


def test_gate_fails_a_session_without_required_tests(tmp_path: Path) -> None:
    """A passing run that omits required suites exits non-zero."""
    probe = tmp_path / "test_probe.py"
    probe.write_text("def test_ok() -> None:\n    pass\n")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "tests.services.agent_release_fixture",
            "-p",
            "no:cacheprovider",
            "--rootdir",
            str(tmp_path),
            "--noconftest",
            str(probe),
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={
            "PYTHONPATH": str(ROOT / "backend"),
            "PRELOOP_DISABLE_TELEMETRY": "true",
            "PATH": "/usr/bin:/bin",
        },
        timeout=120,
    )
    assert result.returncode == pytest.ExitCode.TESTS_FAILED, result.stdout
    assert "1 passed" in result.stdout
    assert "agent release fixture incomplete" in result.stdout
    assert "test_last_slot_race" in result.stdout
