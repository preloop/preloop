"""Exercise watchdog decisions and mutations with synthetic GitHub responses."""

from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
import yaml

from tests.ci_workflow import REPO_ROOT, load_ci_jobs

_SPEC = importlib.util.spec_from_file_location(
    "ci_hosted_recovery", REPO_ROOT / "scripts" / "ci_hosted_recovery.py"
)
assert _SPEC is not None and _SPEC.loader is not None
recovery = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(recovery)


def run(**extra: Any) -> dict:
    return {
        "name": "CI",
        "path": ".github/workflows/ci.yml",
        "run_attempt": 1,
        "head_repository": {"full_name": "example/repo"},
        "actor": {"login": "contributor"},
        "head_sha": "current-head",
        "event": "pull_request",
        "pull_requests": [{"number": 7}],
        "status": "in_progress",
        "conclusion": None,
        **extra,
    }


def job(**extra: Any) -> dict:
    return {
        "name": "Backend Tests (1/18)",
        "labels": sorted(recovery.GENERAL_LABELS),
        "status": "queued",
        "conclusion": None,
        "runner_id": 0,
        "created_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
        **extra,
    }


class FakeGitHub:
    repository = "example/repo"

    def __init__(self, runs: list[dict] | None = None) -> None:
        self.runs = runs or [run()]
        self.jobs = [job()]
        self.runners: list[dict] | None = []
        self.mutations: list[str] = []
        self.failure: str | None = None
        self.current_sha = "current-head"

    def request(self, path: str, *, method: str = "GET", **kwargs: Any) -> Any:
        if method == "POST":
            self.mutations.append(path)
        if self.failure and self.failure in path:
            raise recovery.ApiError("synthetic API failure")
        if method == "POST":
            return None
        if path.startswith("pulls/"):
            return {
                "state": "open",
                "head": {
                    "sha": self.current_sha,
                    "repo": {"full_name": self.repository},
                },
            }
        if path == "git/ref/heads/main":
            return {"object": {"sha": self.current_sha}}
        if len(self.runs) > 1:
            return self.runs.pop(0)
        return self.runs[0]

    def pages(self, path: str, key: str, **kwargs: Any) -> list[dict]:
        if key == "jobs":
            return self.jobs
        if self.runners is None:
            raise recovery.ApiError("inventory unavailable")
        return self.runners


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    elapsed = [0]
    monkeypatch.setattr(recovery.time, "monotonic", lambda: elapsed[0])
    monkeypatch.setattr(
        recovery.time,
        "sleep",
        lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds),
    )


@pytest.mark.parametrize(
    ("changes", "runners", "expected"),
    [
        ({}, [], True),
        ({"age_seconds": 0}, [], False),
        ({"status": "in_progress", "runner_id": 10}, [], True),
        (
            {"status": "in_progress", "runner_id": 10},
            [{"id": 10, "status": "online", "busy": True}],
            False,
        ),
        (
            {"status": "completed", "conclusion": "failure", "runner_id": 10},
            [{"id": 10, "status": "offline"}],
            True,
        ),
        (
            {"status": "completed", "conclusion": "failure", "runner_id": 10},
            [{"id": 10, "status": "online"}],
            False,
        ),
        (
            {"status": "completed", "conclusion": "failure", "runner_id": 10},
            None,
            False,
        ),
        ({"status": "completed", "conclusion": "success", "runner_id": 10}, [], False),
        ({"name": "Lint & Format"}, [], False),
        ({"labels": ["ubuntu-24.04"]}, [], False),
        ({"labels": sorted(recovery.GENERAL_LABELS | {"gce-tests-only"})}, [], False),
        # A shard queued on the local pool falls back to hosted the same way.
        ({"labels": sorted(recovery.LOCAL_LABELS)}, [], True),
        # Scale-from-zero labels must work before a runner is registered.
        (
            {"labels": ["self-hosted", "preloop-ci-aws"], "age_seconds": 179},
            None,
            False,
        ),
        ({"labels": ["self-hosted", "preloop-ci-aws"], "age_seconds": 180}, None, True),
        ({"labels": ["self-hosted", "preloop-ci-aws"], "runner_id": 10}, None, True),
        # Older AWS jobs with extra registration labels still recover.
        ({"labels": ["self-hosted", "Linux", "X64", "preloop-ci-aws"]}, [], True),
        ({"labels": ["self-hosted", "Linux", "X64"]}, [], False),
    ],
)
def test_recovery_requires_queue_pressure_or_lost_runner(
    changes: dict, runners: list[dict] | None, expected: bool
) -> None:
    now = datetime.now(timezone.utc)
    changes = dict(changes)
    if "age_seconds" in changes:
        changes["created_at"] = (
            now - timedelta(seconds=changes.pop("age_seconds"))
        ).isoformat()
    assert recovery.needs_recovery([job(**changes)], runners, now) is expected


