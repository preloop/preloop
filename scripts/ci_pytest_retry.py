"""Report pytest-rerunfailures cases that pass their retry."""

from __future__ import annotations

import os

from pytest import Config, TerminalReporter, TestReport

from ci_test_retry import report_flake

_ever_retried: set[str] = set()
_retried: set[str] = set()
_passed: set[str] = set()
_worker = False


def pytest_configure(config: Config) -> None:
    """Let the controller report each flake once when xdist is enabled."""
    global _worker
    _worker = hasattr(config, "workerinput")


def pytest_runtest_logreport(report: TestReport) -> None:
    """The controlling pytest process sees worker reports in execution order."""
    if _worker:
        return
    nodeid = report.nodeid
    if report.outcome == "rerun":
        _ever_retried.add(nodeid)
        _retried.add(nodeid)
        _passed.discard(nodeid)
    elif nodeid in _retried:
        if report.outcome == "failed":
            _retried.discard(nodeid)
            _passed.discard(nodeid)
        elif report.when == "call" and report.passed:
            _passed.add(nodeid)
        elif report.when == "teardown" and report.passed and nodeid in _passed:
            _retried.discard(nodeid)
            _passed.discard(nodeid)
            report_flake(nodeid)


def pytest_terminal_summary(terminalreporter: TerminalReporter) -> None:
    """Emit exact call results even when quiet pytest only displays dots."""
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    for report in terminalreporter.stats.get("passed", []):
        if (
            report.nodeid not in _ever_retried
            and report.when == "call"
            and report.passed
            and not hasattr(report, "wasxfail")
        ):
            terminalreporter.write_line(f"PASSED {report.nodeid}")
