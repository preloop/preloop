#!/usr/bin/env python3
"""Recover CI from unavailable optional runners once, without running PR code."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from typing import Any

POLL_SECONDS = 30
QUEUE_GRACE_SECONDS = 180
WATCH_SECONDS = 30 * 60
CANCEL_SECONDS = 120
BACKEND_JOB = re.compile(r"Backend Tests \(\d+/\d+\)\Z")
GENERAL_LABELS = {"self-hosted", "Linux", "X64", "preloop-ci-general"}
LOCAL_LABELS = {"self-hosted", "Linux", "X64", "preloop-ci-local"}
AWS_LABELS = {"self-hosted", "preloop-ci-aws"}


class ApiError(RuntimeError):
    """An API operation failed; never print captured output or credentials."""


class GitHub:
    """Bounded GitHub CLI calls; the inventory token is read-only and optional."""

    def __init__(self, repository: str) -> None:
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
            raise ValueError("Invalid repository")
        self.repository = repository
        self.prefix = f"repos/{repository}"

    def request(
        self, path: str, *, method: str = "GET", inventory: bool = False
    ) -> Any:
        env = dict(os.environ)
        if inventory:
            token = env.get("RUNNER_READ_TOKEN")
            if not token:
                raise ApiError("Runner inventory credential unavailable")
            env["GH_TOKEN"] = token
        try:
            result = subprocess.run(
                ["gh", "api", "--method", method, f"{self.prefix}/{path}"],
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ApiError("GitHub request unavailable") from exc
        if result.returncode:
            raise ApiError(f"GitHub {method} request failed")
        try:
            return json.loads(result.stdout) if result.stdout.strip() else None
        except ValueError as exc:
            raise ApiError("Invalid GitHub response") from exc

    def pages(self, path: str, key: str, *, inventory: bool = False) -> list[dict]:
        rows: list[dict] = []
        for page in range(1, 21):
            response = self.request(
                f"{path}?per_page=100&page={page}", inventory=inventory
            )
            batch = response[key]
            if not isinstance(batch, list):
                raise ApiError("Invalid GitHub page")
            rows.extend(batch)
            if len(batch) < 100:
                return rows
        raise ApiError("GitHub pagination limit reached")


def current_trusted_run(api: GitHub, run: dict) -> bool:
    """Require the current head of a trusted PR or a main push, first attempt."""
    if (
        run.get("name") != "CI"
        or run.get("path") != ".github/workflows/ci.yml"
        or run.get("run_attempt") != 1
        or (run.get("head_repository") or {}).get("full_name") != api.repository
        or (run.get("actor") or {}).get("login") == "dependabot[bot]"
    ):
        return False
    if run.get("event") == "pull_request":
        for reference in run.get("pull_requests") or []:
            pr = api.request(f"pulls/{int(reference['number'])}")
            if (
                pr.get("state") == "open"
                and pr["head"]["sha"] == run["head_sha"]
                and pr["head"]["repo"]["full_name"] == api.repository
            ):
                return True
        return False
    if run.get("event") in {"push", "schedule"} and run.get("head_branch") == "main":
        ref = api.request("git/ref/heads/main")
        return ref["object"]["sha"] == run["head_sha"]
    return False


def self_hosted_backend(job: dict) -> bool:
    """Select only the CI matrix's backend jobs on general, local or aws runners."""
    labels = set(job.get("labels") or [])
    return bool(
        BACKEND_JOB.fullmatch(job.get("name", ""))
        and any(c <= labels for c in (GENERAL_LABELS, LOCAL_LABELS, AWS_LABELS))
        and "gce-tests-only" not in labels
    )


def ephemeral(job: dict) -> bool:
    """An aws runner serves one job and is then destroyed, so it is offline."""
    return AWS_LABELS <= set(job.get("labels") or [])


def tests_concluded(job: dict) -> bool:
    """Whether the test step itself finished (passed or failed)."""
    return any(
        step.get("name") == "Run tests"
        and step.get("conclusion") in {"success", "failure"}
        for step in job.get("steps") or []
    )


def offline_is_loss_evidence(job: dict) -> bool:
    """Whether an offline assigned runner can mean lost capacity for this job.

    An aws runner is always offline once its job completes, so for that class
    only a completed job whose tests never concluded (lost mid-run) counts.
    """
    if not ephemeral(job) or job.get("status") == "in_progress":
        return True
    return not tests_concluded(job)


