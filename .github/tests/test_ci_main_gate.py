"""Test the hosted main gate without making Actions API calls."""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import ci_main_gate as gate  # noqa: E402

MERGED = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
WINDOW = timedelta(minutes=15)


@pytest.mark.parametrize("configured", ["", "-1", "0", "61", "bad"])
def test_settle_default(configured: str) -> None:
    assert gate.settle_window(configured) == WINDOW


def test_newer_sha_resets_the_window() -> None:
    newer = MERGED + timedelta(minutes=12)
    at_old_deadline = MERGED + WINDOW
    assert (
        gate.decide(at_old_deadline, MERGED, WINDOW, "old", "new", False)
        == "superseded"
    )
    assert gate.decide(at_old_deadline, newer, WINDOW, "new", "new", False) == "wait"
    assert gate.decide(newer + WINDOW, newer, WINDOW, "new", "new", False) == "release"


def test_elapsed_window_cannot_start_while_main_ci_is_busy() -> None:
    assert gate.decide(MERGED + WINDOW, MERGED, WINDOW, "tip", "tip", True) == "wait"
    assert (
        gate.decide(MERGED + WINDOW, MERGED, WINDOW, "tip", "tip", False) == "release"
    )


def job(name: str, conclusion: str | None = "success") -> dict[str, Any]:
    """Build the subset of repository job metadata used by the gate."""
    return {
        "name": name,
        "conclusion": conclusion,
        "status": "in_progress" if conclusion is None else "completed",
        "steps": [],
    }


def workload() -> list[dict[str, Any]]:
    """Construct ten workload jobs, seven completed, after both fan-outs."""
    picker = job("Pick backend and frontend runners")
    picker["steps"] = [job("Record main matrix sizes (2/0)")]
    return [
        job(gate.GATE),
        job("Detect changed paths"),
        job("CI Fast"),
        picker,
        job("full-codeql / Analyze (actions)"),
        job("full-codeql / Analyze (go)"),
        job("full-codeql / Analyze (python)"),
        job("full-codeql / Analyze (javascript-typescript)"),
        job("Backend Tests (1/2)", None),
        job("Backend Tests (2/2)", None),
        job("CI", None),
        job("Refresh backend test durations", "skipped"),
    ]


def test_keep_at_70_percent_and_cancel_below_it_or_after_failure() -> None:
    jobs = workload()
    assert gate.keep_running(jobs)
    jobs[1] = job("Detect changed paths", None)
    assert not gate.keep_running(jobs)
    jobs[1] = job("Detect changed paths")
    jobs[8] = job("Backend Tests (1/2)", "failure")
    assert not gate.keep_running(jobs)


def test_absent_future_shards_and_tail_jobs_cannot_inflate_progress() -> None:
    jobs = workload()
    assert not gate.keep_running(jobs[:-4])
    assert not gate.keep_running(jobs[:-1])
    assert gate.classify_push([job(gate.GATE, None)]) == "waiting"
    assert gate.classify_push([job(gate.GATE)]) == "unknown"


def test_busy_snapshot_cancels_only_early_superseded_pushes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = object.__new__(gate.GitHub)
    pending = [
        {"id": 2, "run_attempt": 1, "event": "push", "head_sha": "old"},
        {"id": 3, "run_attempt": 1, "event": "push", "head_sha": "old"},
        {"id": 4, "run_attempt": 1, "event": "push", "head_sha": "old"},
        {"id": 5, "run_attempt": 1, "event": "workflow_dispatch", "head_sha": "old"},
    ]
    snapshots = {
        2: [job(gate.GATE, None)],
        3: [job(gate.GATE), job("Detect changed paths", None)],
        4: workload(),
    }
    cancelled: list[int] = []

    def jobs(path: str, key: str) -> list[dict[str, Any]]:
        assert key == "jobs"
        return snapshots[int(path.split("/")[2])]

    monkeypatch.setattr(api, "main_runs", lambda _: pending)
    monkeypatch.setattr(api, "pages", jobs)
    monkeypatch.setattr(api, "tip", lambda: "new")
    monkeypatch.setattr(api, "cancel", cancelled.append)
    requested: set[tuple[int, int]] = set()
    assert api.busy(6, "new", requested)
    assert api.busy(6, "new", requested)
    assert cancelled == [3]
    pending.remove(pending[1])
    pending.remove(pending[1])
    assert api.busy(6, "new", requested)
    pending.pop()
    assert not api.busy(6, "new", requested)


def test_push_retry_counts_reused_jobs_and_the_current_shard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = object.__new__(gate.GitHub)
    first = [{**entry, "run_attempt": 1} for entry in workload()]
    first[8] = {**job("Backend Tests (1/2)", "failure"), "run_attempt": 1}
    retry = {**job("Backend Tests (1/2)", None), "run_attempt": 2}

    def pages(path: str, key: str) -> list[dict[str, Any]]:
        assert path == "actions/runs/10/jobs?filter=all" and key == "jobs"
        return [retry, *first]

    monkeypatch.setattr(api, "pages", pages)
    assert gate.classify_push(api.push_jobs(10, 2)) == "healthy"