def aws_job(run_tests: str | None, **extra: Any) -> dict:
    """A completed aws shard whose runner is gone, as it always is afterwards."""
    steps = [{"name": "Install dependencies", "conclusion": "success"}]
    if run_tests is not None:
        steps.append({"name": "Run tests", "conclusion": run_tests})
    return job(
        labels=sorted(recovery.AWS_LABELS),
        status="completed",
        conclusion="failure",
        runner_id=10,
        steps=steps,
        **extra,
    )


OFFLINE = [{"id": 10, "status": "offline"}]


def test_aws_test_failure_is_not_mistaken_for_lost_capacity() -> None:
    """An ephemeral runner is always offline after its job; that is no evidence."""
    failed = aws_job("failure")
    assert (
        recovery.needs_recovery([failed], OFFLINE, datetime.now(timezone.utc)) is False
    )
    assert recovery.unrelated_failure([failed], OFFLINE) is True
    assert recovery.needs_recovery([failed], [], datetime.now(timezone.utc)) is False


@pytest.mark.parametrize("run_tests", [None, "cancelled", "skipped"])
def test_aws_shard_lost_before_tests_concluded_is_recovered(
    run_tests: str | None,
) -> None:
    """A Spot loss mid-run leaves the test step unconcluded: retry hosted once."""
    lost = aws_job(run_tests)
    assert recovery.needs_recovery([lost], OFFLINE, datetime.now(timezone.utc)) is True
    assert recovery.unrelated_failure([lost], OFFLINE) is False


def test_aws_shard_in_progress_on_a_vanished_runner_is_recovered() -> None:
    running = job(
        labels=sorted(recovery.AWS_LABELS), status="in_progress", runner_id=10
    )
    assert (
        recovery.needs_recovery([running], OFFLINE, datetime.now(timezone.utc)) is True
    )


def test_test_failure_stays_visible_when_persistent_runner_is_offline() -> None:
    """A concluded failure stays red even if the runner later drops offline."""
    general = job(status="completed", conclusion="failure", runner_id=10)
    general["steps"] = [{"name": "Run tests", "conclusion": "failure"}]
    assert (
        recovery.needs_recovery([general], OFFLINE, datetime.now(timezone.utc)) is False
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"run_attempt": 2},
        {"actor": {"login": "dependabot[bot]"}},
        {"head_repository": {"full_name": "fork/repo"}},
        {"name": "Other workflow"},
        {"path": ".github/workflows/other.yml"},
        {"event": "workflow_dispatch"},
        {"event": "push", "head_branch": "v1.0.0"},
        {"head_sha": "stale-head"},
        {"status": "completed", "conclusion": "success"},
        {"status": "completed", "conclusion": "cancelled"},
    ],
)
def test_untrusted_stale_retried_and_finished_runs_never_mutate(changes: dict) -> None:
    api = FakeGitHub([run(**changes)])
    recovery.recover(api, 123)
    assert api.mutations == []