def queue_grace_expired(job: dict, now: datetime) -> bool:
    """Allow three minutes from job creation for runner startup."""
    if job.get("status") != "queued" or (job.get("runner_id") and not ephemeral(job)):
        return False
    created = datetime.fromisoformat(job["created_at"].replace("Z", "+00:00"))
    return (now - created).total_seconds() >= QUEUE_GRACE_SECONDS


def needs_recovery(jobs: list[dict], runners: list[dict] | None, now: datetime) -> bool:
    """Detect long unassigned queues or an interrupted assigned runner.

    Offline inventory is evidence of infrastructure loss, not proof a failed
    test was caused by it. A single hosted retry still has to pass every check.
    Unknown inventory never justifies retrying a completed test failure.
    """
    online = (
        {runner["id"] for runner in runners if runner.get("status") == "online"}
        if runners is not None
        else None
    )
    for job in jobs:
        if not self_hosted_backend(job):
            continue
        if disk_preflight_failed(job):
            return True
        if queue_grace_expired(job, now):
            return True
        if (
            online is not None
            and job.get("runner_id")
            and job["runner_id"] not in online
            and (
                job.get("status") == "in_progress"
                or job.get("conclusion") in {"failure", "timed_out"}
            )
            and offline_is_loss_evidence(job)
        ):
            return True
    return False


def disk_preflight_failed(job: dict) -> bool:
    """Recognize a failed disk reserve check before any tests could execute."""
    steps = job.get("steps") or []
    return (
        self_hosted_backend(job)
        and any(
            step.get("name") == "Check runner disk reserve"
            and step.get("conclusion") == "failure"
            for step in steps
        )
        and not any(
            step.get("name") == "Run tests"
            and step.get("conclusion") not in {None, "skipped"}
            for step in steps
        )
    )


def recovery_snapshot(api: GitHub, path: str) -> tuple[list[dict], list[dict] | None]:
    """Read current jobs and inventory only when assigned private jobs need it."""
    jobs = api.pages(f"{path}/attempts/1/jobs", "jobs")
    runners = None
    if any(
        self_hosted_backend(job)
        and job.get("runner_id")
        and (
            job.get("status") == "in_progress"
            or job.get("conclusion") in {"failure", "timed_out"}
        )
        for job in jobs
    ):
        try:
            runners = api.pages("actions/runners", "runners", inventory=True)
        except ApiError:
            pass
    return jobs, runners


def unrelated_failure(jobs: list[dict], runners: list[dict] | None) -> bool:
    """Do not use a capacity retry to retry an unrelated completed failure."""
    online = (
        {runner["id"] for runner in runners if runner.get("status") == "online"}
        if runners is not None
        else None
    )
    for job in jobs:
        if job.get("conclusion") not in {"failure", "timed_out"}:
            continue
        # CI is the dependent aggregate check; the failing source jobs below
        # establish whether the failure is eligible for recovery.
        if job.get("name") == "CI":
            continue
        if disk_preflight_failed(job):
            continue
        if not (
            self_hosted_backend(job)
            and online is not None
            and job.get("runner_id")
            and job["runner_id"] not in online
            and offline_is_loss_evidence(job)
        ):
            return True
    return False


def backend_matrix(jobs: list[dict]) -> list[dict] | None:
    """Return the whole backend matrix once all its jobs are visible."""
    shards: dict[int, dict] = {}
    totals: set[int] = set()
    for job in jobs:
        match = re.fullmatch(r"Backend Tests \((\d+)/(\d+)\)", job.get("name", ""))
        if match:
            index, total = map(int, match.groups())
            shards[index] = job
            totals.add(total)
    if len(totals) != 1:
        return None
    total = totals.pop()
    # A job-name-controlled total must never allocate more than the observed
    # shard count. Reject missing/impossibly large matrices before range().
    if total < 1 or total != len(shards) or set(shards) != set(range(1, total + 1)):
        return None
    return list(shards.values())


def optional_capacity_finished(jobs: list[dict]) -> bool:
    """Stop holding a hosted slot once the complete matrix needs no recovery."""
    shards = backend_matrix(jobs)
    return shards is not None and all(
        (set(job.get("labels") or []) == {"ubuntu-24.04"})
        or (
            self_hosted_backend(job)
            and job.get("status") == "completed"
            and job.get("conclusion") in {"success", "skipped", "neutral"}
        )
        for job in shards
    )


