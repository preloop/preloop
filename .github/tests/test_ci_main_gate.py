"""Test the hosted main gate without making Actions API calls."""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import ci_main_gate as gate  # noqa: E402

MERGED = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
WINDOW = timedelta(minutes=15)


@pytest.mark.parametrize("configured", ["", "-1", "0", "61", "bad"])
def test_settle_default(configured: str) -> None:
    assert gate.settle_window(configured) == timedelta(minutes=15)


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
    codeql = job("full-codeql / Detect changed paths")
    codeql["steps"] = [job("Record main CodeQL matrix size (3)")]
    return [
        job(gate.GATE),
        job("Detect changed paths"),
        job("CI Fast"),
        picker,
        codeql,
        job("full-codeql / Analyze (actions)"),
        job("full-codeql / Analyze (go)"),
        job("full-codeql / Analyze (python)"),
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


def test_frontend_matrix_counts_browser_and_csp_groups() -> None:
    """Progress waits for every frontend group, however the plan names them."""
    jobs = workload()
    jobs[3]["steps"] = [job("Record main matrix sizes (2/4)")]
    completed = {row["name"]: row for row in jobs if row["conclusion"] == "success"}
    groups = [
        job("Frontend Tests"),
        job("Frontend Tests (Browser 1/1)"),
        job("Frontend Tests (CSP 1/2)"),
        job("Frontend Tests (CSP 2/2)"),
    ]
    assert gate.matrices_visible(completed, [*jobs, *groups])
    for missing in range(len(groups)):
        partial = [*jobs, *groups[:missing], *groups[missing + 1 :]]
        assert not gate.matrices_visible(completed, partial)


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


def test_codeql_matrix_size_comes_from_the_workflow_run() -> None:
    jobs = workload()
    jobs[4]["steps"] = [job("Record main CodeQL matrix size (4)")]
    assert not gate.keep_running(jobs)
    jobs.append(job("full-codeql / Analyze (javascript-typescript)"))
    assert gate.keep_running(jobs)


class GateAPI:
    """Stub startup, supersession, and cancellation for the control loop."""

    def __init__(self, *, transient: bool = False, forbidden: bool = False) -> None:
        self.transient = transient
        self.forbidden = forbidden
        self.lookups = 0
        self.cancellations: list[int] = []

    def request(self, path: str) -> dict[str, Any]:
        assert path == "actions/runs/10"
        self.lookups += 1
        if self.transient and self.lookups == 1:
            raise URLError("temporary network error")
        return {"created_at": MERGED.isoformat()}

    def tip(self) -> str:
        return "newer-main"

    def cancel(self, run_id: int) -> None:
        self.cancellations.append(run_id)
        if self.forbidden:
            raise HTTPError("https://example.com", 403, "forbidden", {}, None)


def patch_gate_main(monkeypatch: pytest.MonkeyPatch, api: GateAPI) -> list[int]:
    """Supply a mock API and capture retries without sleeping."""
    slept: list[int] = []
    monkeypatch.setattr(gate, "GitHub", lambda: api)
    monkeypatch.setattr(gate.time, "sleep", slept.append)
    monkeypatch.setenv("GITHUB_RUN_ID", "10")
    monkeypatch.setenv("GITHUB_SHA", "superseded-main")
    return slept


def test_main_retries_transient_startup_and_cancels_the_superseded_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = GateAPI(transient=True)
    slept = patch_gate_main(monkeypatch, api)
    with pytest.raises(SystemExit, match="Superseded main waiter"):
        gate.main()
    assert api.lookups == 2
    assert api.cancellations == [10]
    assert slept == [gate.POLL_SECONDS, gate.POLL_SECONDS]


def test_main_fails_promptly_when_cancellation_is_forbidden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = GateAPI(forbidden=True)
    slept = patch_gate_main(monkeypatch, api)
    with pytest.raises(SystemExit, match="HTTP 403"):
        gate.main()
    assert api.cancellations == [10]
    assert slept == []