@pytest.mark.parametrize(
    "labels", [recovery.GENERAL_LABELS, {"self-hosted", "preloop-ci-aws"}]
)
def test_queued_shard_cancels_then_retries_only_after_confirmation(
    labels: set[str],
) -> None:
    canceled = run(status="completed", conclusion="cancelled")
    api = FakeGitHub([run(), run(), run(), canceled, canceled])
    api.jobs = [job(labels=sorted(labels))]
    api.runners = None
    assert recovery.recover(api, 123) == "requested one retry of failed/canceled jobs"
    assert api.mutations == [
        "actions/runs/123/cancel",
        "actions/runs/123/rerun-failed-jobs",
    ]


def test_main_push_can_recover_without_a_pull_request() -> None:
    active = run(event="push", head_branch="main", pull_requests=[])
    canceled = {**active, "status": "completed", "conclusion": "cancelled"}
    api = FakeGitHub([active, active, canceled, canceled])
    recovery.recover(api, 123)
    assert api.mutations[-1].endswith("rerun-failed-jobs")


def test_failed_shard_with_offline_runner_retries_without_cancel() -> None:
    api = FakeGitHub([run(status="completed", conclusion="failure")])
    api.jobs = [job(status="completed", conclusion="failure", runner_id=10)]
    recovery.recover(api, 123)
    assert api.mutations == ["actions/runs/123/rerun-failed-jobs"]


def test_completed_test_failure_with_online_runner_is_not_retried() -> None:
    api = FakeGitHub([run(status="completed", conclusion="failure")])
    api.jobs = [job(status="completed", conclusion="failure", runner_id=10)]
    api.runners = [{"id": 10, "status": "online"}]
    recovery.recover(api, 123)
    assert api.mutations == []


@pytest.mark.parametrize("stage", [1, 2, 3])
def test_superseded_run_stops_before_next_mutation(stage: int) -> None:
    canceled = run(status="completed", conclusion="cancelled")
    runs = [run(), run(), canceled, canceled]
    runs[stage] = run(head_sha="stale-head")
    api = FakeGitHub(runs)
    recovery.recover(api, 123)
    assert api.mutations == ([] if stage == 1 else ["actions/runs/123/cancel"])


def test_user_cancellation_before_watchdog_cancel_is_not_undone() -> None:
    api = FakeGitHub([run(), run(status="completed", conclusion="cancelled")])
    recovery.recover(api, 123)
    assert api.mutations == []


def test_run_finishing_successfully_during_cancel_is_not_retried() -> None:
    api = FakeGitHub([run(), run(), run(status="completed", conclusion="success")])
    recovery.recover(api, 123)
    assert api.mutations == ["actions/runs/123/cancel"]


@pytest.mark.parametrize("failure", ["/cancel", "/rerun-failed-jobs", "pulls/"])
def test_api_failure_never_continues_mutating(failure: str) -> None:
    canceled = run(status="completed", conclusion="cancelled")
    api = FakeGitHub([run(), run(), canceled, canceled])
    api.failure = failure
    with pytest.raises(recovery.ApiError):
        recovery.recover(api, 123)
    assert api.mutations.count("actions/runs/123/cancel") <= 1
    assert api.mutations.count("actions/runs/123/rerun-failed-jobs") <= 1
    if failure != "/rerun-failed-jobs":
        assert "actions/runs/123/rerun-failed-jobs" not in api.mutations


def test_cancel_deadline_prevents_unconfirmed_retry() -> None:
    api = FakeGitHub()
    assert recovery.recover(api, 123) == "cancellation did not finish; no retry"
    assert api.mutations == ["actions/runs/123/cancel"]


def test_watch_is_bounded_without_mutations() -> None:
    api = FakeGitHub()
    api.jobs = [job(status="in_progress", runner_id=10)]
    api.runners = [{"id": 10, "status": "online"}]
    assert recovery.recover(api, 123) == "watch deadline reached; no mutation"
    assert api.mutations == []