def queued_aws_shards(jobs: list[dict]) -> list[dict]:
    """Identify AWS shards that may need cancellation even after a test fails."""
    return [
        job
        for job in jobs
        if self_hosted_backend(job) and ephemeral(job) and job.get("status") == "queued"
    ]


def recover(api: GitHub, run_id: int) -> str:
    """Watch one run, cancel only a current active run, then retry once hosted."""
    path = f"actions/runs/{run_id}"
    deadline = time.monotonic() + WATCH_SECONDS
    while time.monotonic() < deadline:
        run = api.request(path)
        if not current_trusted_run(api, run):
            return "not a current trusted first attempt"
        if run.get("conclusion") in {"cancelled", "success", "skipped", "neutral"}:
            return "run already finished or was canceled"
        jobs, runners = recovery_snapshot(api, path)
        failed = unrelated_failure(jobs, runners)
        now = datetime.now(timezone.utc)
        if failed:
            queued_aws = queued_aws_shards(jobs)
            if not queued_aws and (
                run.get("status") == "completed" or backend_matrix(jobs) is not None
            ):
                return "completed failure needs investigation; no capacity retry"
            if not any(queue_grace_expired(job, now) for job in queued_aws):
                time.sleep(POLL_SECONDS)
                continue
        if optional_capacity_finished(jobs):
            return "all optional runner work finished or routed hosted"
        if needs_recovery(jobs, runners, now):
            # Recheck immediately before every mutation: a new PR push or a
            # user cancellation must not be undone by an old watchdog.
            fresh = api.request(path)
            if not current_trusted_run(api, fresh):
                return "run superseded before recovery"
            latest_jobs, latest_runners = recovery_snapshot(api, path)
            failed = failed or unrelated_failure(latest_jobs, latest_runners)
            now = datetime.now(timezone.utc)
            if failed:
                if fresh.get("status") == "completed" or not any(
                    queue_grace_expired(job, now)
                    for job in queued_aws_shards(latest_jobs)
                ):
                    return "completed failure needs investigation; no capacity retry"
            elif not needs_recovery(latest_jobs, latest_runners, now):
                return "capacity recovered before cancellation"
            if fresh.get("status") == "completed":
                if fresh.get("conclusion") not in {"failure", "timed_out"}:
                    return "run finished before recovery"
            else:
                api.request(f"{path}/cancel", method="POST")
                cancel_deadline = time.monotonic() + CANCEL_SECONDS
                while time.monotonic() < cancel_deadline:
                    fresh = api.request(path)
                    if not current_trusted_run(api, fresh):
                        return "run superseded during cancellation"
                    if fresh.get("status") == "completed":
                        break
                    time.sleep(5)
                else:
                    return "cancellation did not finish; no retry"
                if fresh.get("conclusion") not in {"cancelled", "failure", "timed_out"}:
                    return "run finished successfully during cancellation"
                if failed:
                    return "canceled stalled AWS capacity; a completed failure needs investigation"
            fresh = api.request(path)
            if (
                not current_trusted_run(api, fresh)
                or fresh.get("status") != "completed"
            ):
                return "run changed before retry"
            if fresh.get("conclusion") not in {"cancelled", "failure", "timed_out"}:
                return "run no longer needs retry"
            latest_jobs, latest_runners = recovery_snapshot(api, path)
            if unrelated_failure(latest_jobs, latest_runners):
                return "completed failure appeared during cancellation; no retry"
            api.request(f"{path}/rerun-failed-jobs", method="POST")
            return "requested one hosted retry of failed/canceled jobs"
        if run.get("status") == "completed":
            return "completed without evidence of unavailable runners"
        time.sleep(POLL_SECONDS)
    return "watch deadline reached; no mutation"


def main() -> None:
    """Entrypoint used only by the trusted default-branch watchdog workflow."""
    api = GitHub(os.environ["GITHUB_REPOSITORY"])
    run_id = int(os.environ["CI_RUN_ID"])
    try:
        outcome = recover(api, run_id)
    except (ApiError, KeyError, TypeError, ValueError) as exc:
        # No raw API output, logs, tokens or PR-controlled text in logs.
        print(f"Recovery stopped safely ({type(exc).__name__}); no further action")
        raise SystemExit(1) from None
    print(outcome)


if __name__ == "__main__":
    main()
