"""Exercise retry selection, outcome and flake annotations without live services."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import TextIO
from unittest.mock import Mock, call

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def load_script(name: str) -> ModuleType:
    """Load a CI helper from the repository."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_go_retry_targets_failed_cases_and_keeps_other_failures(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A fixed test is reported and an independently failed package stays red."""
    retry = load_script("ci_test_retry")
    runner = Mock(
        side_effect=[
            (
                1,
                {"example.com/cli": {"TestTree", "TestTree/flake", "TestOther"}},
                {},
                {"example.com/cli", "example.com/broken"},
            ),
            (
                0,
                {},
                {"example.com/cli": {"TestTree", "TestTree/flake", "TestOther"}},
                set(),
            ),
        ]
    )
    monkeypatch.setattr(retry, "go_test", runner)
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert retry.go_retry(["-short"]) == 1
    assert runner.call_args_list == [
        call(["-short"], ["./..."]),
        call(
            ["-short", "-count=1", "-run", "^TestOther$|^TestTree$/^flake$"],
            ["example.com/cli"],
        ),
    ]
    assert "Passed on retry: example.com/cli: TestTree/flake" in summary.read_text()
    assert (
        "::warning::Passed on retry: example.com/cli: TestOther"
        in capsys.readouterr().out
    )


@pytest.mark.parametrize(
    ("retry_code", "pass_on_retry"), [(0, True), (1, False), (0, False)]
)
def test_retry_must_observe_the_case_pass(
    monkeypatch: pytest.MonkeyPatch,
    retry_code: int,
    pass_on_retry: bool,
) -> None:
    """An empty or persistently failed rerun cannot hide the original failure."""
    retry = load_script("ci_test_retry")
    package = "example.com/project"
    outcomes = [
        (1, {package: {"TestFlaky"}}, {}, {package}),
        (retry_code, {}, {package: {"TestFlaky"} if pass_on_retry else set()}, set()),
    ]
    monkeypatch.setattr(retry, "go_test", Mock(side_effect=outcomes))
    monkeypatch.setattr(retry, "report_flake", Mock())
    assert retry.go_retry([]) == int(not pass_on_retry)
    assert retry.report_flake.call_count == int(pass_on_retry)


def test_pytest_retries_are_reported_by_controller_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A successful retry yields one warning and worker reports stay silent."""
    monkeypatch.setitem(sys.modules, "ci_test_retry", load_script("ci_test_retry"))
    plugin = load_script("ci_pytest_retry")
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    run = SimpleNamespace(
        nodeid="test_example.py::test_flaky", when="call", outcome="rerun", passed=False
    )
    passed = SimpleNamespace(
        nodeid=run.nodeid, when="call", outcome="passed", passed=True
    )
    teardown = SimpleNamespace(
        nodeid=run.nodeid, when="teardown", outcome="passed", passed=True
    )
    plugin.pytest_configure(SimpleNamespace(workerinput={}))
    plugin.pytest_runtest_logreport(run)
    plugin.pytest_runtest_logreport(passed)
    plugin.pytest_runtest_logreport(teardown)
    assert not summary.exists()
    plugin.pytest_configure(SimpleNamespace())
    plugin.pytest_runtest_logreport(run)
    plugin.pytest_runtest_logreport(teardown)
    plugin.pytest_runtest_logreport(passed)
    plugin.pytest_runtest_logreport(teardown)
    assert summary.read_text() == "- Passed on retry: test_example.py::test_flaky\n"
    assert capsys.readouterr().out.count("::warning::Passed on retry:") == 1
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    reporter = Mock(stats={"passed": [passed]})
    plugin.pytest_terminal_summary(reporter)
    reporter.write_line.assert_not_called()


def test_go_retry_runs_the_packages_selected_by_the_ci_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep package shards isolated while using the existing retry entry point."""
    retry = load_script("ci_test_retry")
    monkeypatch.setenv("PRELOOP_CI_GO_PACKAGES", "./internal/api\n./internal/config")
    runner = Mock(return_value=(0, {}, {}, set()))
    monkeypatch.setattr(retry, "go_test", runner)
    assert retry.go_retry(["-timeout=6m"]) == 0
    runner.assert_called_once_with(
        ["-timeout=6m"], ["./internal/api", "./internal/config"]
    )


def test_windows_go_results_use_process_exit_and_file_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep package failures visible when capturing Go output on Windows."""
    retry = load_script("ci_test_retry")

    def run(
        command: list[str], *, stdout: TextIO, check: bool
    ) -> subprocess.CompletedProcess[str]:
        assert command == ["go", "test", "-json", "./internal/cmd"]
        assert not check
        stdout.write(
            '{"Action":"fail","Package":"example.com/cli","Test":"TestCommand"}\n'
        )
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(retry, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(retry.subprocess, "run", run)
    assert retry.go_test([], ["./internal/cmd"]) == (
        1,
        {"example.com/cli": {"TestCommand"}},
        {},
        {"example.com/cli"},
    )


def test_go_retry_console_accepts_unicode_in_legacy_codepages(tmp_path: Path) -> None:
    """A forwarded Go log line cannot crash the test command on Windows."""
    go = tmp_path / "go"
    event = json.dumps({"Action": "output", "Output": "✓\n"})
    go.write_text(f"#!/bin/sh\nprintf '%s\\n' '{event}'\n")
    go.chmod(0o755)
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "ci_test_retry.py")],
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "PYTHONIOENCODING": "cp1252",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=15,
    )
    assert result.stdout == "✓\n"


@pytest.mark.skipif(shutil.which("go") is None, reason="Go toolchain unavailable")
def test_go_selects_two_failed_siblings_without_repeating_a_pass(
    tmp_path: Path,
) -> None:
    """Go's real -run matcher splits alternation into independent subtest paths."""
    (tmp_path / "go.mod").write_text("module example.com/ci\n\ngo 1.20\n")
    (tmp_path / "retry_test.go").write_text(
        """package ci
import ("os"; "testing")

func TestSiblings(t *testing.T) {
    for _, name := range []string{"a", "b", "already-passed"} {
        t.Run(name, func(t *testing.T) {
            _, err := os.Stat(name)
            if err == nil {
                if name == "already-passed" { t.Fatal("passing sibling was repeated") }
                return
            }
            if err := os.WriteFile(name, nil, 0600); err != nil { t.Fatal(err) }
            if name != "already-passed" { t.Fatal("synthetic first failure") }
        })
    }
}
"""
    )
    summary = tmp_path / "summary"
    subprocess.run(
        [sys.executable, str(SCRIPTS / "ci_test_retry.py")],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_STEP_SUMMARY": str(summary)},
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    assert summary.read_text().splitlines() == [
        "- Passed on retry: example.com/ci: TestSiblings/a",
        "- Passed on retry: example.com/ci: TestSiblings/b",
    ]


def test_pytest_summary_emits_only_executed_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A successful setup or expected failure is not a passed case."""
    monkeypatch.setitem(sys.modules, "ci_test_retry", load_script("ci_test_retry"))
    plugin = load_script("ci_pytest_retry")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    reporter = Mock(
        stats={
            "passed": [
                SimpleNamespace(when="setup", nodeid="test.py::skipped", passed=True),
                SimpleNamespace(
                    when="call", nodeid="test.py::xfail", passed=True, wasxfail="reason"
                ),
                SimpleNamespace(when="call", nodeid="test.py::real", passed=True),
            ]
        }
    )
    plugin.pytest_terminal_summary(reporter)
    reporter.write_line.assert_called_once_with("PASSED test.py::real")
