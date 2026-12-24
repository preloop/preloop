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

FAST_DEPENDENCIES = {
    "Lint & Format",
    "Backend Fast",
    "CLI Fast",
    "Requirements Resolve",
    "Detect changed paths",
}
POLL_SECONDS = 30
QUEUE_GRACE_SECONDS = 180
WATCH_SECONDS = 30 * 60
CANCEL_SECONDS = 120
BACKEND_JOB = re.compile(r"Backend Tests \(\d+/\d+\)\Z")
GENERAL_LABELS = {"self-hosted", "Linux", "X64", "preloop-ci-general"}
LOCAL_LABELS = {"self-hosted", "Linux", "X64", "preloop-ci-local"}
AWS_LABELS = {"self-hosted", "preloop-ci-aws"}
UNIFORM_LABELS = {"self-hosted", "preloop-ci"}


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
    """Require the current head of a trusted PR or a main push."""
    if (
        run.get("name") != "CI"
        or run.get("path") != ".github/workflows/ci.yml"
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
    """Select only the CI matrix's backend jobs assigned to private runners."""
    labels = set(job.get("labels") or [])
    return bool(
        BACKEND_JOB.fullmatch(job.get("name", ""))
        and any(
            c <= labels
            for c in (UNIFORM_LABELS, GENERAL_LABELS, LOCAL_LABELS, AWS_LABELS)
        )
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
    labels = set(job.get("labels") or [])
    if job.get("status") == "in_progress" or (
        not ephemeral(job) and not UNIFORM_LABELS <= labels
    ):
        return True
    return not tests_concluded(job)


def queue_grace_expired(job: dict, now: datetime) -> bool:
    """Allow three minutes from job creation for runner startup."""
    # Queuing is normal when the new pools are saturated. Leave those
    # jobs available to the matching pool and to the generic-queue scaler.
    if UNIFORM_LABELS <= set(job.get("labels") or []):
        return False
    if job.get("status") != "queued" or (job.get("runner_id") and not ephemeral(job)):
        return False
    created = datetime.fromisoformat(job["created_at"].replace("Z", "+00:00"))
    return (now - created).total_seconds() >= QUEUE_GRACE_SECONDS


def infrastructure_failure(job: dict, online: set[int] | None) -> bool:
    """Identify runner and service failures using Actions' own job metadata."""
    steps = job.get("steps") or []
    failed_steps = {
        step.get("name") for step in steps if step.get("conclusion") == "failure"
    }
    infra_steps = {"Set up job", "Initialize containers", "Start service containers"}
    if job.get("conclusion") in {"failure", "timed_out"}:
        if disk_preflight_failed(job) or (failed_steps and failed_steps <= infra_steps):
            return True
        if failed_steps or tests_concluded(job):
            return False
    elif job.get("conclusion") == "cancelled":
        # A lost runner can leave a step frozen even after GitHub closes the job.
        # The enclosing run must still pass the independent cancellation guard.
        if (
            failed_steps
            or tests_concluded(job)
            or not UNIFORM_LABELS <= set(job.get("labels") or [])
            or not any(step.get("status") == "in_progress" for step in steps)
        ):
            return False
    elif job.get("status") != "in_progress":
        return False
    return bool(
        online is not None
        and job.get("runner_id")
        and job["runner_id"] not in online
        and "self-hosted" in (job.get("labels") or [])
        and offline_is_loss_evidence(job)
    )


def online_runner_ids(runners: list[dict] | None) -> set[int] | None:
    """Return online registration IDs when authenticated inventory is available."""
    if runners is None:
        return None
    return {runner["id"] for runner in runners if runner.get("status") == "online"}


def needs_recovery(jobs: list[dict], runners: list[dict] | None, now: datetime) -> bool:
    """Detect verified infrastructure failures or a legacy stalled assignment."""
    online = online_runner_ids(runners)
    return any(
        infrastructure_failure(job, online)
        or (self_hosted_backend(job) and queue_grace_expired(job, now))
        for job in jobs
    )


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


def recovery_snapshot(
    api: GitHub, path: str, attempt: int
) -> tuple[list[dict], list[dict] | None]:
    """Read current jobs and inventory only when assigned private jobs need it."""
    jobs = api.pages(f"{path}/attempts/{attempt}/jobs", "jobs")
    runners = None
    if any(
        "self-hosted" in (job.get("labels") or [])
        and job.get("runner_id")
        and (
            job.get("status") == "in_progress"
            or job.get("conclusion") in {"failure", "timed_out", "cancelled"}
        )
        for job in jobs
    ):
        try:
            runners = api.pages("actions/runners", "runners", inventory=True)
        except ApiError:
            pass
    return jobs, runners


def unfinished_private_shard(jobs: list[dict]) -> bool:
    """Whether a rerun still depends on private backend capacity.

    Only the tests-only approval rerun routes shards to private runners after
    the first attempt. The retry requested here is hosted, so it cannot be
    recovered again.
    """
    return any(
        self_hosted_backend(job)
        and UNIFORM_LABELS <= set(job.get("labels") or [])
        and job.get("conclusion") not in {"success", "skipped", "neutral"}
        for job in jobs
    )


def unrelated_failure(jobs: list[dict], runners: list[dict] | None) -> bool:
    """Do not use a capacity retry to retry an unrelated completed failure."""
    online = online_runner_ids(runners)
    return any(
        job.get("conclusion") in {"failure", "timed_out"}
        and job.get("name") != "CI"
        and not (
            job.get("name") == "CI Fast"
            and {
                step.get("name")
                for step in job.get("steps") or []
                if step.get("conclusion") == "failure"
            }
            == {"Require complete fast checks"}
            and any(
                infrastructure_failure(dep, online)
                and dep.get("name") in FAST_DEPENDENCIES
                for dep in jobs
            )
        )
        and not infrastructure_failure(job, online)
        for job in jobs
    )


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


def confirmed_runner_timeouts(
    api: GitHub, jobs: list[dict], runners: list[dict] | None
) -> bool:
    """Distinguish GitHub job timeouts from operator or supersession cancels."""
    online = online_runner_ids(runners)
    cancelled = [job for job in jobs if job.get("conclusion") == "cancelled"]
    if not cancelled or unrelated_failure(jobs, runners):
        return False
    for job in cancelled:
        if not infrastructure_failure(job, online):
            return False
        annotations = api.request(f"check-runs/{int(job['id'])}/annotations")
        if not any(
            row.get("message", "").startswith(
                "The job has exceeded the maximum execution time of "
            )
            for row in annotations
        ):
            return False
    return True


def recover(api: GitHub, run_id: int, job_id: int | None = None) -> str:
    """Watch one run, cancel only a current active run, then retry once."""
    path = f"actions/runs/{run_id}"
    deadline = time.monotonic() + WATCH_SECONDS
    while time.monotonic() < deadline:
        run = api.request(path)
        if not current_trusted_run(api, run):
            return "not a current trusted run"
        attempt = run["run_attempt"]
        if run.get("conclusion") in {"success", "skipped", "neutral"}:
            return "run already finished or was canceled"
        jobs, runners = recovery_snapshot(api, path, attempt)
        if attempt != 1 and not unfinished_private_shard(jobs):
            # The watcher can start before the rerun's matrix is listed.
            if run.get("status") == "completed" or backend_matrix(jobs) is not None:
                return "automatic capacity retry budget exhausted"
            time.sleep(POLL_SECONDS)
            continue
        # GitHub can mark the entire run cancelled when a disconnected job
        # times out. Require independent timeout evidence for every cancel.
        if run.get("conclusion") == "cancelled" and (
            run.get("status") != "completed"
            or not confirmed_runner_timeouts(api, jobs, runners)
        ):
            return "unconfirmed cancellation; no retry"
        if job_id is not None and not any(
            job.get("id") == job_id
            and job.get("status") == "completed"
            and infrastructure_failure(job, online_runner_ids(runners))
            for job in jobs
        ):
            return "event does not identify a failed infrastructure job in this attempt"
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
        if (
            job_id is None
            and optional_capacity_finished(jobs)
            and not needs_recovery(jobs, runners, now)
        ):
            return "all optional runner work finished or routed hosted"
        if needs_recovery(jobs, runners, now):
            # Recheck immediately before every mutation: a new PR push or a
            # user cancellation must not be undone by an old watchdog.
            fresh = api.request(path)
            if fresh.get("run_attempt") != attempt or not current_trusted_run(
                api, fresh
            ):
                return "run superseded before recovery"
            latest_jobs, latest_runners = recovery_snapshot(api, path, attempt)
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
                if fresh.get("conclusion") == "cancelled":
                    if run.get("conclusion") != "cancelled":
                        return "run canceled during recovery"
                elif fresh.get("conclusion") not in {"failure", "timed_out"}:
                    return "run finished before recovery"
            else:
                # GitHub only offers whole-run cancellation. Leave an active
                # review submission intact and let completion trigger recovery.
                if any(
                    job.get("status") == "in_progress"
                    and job.get("name", "").split(" / ")[0] == "review"
                    for job in latest_jobs
                ):
                    return "review in progress; defer recovery to workflow completion"
                api.request(f"{path}/cancel", method="POST")
                cancel_deadline = time.monotonic() + CANCEL_SECONDS
                while time.monotonic() < cancel_deadline:
                    fresh = api.request(path)
                    if fresh.get("run_attempt") != attempt or not current_trusted_run(
                        api, fresh
                    ):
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
                fresh.get("run_attempt") != attempt
                or not current_trusted_run(api, fresh)
                or fresh.get("status") != "completed"
            ):
                return "run changed before retry"
            if fresh.get("conclusion") not in {"cancelled", "failure", "timed_out"}:
                return "run no longer needs retry"
            latest_jobs, latest_runners = recovery_snapshot(api, path, attempt)
            if unrelated_failure(latest_jobs, latest_runners):
                return "completed failure appeared during cancellation; no retry"
            if run.get("conclusion") == "cancelled" and not confirmed_runner_timeouts(
                api, latest_jobs, latest_runners
            ):
                return "runner timeout no longer confirmed; no retry"
            api.request(f"{path}/rerun-failed-jobs", method="POST")
            return "requested one retry of failed/canceled jobs"
        if run.get("status") == "completed":
            return "completed without evidence of unavailable runners"
        time.sleep(POLL_SECONDS)
    return "watch deadline reached; no mutation"


def main() -> None:
    """Entrypoint used only by the trusted default-branch watchdog workflow."""
    api = GitHub(os.environ["GITHUB_REPOSITORY"])
    try:
        run_id = int(os.environ["CI_RUN_ID"])
        job_id = int(os.environ["CI_JOB_ID"]) if os.environ.get("CI_JOB_ID") else None
        if run_id <= 0 or (job_id is not None and job_id <= 0):
            raise ValueError("Invalid run or job ID")
        outcome = recover(api, run_id, job_id)
    except (ApiError, KeyError, TypeError, ValueError) as exc:
        # No raw API output, logs, tokens or PR-controlled text in logs.
        print(f"Recovery stopped safely ({type(exc).__name__}); no further action")
        raise SystemExit(1) from None
    print(outcome)


if __name__ == "__main__":
    main()