def test_missing_inventory_still_allows_long_queue_recovery() -> None:
    canceled = run(status="completed", conclusion="cancelled")
    api = FakeGitHub([run(), run(), canceled, canceled])
    api.runners = None
    recovery.recover(api, 123)
    assert len(api.mutations) == 2


def test_workflow_uses_trusted_code_and_overrides_cached_routes() -> None:
    """A failed-only rerun must ignore cached routes at every consumer."""
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/ci-hosted-recovery.yml").read_text()
    )
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["jobs"]["recover"]["permissions"] == {
        "contents": "read",
        "actions": "write",
        "checks": "read",
        "pull-requests": "read",
    }
    watcher = workflow["jobs"]["recover"]
    assert watcher["runs-on"] == "ubuntu-24.04"
    assert watcher["steps"][0]["with"]["ref"] == "${{ github.workflow_sha }}"
    assert watcher["steps"][0]["with"]["persist-credentials"] is False
    assert "workflow_run.head_sha" not in str(watcher["steps"])
    assert "run_attempt <= 2" in watcher["if"]
    jobs = load_ci_jobs()
    # Only the approval rerun's own attempt may reuse private routes. The picker
    # does not re-run with failed shards, so their retry has another number.
    private_attempt = (
        "(github.run_attempt == 1 || "
        "(needs.pick-runner.outputs.tests_only == 'true' && "
        "needs.pick-runner.outputs.attempt == github.run_attempt))"
    )
    assert jobs["pick-runner"]["outputs"]["attempt"] == "${{ github.run_attempt }}"
    assert jobs["test-backend"]["runs-on"] == (
        f"${{{{ (fromJSON({private_attempt} && needs.pick-runner.outputs.routes "
        "|| '{}').backend[strategy.job-index] || 'ubuntu-24.04') }}"
    )
    for name, job_def in jobs.items():
        for expr in [job_def.get("runs-on"), *job_def.get("with", {}).values()]:
            if ".outputs.routes" in str(expr):
                if name == "test-backend":
                    continue
                assert "fromJSON(github.run_attempt == 1 && needs." in expr
                assert "ubuntu-24.04" in expr or "fromJSON('[]')" in expr


def test_hosted_only_run_does_not_read_runner_inventory() -> None:
    api = FakeGitHub([run(status="completed", conclusion="failure")])
    api.jobs = [job(labels=["ubuntu-24.04"], status="completed", conclusion="failure")]
    original_pages = api.pages

    def pages(path: str, key: str, **kwargs: Any) -> list[dict]:
        assert key != "runners", "Hosted-only runs need no administrative read"
        return original_pages(path, key, **kwargs)

    api.pages = pages
    recovery.recover(api, 123)
    assert api.mutations == []


def test_api_uses_inventory_token_only_for_read_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    seen = []

    def request(command: list[str], **kwargs: Any) -> Any:
        seen.append((command, kwargs["env"]["GH_TOKEN"]))
        assert kwargs["timeout"] == 20
        return SimpleNamespace(returncode=0, stdout="{}")

    monkeypatch.setenv("GH_TOKEN", "synthetic-actions-token")
    monkeypatch.setenv("RUNNER_READ_TOKEN", "synthetic-read-only-token")
    monkeypatch.setattr(recovery.subprocess, "run", request)
    api = recovery.GitHub("example/repo")
    api.request("actions/runners", inventory=True)
    api.request("actions/runs/123/cancel", method="POST")
    assert [token for _, token in seen] == [
        "synthetic-read-only-token",
        "synthetic-actions-token",
    ]
    assert seen[1][0][3] == "POST"


def test_inventory_pagination_includes_later_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = recovery.GitHub("example/repo")
    paths = []

    def request(path: str, **kwargs: Any) -> dict:
        paths.append(path)
        assert kwargs["inventory"] is True
        return {
            "runners": [{"id": n} for n in range(100)]
            if len(paths) == 1
            else [{"id": 100}]
        }

    monkeypatch.setattr(api, "request", request)
    assert len(api.pages("actions/runners", "runners", inventory=True)) == 101
    assert paths[-1].endswith("page=2")


