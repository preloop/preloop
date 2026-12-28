"""Release a main push's CI after it settles and prior main CI finishes."""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

GATE = "Settle main CI"
DEFAULT_SETTLE_MINUTES = 15
KEEP_PERCENT = 70
POLL_SECONDS = 30
ACTIVE = ("queued", "in_progress", "waiting", "pending", "requested")
PASSING = {"success", "skipped", "neutral"}


def settle_window(value: str) -> timedelta:
    """Parse the repository variable, falling back for unset or invalid values."""
    minutes = (
        int(value) if value.isascii() and value.isdecimal() and len(value) <= 3 else 0
    )
    return timedelta(minutes=minutes if 1 <= minutes <= 60 else DEFAULT_SETTLE_MINUTES)


def keep_running(jobs: list[dict[str, Any]]) -> bool:
    """Keep healthy runs past the completion threshold once fan-out is visible."""
    work = [job for job in jobs if job["name"] != GATE]
    completed = [job for job in work if job["status"] == "completed"]
    if any(job["conclusion"] not in PASSING for job in completed):
        return False

    # Jobs behind needs may be absent from the REST list until fan-out. Wait
    # until both routing phases and the CodeQL analysis jobs are visible.
    by_name = {job["name"]: job for job in completed}
    if "CI Fast" not in by_name or "Pick backend and frontend runners" not in by_name:
        return False
    if len(work) != len(jobs) and not matrices_visible(by_name, work):
        return False

    count = sum(job["conclusion"] != "skipped" for job in completed)
    total = sum(job["conclusion"] != "skipped" for job in work)
    # The tail jobs can be absent while matrices finish. Count them until
    # GitHub reports their actual status, including a possible skip.
    total += len(
        {"CI", "Refresh backend test durations"} - {job["name"] for job in work}
    )
    return 100 * count >= KEEP_PERCENT * total


def recorded_sizes(job: dict[str, Any], pattern: str) -> tuple[int, ...]:
    """Read counts from a unique, successful GitHub-evaluated step name."""
    sizes = [
        tuple(map(int, match.groups()))
        for step in job.get("steps", [])
        if step["conclusion"] == "success"
        and (match := re.fullmatch(pattern, step["name"]))
    ]
    return sizes[0] if len(sizes) == 1 else ()


def matrices_visible(
    completed: dict[str, dict[str, Any]], jobs: list[dict[str, Any]]
) -> bool:
    """Require the scheduled number of shards before trusting progress."""
    tests = recorded_sizes(
        completed["Pick backend and frontend runners"],
        r"Record main matrix sizes \((\d+)/(\d+)\)",
    )
    codeql = recorded_sizes(
        completed.get("full-codeql / Detect changed paths", {}),
        r"Record main CodeQL matrix size \((\d+)\)",
    )
    if not tests or not codeql:
        return False
    backend, frontend = tests
    names = {job["name"] for job in jobs}
    return (
        sum(name.startswith("full-codeql / Analyze (") for name in names) == codeql[0]
        and all(
            f"Backend Tests ({index}/{backend})" in names
            for index in range(1, backend + 1)
        )
        # The matrix is the base build plus its browser and CSP groups.
        and (
            frontend == 0
            or (
                "Frontend Tests" in names
                and sum(name.startswith("Frontend Tests (") for name in names)
                == frontend - 1
            )
        )
    )


def classify_push(jobs: list[dict[str, Any]]) -> str:
    """Classify another push as waiting, executing, healthy or still unknown."""
    gate = next((job for job in jobs if job["name"] == GATE), None)
    if gate is not None and gate["conclusion"] != "success":
        return "waiting"
    if not jobs:
        # A newly queued run has not exposed its first job yet. Await a
        # snapshot that distinguishes an old workflow from a newer waiter.
        return "unknown"
    if not any(job["name"] == "Detect changed paths" for job in jobs):
        return "unknown"
    return "healthy" if keep_running(jobs) else "executing"


def decide(
    now: datetime,
    pushed: datetime,
    settle: timedelta,
    head: str,
    latest: str,
    busy: bool,
) -> str:
    """Return whether to release CI, keep waiting or stop a stale waiter."""
    if latest != head:
        return "superseded"
    if busy or now < pushed + settle:
        return "wait"
    return "release"


