"""Ensure full receipts cannot accept incomplete or skipped coverage."""

import copy
import json
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from ci_receipt import (  # noqa: E402
    ALWAYS,
    JOB_PATHS,
    SCANNERS,
    fetch_jobs,
    timings,
    validate,
)
from ci_refresh_durations import read_durations  # noqa: E402


def needs(*, nightly: bool = False) -> dict:
    """Produce a complete synthetic full-gate result."""
    result = {job: {"result": "success"} for job in ALWAYS | SCANNERS | set(JOB_PATHS)}
    result["changes"]["outputs"] = {output: "true" for output in JOB_PATHS.values()}
    if not nightly:
        result["changes"]["outputs"]["windows"] = "false"
        for job in ("test-cli-windows", "leaf-windows"):
            result[job]["result"] = "skipped"
    return result


@pytest.mark.parametrize("state", ["skipped", "failure", "cancelled", ""])
@pytest.mark.parametrize("job", sorted(ALWAYS | SCANNERS | set(JOB_PATHS)))
def test_full_gate_rejects_every_missing_or_red_suite(job: str, state: str) -> None:
    """Even a successful aggregate must account for each expected test suite."""
    result = needs(nightly=True)
    result[job]["result"] = state
    with pytest.raises(ValueError):
        validate(result, "workflow_dispatch")


@pytest.mark.parametrize(
    "event", ["pull_request", "push", "merge_group", "workflow_dispatch"]
)
def test_windows_skips_are_expected_outside_the_nightly(event: str) -> None:
    """Non-nightly CI remains green and unexpected Windows results fail closed."""
    result = needs()
    if event in {"push", "pull_request"}:
        for scanner in SCANNERS:
            result[scanner]["result"] = "skipped"
    validate(result, event)
    result["test-cli-windows"]["result"] = "failure"
    with pytest.raises(
        ValueError, match="test-cli-windows: expected skipped, got failure"
    ):
        validate(result, event)


def test_only_explicit_irrelevant_paths_allow_a_skip() -> None:
    """A missing or malformed selector output cannot explain skipped tests."""
    result = needs()
    validate(result, "merge_group")
    result["changes"]["outputs"]["frontend"] = "false"
    result["test-frontend"]["result"] = "skipped"
    validate(result, "merge_group")
    result["changes"]["outputs"]["frontend"] = "unknown"
    with pytest.raises(ValueError):
        validate(result, "merge_group")


def test_pick_runner_skips_when_no_backend_or_frontend_tests_run() -> None:
    """A PR touching neither backend nor frontend skips pick-runner in ci.yml."""
    result = needs()
    result["changes"]["outputs"].update(backend="false", frontend="false")
    for job, path in JOB_PATHS.items():
        if path in {"backend", "frontend"}:
            result[job]["result"] = "skipped"
    for job in SCANNERS:
        result[job]["result"] = "skipped"
    result["pick-runner"]["result"] = "skipped"
    validate(result, "pull_request")
    result["pick-runner"]["result"] = "success"
    with pytest.raises(ValueError, match="pick-runner: expected skipped, got success"):
        validate(result, "pull_request")


@pytest.mark.parametrize("selected", ["backend", "frontend"])
def test_pick_runner_required_when_one_test_suite_is_selected(selected: str) -> None:
    """Either selected suite independently requires a runner."""
    result = needs()
    unselected = "frontend" if selected == "backend" else "backend"
    result["changes"]["outputs"][unselected] = "false"
    for job, path in JOB_PATHS.items():
        if path == unselected:
            result[job]["result"] = "skipped"
    for job in SCANNERS:
        result[job]["result"] = "skipped"
    validate(result, "pull_request")
    result["pick-runner"]["result"] = "skipped"
    with pytest.raises(ValueError, match="pick-runner: expected success, got skipped"):
        validate(result, "pull_request")


def test_identical_input_results_only_cover_normal_pr_skips() -> None:
    """Keep merge queue validation fresh and reject any actual test failure."""
    result = needs()
    result["changes"]["outputs"].update(
        full="false",
        evidence_backend="https://github.com/example/project/actions/runs/10/attempts/2",
    )
    result["full-codeql"]["result"] = "skipped"
    result["full-secret-scan"]["result"] = "skipped"
    result["full-zizmor"]["result"] = "skipped"
    result["test-backend"]["result"] = "skipped"
    result["test-backend-coverage"]["result"] = "skipped"
    validate(result, "pull_request")
    for event, fork in [("merge_group", False), ("pull_request", True)]:
        with pytest.raises(ValueError, match="fresh validation"):
            validate(result, event, fork=fork)
    result["test-backend"]["result"] = "failure"
    with pytest.raises(ValueError, match="expected skipped, got failure"):
        validate(result, "pull_request")