@pytest.mark.parametrize("failed_name", ["Backend Tests (2/2)", "Frontend Tests"])
def test_mixed_queue_and_completed_failure_does_not_retry(failed_name: str) -> None:
    api = FakeGitHub()
    api.jobs = [
        job(
            name="Backend Tests (1/2)"
            if failed_name.endswith("(2/2)")
            else "Backend Tests (1/1)"
        ),
        job(
            name=failed_name,
            labels=["ubuntu-24.04"],
            status="completed",
            conclusion="failure",
            runner_id=20,
        ),
    ]
    assert (
        recovery.recover(api, 123)
        == "completed failure needs investigation; no capacity retry"
    )
    assert api.mutations == []


def test_stalled_aws_queue_is_canceled_even_with_a_failed_test() -> None:
    canceled = run(status="completed", conclusion="cancelled")
    api = FakeGitHub([run(), run(), canceled])
    api.jobs = [
        job(labels=["self-hosted", "preloop-ci-aws"]),
        job(
            name="Backend Tests (2/18)",
            labels=["ubuntu-24.04"],
            status="completed",
            conclusion="failure",
            runner_id=20,
        ),
    ]
    assert "canceled stalled AWS capacity" in recovery.recover(api, 123)
    assert api.mutations == ["actions/runs/123/cancel"]


def test_failed_job_in_partial_matrix_keeps_watching_for_aws() -> None:
    canceled = run(status="completed", conclusion="cancelled")
    api = FakeGitHub([run(), run(), run(), canceled])
    failed = job(
        name="Backend Tests (1/2)",
        labels=["ubuntu-24.04"],
        status="completed",
        conclusion="failure",
    )
    stalled = job(name="Backend Tests (2/2)", labels=["self-hosted", "preloop-ci-aws"])
    snapshots = iter([[failed], [failed, stalled], [failed, stalled]])
    api.pages = lambda path, key, **kwargs: next(snapshots)
    assert "canceled stalled AWS capacity" in recovery.recover(api, 123)
    assert api.mutations == ["actions/runs/123/cancel"]


def test_failure_appearing_during_cancellation_is_not_retried() -> None:
    canceled = run(status="completed", conclusion="cancelled")
    api = FakeGitHub([run(), run(), canceled, canceled])
    original_pages = api.pages
    reads = [0]

    def pages(path: str, key: str, **kwargs: Any) -> list[dict]:
        if key == "jobs":
            reads[0] += 1
            if reads[0] >= 3:
                return [
                    job(
                        status="completed",
                        conclusion="failure",
                        labels=["ubuntu-24.04"],
                        runner_id=20,
                    )
                ]
        return original_pages(path, key, **kwargs)

    api.pages = pages
    assert (
        recovery.recover(api, 123)
        == "completed failure appeared during cancellation; no retry"
    )
    assert api.mutations == ["actions/runs/123/cancel"]


def test_recovery_handles_matrix_size_changes() -> None:
    from tests.test_github_ci_backend_shards import BACKEND_TEST_SPLITS

    for size in (BACKEND_TEST_SPLITS, BACKEND_TEST_SPLITS + 1):
        candidate = job(name=f"Backend Tests (1/{size})")
        assert recovery.needs_recovery([candidate], [], datetime.now(timezone.utc))


def test_capacity_recovering_before_cancel_does_not_interrupt_work() -> None:
    api = FakeGitHub()
    original_pages = api.pages
    reads = [0]

    def pages(path: str, key: str, **kwargs: Any) -> list[dict]:
        if key == "jobs":
            reads[0] += 1
            if reads[0] >= 2:
                return [job(status="completed", conclusion="success", runner_id=10)]
        return original_pages(path, key, **kwargs)

    api.pages = pages
    assert recovery.recover(api, 123) == "capacity recovered before cancellation"
    assert api.mutations == []


