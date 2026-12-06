"""Report pytest-rerunfailures cases that pass their retry."""

from __future__ import annotations

from pytest import Config, TestReport

from ci_test_retry import report_flake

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
    if report.outcome == "rerun":
        _retried.add(report.nodeid)
    elif report.when == "teardown" and report.passed and report.nodeid in _retried:
        _retried.remove(report.nodeid)
        if report.nodeid in _passed:
            report_flake(report.nodeid)
        _passed.discard(report.nodeid)
    elif report.when == "call" and report.passed and report.nodeid in _retried:
        _passed.add(report.nodeid)