def test_gate_inventory_matches_the_workflow() -> None:
    """Adding a suite without including it in the required gate must fail."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    coverage = "test-backend-coverage"
    assert set(jobs["ci"]["needs"]) | {coverage} == ALWAYS | SCANNERS | set(JOB_PATHS)
    assert coverage not in jobs
    validator = next(
        step for step in jobs["ci"]["steps"] if "COVERAGE_RESULT" in step.get("env", {})
    )
    assert validator["env"]["COVERAGE_RESULT"] == "${{ steps.coverage.outcome }}"
    assert coverage in validator["run"]
    early_jobs = {
        "backend-plan",
        "test-backend",
        "test-frontend",
        "requirements-resolve",
        "leaf-claude-org-plugin",
    }
    for job in set(JOB_PATHS) - {coverage}:
        assert ("fast" in jobs[job]["needs"]) == (job not in early_jobs)
    assert jobs["pick-runner"]["needs"] == ["changes", "backend-plan"]
    assert "fast" in jobs["ci"]["needs"]
    assert "fast" in jobs["review"]["needs"]


def test_timing_receipts_keep_runner_classes_and_queue_separate() -> None:
    """Averages across unlike runner classes would hide host contention."""
    job = {
        "id": 1,
        "name": "Backend Tests (1/18)",
        "conclusion": "success",
        "created_at": "2026-01-01T00:00:00Z",
        "started_at": "2026-01-01T00:01:00Z",
        "completed_at": "2026-01-01T00:03:00Z",
        "labels": ["self-hosted"],
    }
    hosted = copy.deepcopy(job)
    hosted.update(id=2, labels=["ubuntu-24.04"])
    receipt = timings([job, hosted])
    assert receipt["jobs"][0]["queue_seconds"] == 60
    assert receipt["jobs"][0]["execution_seconds"] == 120
    assert set(receipt["shard_max_over_median"]) == {"self-hosted", "github-hosted"}


def test_duration_refresh_rejects_partial_failures_and_duplicates(
    tmp_path: Path,
) -> None:
    """Failed execution and duplicate nodes must not distort shard weights."""
    (tmp_path / "test_example.py").write_text("pass\n")
    report = tmp_path / "result.xml"
    report.write_text(
        '<testsuite><testcase classname="test_example" name="test_one" time="1.5"/></testsuite>'
    )
    assert read_durations([report], tmp_path) == {"test_example.py::test_one": 1.5}
    # A new test in a split file runs in each owning shard; keep the longest.
    slower = tmp_path / "slower.xml"
    slower.write_text(
        '<testsuite><testcase classname="test_example" name="test_one" time="2.5"/></testsuite>'
    )
    assert read_durations([report, slower], tmp_path) == {
        "test_example.py::test_one": 2.5
    }
    report.write_text(
        '<testsuite><testcase classname="test_example" name="test_one" time="1.5"><failure/></testcase></testsuite>'
    )
    with pytest.raises(ValueError, match="successful"):
        read_durations([report], tmp_path)


def test_fork_prs_may_skip_the_secret_bound_claude_leaf() -> None:
    """The live-SDK leaf needs secrets and skips on forks; only forks may skip."""
    result = needs()
    for scanner in SCANNERS:
        result[scanner]["result"] = "skipped"  # separate every-PR workflows
    result["leaf-claude"]["result"] = "skipped"
    validate(result, "pull_request", fork=True)
    with pytest.raises(ValueError):
        validate(result, "pull_request")


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError("GitHub GET jobs failed (403)"),
        subprocess.TimeoutExpired(["gh"], 45),
        json.JSONDecodeError("bad", "<html>", 0),
        KeyError("jobs"),
    ],
)
def test_timing_fetch_failure_does_not_gate_the_aggregate(failure: Exception) -> None:
    """An unreadable jobs API leaves an incomplete receipt, not a red CI check."""

    class Failing:
        def pages(self, path: str, key: str = "") -> list:
            raise failure

    jobs, error = fetch_jobs(Failing(), "1")  # type: ignore[arg-type]
    assert jobs == []
    assert error
    assert timings(jobs)["jobs"] == []


def test_main_requires_settled_codeql_and_workflow_audit() -> None:
    """The immediate Secret Scan is the only scanner skipped in settled CI."""
    result = needs()
    result["full-secret-scan"]["result"] = "skipped"
    validate(result, "push", main_push=True)
    for scan in ("full-codeql", "full-zizmor"):
        result[scan]["result"] = "skipped"
        with pytest.raises(ValueError, match=f"{scan}: expected success"):
            validate(result, "push", main_push=True)
        result[scan]["result"] = "success"