def test_hosted_only_matrix_releases_watchdog_runner_immediately() -> None:
    api = FakeGitHub()
    api.jobs = [
        job(name=f"Backend Tests ({i}/18)", labels=["ubuntu-24.04"])
        for i in range(1, 19)
    ]
    assert (
        recovery.recover(api, 123)
        == "all optional runner work finished or routed hosted"
    )
    assert api.mutations == []


def test_partial_hosted_snapshot_does_not_end_watch_early() -> None:
    assert not recovery.optional_capacity_finished([job(labels=["ubuntu-24.04"])])
    assert not recovery.optional_capacity_finished([])


def test_watch_continues_until_last_optional_shard_finishes() -> None:
    jobs = [
        job(name=f"Backend Tests ({i}/18)", labels=["ubuntu-24.04"])
        for i in range(1, 18)
    ]
    jobs.append(job(name="Backend Tests (18/18)", status="in_progress"))
    assert not recovery.optional_capacity_finished(jobs)
    jobs[-1].update(status="completed", conclusion="failure")
    assert not recovery.optional_capacity_finished(jobs)
    jobs[-1].update(conclusion="success")
    assert recovery.optional_capacity_finished(jobs)


def test_unknown_labels_do_not_prove_hosted_routing() -> None:
    assert not recovery.optional_capacity_finished(
        [job(name="Backend Tests (1/1)", labels=[])]
    )


def test_oversized_job_name_total_does_not_allocate_a_matrix() -> None:
    assert not recovery.optional_capacity_finished(
        [job(name="Backend Tests (1/1000000000)", labels=["ubuntu-24.04"])]
    )


def test_disk_preflight_failure_recovers_without_retrying_test_failures() -> None:
    """Only a failed reserve check before tests is an infrastructure retry."""
    disk = job(
        status="completed",
        conclusion="failure",
        runner_id=1,
        steps=[
            {"name": "Check runner disk reserve", "conclusion": "failure"},
            {"name": "Run tests", "conclusion": "skipped"},
        ],
    )
    assert recovery.needs_recovery([disk], None, datetime.now(timezone.utc))
    assert not recovery.unrelated_failure([disk], None)
    disk["steps"][-1]["conclusion"] = "failure"
    assert not recovery.disk_preflight_failed(disk)
    assert recovery.unrelated_failure([disk], None)


def test_recovery_no_longer_starts_for_every_requested_run() -> None:
    """Only assigned capacity and failed completion events need a listener."""
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/ci-hosted-recovery.yml").read_text()
    )
    events = workflow.get("on", workflow.get(True))
    assert events["workflow_run"]["types"] == ["completed"]
    assert "workflow_dispatch" in events
    assert "recover-capacity" not in load_ci_jobs()
    assert (
        "ci-hosted-recovery.yml"
        not in (REPO_ROOT / ".github/workflows/ci.yml").read_text()
    )


def test_completed_approval_rerun_recovers_a_lost_private_shard_once() -> None:
    """The completion listener also covers attempt 2, without a waiting job."""
    done = run(status="completed", conclusion="failure", run_attempt=2)
    api = FakeGitHub([done])
    api.runners = []
    api.jobs = [
        job(
            labels=["self-hosted", "preloop-ci", "ci-slot-05"],
            runner_id=9,
            status="completed",
            conclusion="failure",
            steps=[],
        )
    ]
    recovery.recover(api, 123)
    assert api.mutations == ["actions/runs/123/rerun-failed-jobs"]
    api = FakeGitHub([{**done, "run_attempt": 3}])
    api.runners = []
    api.jobs = [job(labels=["ubuntu-24.04"], status="completed", conclusion="failure")]
    recovery.recover(api, 123)
    assert api.mutations == []