class GitHub:
    """Read the main ref and Actions state and request cancellation."""

    def __init__(self) -> None:
        self.base = (
            f"{os.environ['GITHUB_API_URL']}/repos/{os.environ['GITHUB_REPOSITORY']}"
        )
        self.token = os.environ["GH_TOKEN"]

    def request(self, path: str, *, method: str = "GET") -> dict[str, Any]:
        """Make a bounded request using the job-scoped Actions token."""
        request = Request(
            f"{self.base}/{path}",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
            },
            method=method,
        )
        with urlopen(request, timeout=10) as response:
            return json.load(response) if method == "GET" else {}

    def tip(self) -> str:
        """Return the commit currently at the main ref."""
        return self.request("git/ref/heads/main")["object"]["sha"]

    def pages(self, path: str, key: str) -> list[dict[str, Any]]:
        """Read all pages so a partial snapshot cannot release or spare a run."""
        rows: list[dict[str, Any]] = []
        separator = "&" if "?" in path else "?"
        for page in range(1, 11):
            data = self.request(f"{path}{separator}per_page=100&page={page}")
            chunk = data[key]
            rows.extend(chunk)
            if len(chunk) < 100:
                return rows
        raise ValueError(f"Incomplete {key} listing")

    def main_runs(self, current: int) -> list[dict[str, Any]]:
        """Return other active CI runs on main from the same workflow."""
        runs = {}
        for status in ACTIVE:
            for run in self.pages(
                f"actions/workflows/ci.yml/runs?branch=main&status={status}",
                "workflow_runs",
            ):
                if run["id"] != current and run["head_branch"] == "main":
                    runs[run["id"]] = run
        return list(runs.values())

    def push_jobs(self, run_id: int, attempt: int) -> list[dict[str, Any]]:
        """Include jobs reused by a retry, preferring the latest job per name."""
        if attempt == 1:
            return self.pages(f"actions/runs/{run_id}/attempts/1/jobs", "jobs")
        all_jobs = self.pages(f"actions/runs/{run_id}/jobs?filter=all", "jobs")
        latest = {
            job["name"]: job
            for job in sorted(all_jobs, key=lambda job: job["run_attempt"])
        }
        return list(latest.values())

    def busy(self, current: int, head: str, cancelled: set[tuple[int, int]]) -> bool:
        """Cancel superseded incomplete workloads and wait for active main CI."""
        busy = False
        for run in self.main_runs(current):
            if run["event"] != "push":
                # Nightly, manual and other existing entry points own their runs.
                busy = True
                continue
            run_id, attempt = run["id"], run["run_attempt"]
            jobs = self.push_jobs(run_id, attempt)
            state = classify_push(jobs)
            if state == "waiting" and (run["head_sha"] != head or run_id < current):
                continue
            busy = True
            if (
                state == "executing"
                and run["head_sha"] != head
                and (run_id, attempt) not in cancelled
            ):
                if self.tip() != head:
                    return True
                self.cancel(run_id)
                cancelled.add((run_id, attempt))
                print(
                    f"Requested cancellation of superseded main run {run_id}.",
                    flush=True,
                )
        return busy

    def cancel(self, run_id: int) -> None:
        """Request cancellation, allowing a run that just completed."""
        try:
            self.request(f"actions/runs/{run_id}/cancel", method="POST")
        except HTTPError as exc:
            if (
                exc.code != 409
                or self.request(f"actions/runs/{run_id}")["status"] != "completed"
            ):
                raise


def retryable(error: Exception) -> bool:
    """Allow transient network, service and rate-limit failures to retry."""
    if isinstance(error, HTTPError):
        headers = error.headers or {}
        rate_limited = error.code == 403 and (
            "Retry-After" in headers or headers.get("X-RateLimit-Remaining") == "0"
        )
        return error.code in {408, 429} or 500 <= error.code < 600 or rate_limited
    return isinstance(error, OSError)


def main() -> None:
    """Hold only the hosted control job while main settles."""
    api = GitHub()
    current = int(os.environ["GITHUB_RUN_ID"])
    head = os.environ["GITHUB_SHA"]
    settle = settle_window(os.environ.get("CI_MAIN_SETTLE_MINUTES", ""))
    print(
        f"Waiting for {settle.total_seconds() / 60:g} quiet minutes on main.",
        flush=True,
    )
    cancelled: set[tuple[int, int]] = set()
    pushed = None
    while True:
        try:
            if pushed is None:
                created_at = api.request(f"actions/runs/{current}")["created_at"]
                pushed = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            latest = api.tip()
            busy = latest == head and api.busy(current, head, cancelled)
            if latest == head:
                latest = api.tip()
            decision = decide(
                datetime.now(timezone.utc), pushed, settle, head, latest, busy
            )
            if decision == "superseded":
                print("A newer main commit owns the settle window.", flush=True)
                api.cancel(current)
        except (OSError, KeyError, ValueError, TypeError) as exc:
            detail = (
                f"HTTP {exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__
            )
            if not retryable(exc):
                raise SystemExit(
                    f"Main CI gate could not verify or update state ({detail})."
                ) from None
            print(
                f"::warning::Main CI state unavailable ({detail}); retrying.",
                flush=True,
            )
        else:
            if decision == "release":
                print("Main has settled and CI is idle.", flush=True)
                return
            if decision == "superseded":
                # Do not let a delayed cancellation turn a waiter into a green run.
                time.sleep(POLL_SECONDS)
                raise SystemExit(
                    "Superseded main waiter did not stop after cancellation"
                )
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