@pytest.mark.parametrize("pool", ["", "aws", "dip", "local", "asg"])
def test_new_pool_queue_is_left_available_for_capacity(pool: str) -> None:
    """Saturation should not cancel work queued for a matching runner."""
    labels = ["self-hosted", "preloop-ci"]
    if pool:
        labels.append(f"preloop-ci-pool-{pool}")
    queued = job(labels=labels, status="queued")
    assert recovery.self_hosted_backend(queued)
    assert not recovery.needs_recovery([queued], [], datetime.now(timezone.utc))


@pytest.mark.parametrize(
    ("failed_step", "should_retry"),
    [
        ("Initialize containers", True),
        ("Set up job", True),
        ("Run browser tests", False),
        ("Production build", False),
    ],
)
def test_completed_job_webhook_only_recovers_infrastructure(
    failed_step: str,
    should_retry: bool,
) -> None:
    """Only verified infrastructure metadata may interrupt a running attempt."""
    active = run()
    canceled = run(status="completed", conclusion="cancelled")
    api = FakeGitHub([active, active, canceled, canceled])
    api.jobs = [
        job(
            id=456,
            name="Frontend Tests",
            labels=["ubuntu-24.04"],
            status="completed",
            conclusion="failure",
            steps=[{"name": failed_step, "conclusion": "failure"}],
        )
    ]
    recovery.recover(api, 123, 456)
    assert api.mutations == (
        [
            "actions/runs/123/cancel",
            "actions/runs/123/rerun-failed-jobs",
        ]
        if should_retry
        else []
    )


def lost_shard(**extra: Any) -> dict:
    """Return a shard whose private runner vanished before its tests ended."""
    return job(
        labels=sorted(recovery.UNIFORM_LABELS),
        status="completed",
        conclusion="failure",
        runner_id=10,
        **extra,
    )


def test_approval_rerun_recovers_a_lost_private_shard_once() -> None:
    """Attempt two used private capacity; its hosted retry is never retried."""
    failed = run(run_attempt=2, status="completed", conclusion="failure")
    api = FakeGitHub([failed])
    api.jobs = [lost_shard(name="Backend Tests (1/1)")]
    assert recovery.recover(api, 123) == "requested one retry of failed/canceled jobs"
    assert api.mutations == ["actions/runs/123/rerun-failed-jobs"]

    retried = FakeGitHub([{**failed, "run_attempt": 3}])
    retried.jobs = [
        lost_shard(name="Backend Tests (1/2)") | {"conclusion": "success"},
        job(
            name="Backend Tests (2/2)",
            labels=["ubuntu-24.04"],
            status="completed",
            conclusion="failure",
            steps=[{"name": "Initialize containers", "conclusion": "failure"}],
        ),
    ]
    assert recovery.recover(retried, 123) == (
        "automatic capacity retry budget exhausted"
    )
    assert retried.mutations == []


def test_approval_rerun_does_not_retry_a_test_failure() -> None:
    api = FakeGitHub([run(run_attempt=2, status="completed", conclusion="failure")])
    api.jobs = [lost_shard(steps=[{"name": "Run tests", "conclusion": "failure"}])]
    recovery.recover(api, 123)
    assert api.mutations == []


def test_approval_rerun_watcher_waits_for_the_matrix() -> None:
    """The watcher can start before GitHub lists the rerun's shards."""
    api = FakeGitHub([run(run_attempt=2)])
    api.jobs = [job(name="Plan backend shards", labels=["ubuntu-24.04"])]
    assert recovery.recover(api, 123) == "watch deadline reached; no mutation"
    assert api.mutations == []


@pytest.mark.parametrize(
    "extra",
    [{"run_attempt": 2}, {"head_repository": {"full_name": "example/fork"}}],
)
def test_job_webhook_cannot_retry_a_fork_or_a_second_attempt(extra: dict) -> None:
    """The trusted run and first-attempt gates apply to webhook delivery too."""
    api = FakeGitHub([run(**extra)])
    api.jobs = [job(id=456, status="completed", conclusion="failure", runner_id=9)]
    recovery.recover(api, 123, 456)
    assert api.mutations == []


def test_workflow_job_relay_passes_only_ids_to_the_recovery_script() -> None:
    """Relay data reaches the trusted script as environment variables."""
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/ci-hosted-recovery.yml").read_text()
    )
    events = workflow.get("on", workflow.get(True))
    assert events["repository_dispatch"]["types"] == ["ci-infrastructure-job-failed"]
    step = workflow["jobs"]["recover"]["steps"][-1]
    assert "github.event.client_payload.job_id" in step["env"]["CI_JOB_ID"]
    assert "github.event.client_payload.run_id" in step["env"]["CI_RUN_ID"]
    assert step["run"] == "python3 scripts/ci_hosted_recovery.py"


@pytest.mark.parametrize("online", [True, False])
def test_lost_fast_runner_with_cancelled_step_and_failed_gate(online: bool) -> None:
    api = FakeGitHub([run(status="completed", conclusion="failure")])
    api.runners = [{"id": 10, "status": "online"}] if online else []
    api.jobs = [
        job(
            name="Lint & Format",
            labels=["self-hosted", "preloop-ci"],
            runner_id=10,
            status="completed",
            conclusion="cancelled",
            steps=[{"status": "in_progress"}],
        ),
        job(
            name="CI Fast",
            labels=["ubuntu-24.04"],
            status="completed",
            conclusion="failure",
            steps=[{"name": "Require complete fast checks", "conclusion": "failure"}],
        ),
    ]
    recovery.recover(api, 123)
    assert api.mutations == ([] if online else ["actions/runs/123/rerun-failed-jobs"])


def test_recovery_leaves_active_review_intact() -> None:
    api = FakeGitHub()
    api.jobs.append(
        job(name="review / trigger", labels=["ubuntu-24.04"], status="in_progress")
    )
    assert "review in progress" in recovery.recover(api, 123)
    assert not api.mutations


@pytest.mark.parametrize(
    "steps",
    [[], [{"status": "in_progress"}, {"conclusion": "failure", "name": "Lint"}]],
)
def test_cancelled_job_without_clear_loss_is_not_retried(steps: list[dict]) -> None:
    lost = job(
        labels=["self-hosted", "preloop-ci"],
        runner_id=10,
        status="completed",
        conclusion="cancelled",
        steps=steps,
    )
    assert not recovery.infrastructure_failure(lost, set())


@pytest.mark.parametrize("kind", ["timeout", "manual", "mixed", "unknown", "online"])
def test_cancelled_workflow_requires_all_offline_job_timeouts(kind: str) -> None:
    api = FakeGitHub([run(status="completed", conclusion="cancelled")])
    api.jobs = [
        job(
            id=456,
            name="Requirements Resolve",
            labels=["self-hosted", "preloop-ci"],
            status="completed",
            conclusion="cancelled",
            runner_id=10,
            steps=[{"status": "in_progress"}],
        )
    ]
    if kind == "online":
        api.runners = [{"id": 10, "status": "online"}]
    if kind == "mixed":
        api.jobs.append(job(id=457, status="completed", conclusion="cancelled"))
    request = api.request

    def annotated(path: str, **kwargs: Any) -> Any:
        if path == "check-runs/456/annotations":
            if kind == "unknown":
                return []
            message = "The job has exceeded the maximum execution time of 10m0s"
            return [
                {
                    "message": "The operation was canceled."
                    if kind == "manual"
                    else message
                }
            ]
        return request(path, **kwargs)

    api.request = annotated
    recovery.recover(api, 123)
    assert api.mutations == (
        ["actions/runs/123/rerun-failed-jobs"] if kind == "timeout" else []
    )


def test_fast_dependency_names_match_workflow() -> None:
    jobs = load_ci_jobs()
    assert recovery.FAST_DEPENDENCIES == {
        jobs[name]["name"] for name in jobs["fast"]["needs"]
    }
    assert jobs["fast"]["name"] == "CI Fast"
    assert jobs["fast"]["steps"][0]["name"] == "Require complete fast checks"
