"""Verify the CI workflow routes Linux batches through the shared picker."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from collections import Counter
from pathlib import Path

import pytest
import yaml

from tests.ci_workflow import REPO_ROOT, load_ci_jobs, step_script

PICKER = REPO_ROOT / ".github/scripts/pick_runners.py"
CANARY = REPO_ROOT / ".github/workflows/ci-aws-backend-canary.yml"
TEST_JOBS = ("test-backend", "test-frontend", "test-runtime-plugins")
RECLAIM_STEP = "Reclaim self-hosted workspace ownership"

spec = importlib.util.spec_from_file_location("pick_runners", PICKER)
assert spec and spec.loader
picker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(picker)


@pytest.mark.parametrize(
    ("setting", "cpus", "configured", "effective"),
    [
        ("", 8, 4, 4),
        ("", 2, 4, 2),
        ("1", 4, 1, 1),
        ("4", 4, 4, 4),
        ("8", 4, 8, 4),
        ("16", 20, 16, 16),
        ("0", 8, 4, 4),
        ("17", 8, 4, 4),
        ("2.5", 8, 4, 4),
        ("auto", 1, 4, 1),
    ],
)
def test_self_hosted_shard_worker_count(
    tmp_path: Path, setting: str, cpus: int, configured: int, effective: int
) -> None:
    """Cap validated worker counts at the runner's available CPUs."""
    backend = load_ci_jobs()["test-backend"]
    step = next(s for s in backend["steps"] if s.get("id") == "shard-workers")
    assert step["if"] == "runner.environment == 'self-hosted'"
    assert step["env"]["CI_LOCAL_SHARD_WORKERS"] == "${{ vars.CI_LOCAL_SHARD_WORKERS }}"

    nproc = tmp_path / "nproc"
    nproc.write_text(
        "#!/bin/sh\n"
        'test -z "${OMP_NUM_THREADS+x}${OMP_THREAD_LIMIT+x}" || exit 1\n'
        f"echo {cpus}\n"
    )
    nproc.chmod(0o755)
    output = tmp_path / "output"
    result = subprocess.run(
        [step["shell"], "-eo", "pipefail", "-c", step["run"]],
        env=dict(
            os.environ,
            PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            OMP_NUM_THREADS=backend["env"]["OMP_NUM_THREADS"],
            OMP_THREAD_LIMIT="1",
            CI_LOCAL_SHARD_WORKERS=setting,
            GITHUB_OUTPUT=str(output),
        ),
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    assert output.read_text() == f"count={effective}\n"
    assert result.stdout == (
        f"Backend shard workers: configured={configured}, effective={effective} "
        f"(available CPUs: {cpus})\n"
    )


def test_aws_canary_is_manual_on_main_and_runs_the_backend_shard() -> None:
    workflow = yaml.safe_load(CANARY.read_text())
    assert set(workflow.get("on", workflow.get(True))) == {"workflow_dispatch"}
    assert list(workflow["jobs"]) == ["backend"]
    canary = workflow["jobs"]["backend"]
    assert canary["if"] == (
        "github.repository == 'preloop/preloop' && github.ref == 'refs/heads/main'"
    )
    assert canary["runs-on"] == ["self-hosted", "preloop-ci-aws"]
    steps = {step.get("name"): step for step in canary["steps"]}
    assert steps["Set up Python"]["uses"] == "$/.github/actions/setup-ci-python"
    assert (
        steps["Install dependencies"]["uses"]
        == "$/.github/actions/install-ci-python-deps"
    )
    assert "plan --budget" in step_script(canary, "Plan backend shards")
    run_tests = next(s for s in canary["steps"] if s.get("name") == "Run tests")
    assert run_tests["env"]["SHARD_GROUP"] == "${{ steps.plan.outputs.canary_group }}"
    for name in (
        "Prepare Postgres",
        "Initialize database",
        "Run tests",
        "Check subscription aggregates with current SQLAlchemy",
        "Drop CI database",
    ):
        assert steps[name]["run"] == step_script(load_ci_jobs()["test-backend"], name)


@pytest.mark.parametrize("result", ["measured", "no test step", "api error"])
def test_aws_canary_reports_available_timings(tmp_path: Path, result: str) -> None:
    steps: list[dict[str, str]] = []
    run_job = {
        "name": "AWS backend shard canary",
        "created_at": "2026-12-04T22:00:00Z",
        "started_at": "2026-12-04T22:01:00Z",
        "steps": steps,
    }
    queue, setup, tests = "60 s", "unavailable", "unavailable"
    if result == "measured":
        steps.append(
            {
                "name": "Run tests",
                "started_at": "2026-12-04T22:02:30Z",
                "completed_at": "2026-12-04T22:13:30Z",
                "conclusion": "success",
            }
        )
        setup, tests = "90 s", "660 s"
    payload = tmp_path / "jobs.json"
    payload.write_text(json.dumps({"jobs": [run_job]}))
    gh = tmp_path / "gh"
    if result == "api error":
        gh.write_text("#!/bin/sh\nexit 1\n")
        queue = "unavailable"
    else:
        gh.write_text('#!/bin/sh\ncat "$JOBS_FIXTURE"\n')
    gh.chmod(0o755)
    summary = tmp_path / "summary"
    canary = yaml.safe_load(CANARY.read_text())["jobs"]["backend"]
    script = step_script(canary, "Print queue, setup and test times")
    proc = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", script],
        env=dict(
            os.environ,
            PATH=f"{tmp_path}:{os.environ['PATH']}",
            JOBS_FIXTURE=str(payload),
            GITHUB_REPOSITORY="example/repo",
            GITHUB_RUN_ID="123",
            GITHUB_RUN_ATTEMPT="1",
            GITHUB_STEP_SUMMARY=str(summary),
            GH_TOKEN="synthetic",
        ),
        text=True,
        capture_output=True,
        timeout=15,
        check=True,
    )
    assert summary.read_text() == f"- Queue {queue}\n- Setup {setup}\n- Tests {tests}\n"
    assert ("::warning::" in proc.stdout) == (result == "api error")


def test_helm_checks_install_pinned_helm_before_rendering() -> None:
    """Use the pinned Helm version rather than the runner image default."""
    steps = load_ci_jobs()["helm-lint"]["steps"]
    setup_index = next(
        index for index, step in enumerate(steps) if step.get("name") == "Set up Helm"
    )
    setup = steps[setup_index]
    assert setup["uses"] == (
        "azure/setup-helm@2f5e7bc67f1f9972ab16657bb795f36d8f04de0e"
    )
    assert setup["with"]["version"] == "v3.19.0"
    assert setup_index < next(
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Helm render checks (chart lint + CNPG backup wiring)"
    )


def test_ci_aggregator_fails_when_pick_runner_fails() -> None:
    """A crashed pick must not read as a path-filter skip on the required check."""
    aggregator = load_ci_jobs()["ci"]
    assert "pick-runner" in aggregator["needs"]
    step = next(s for s in aggregator["steps"] if "CI_NEEDS" in s.get("env", {}))
    assert step["env"]["CI_NEEDS"] == "${{ toJSON(needs) }}"
    assert "python3 scripts/ci_receipt.py" in step["run"]


def test_workspace_reclaim_runs_before_checkout_on_self_hosted_only() -> None:
    """Root-owned residue in _work must be fixed before checkout, and sudo
    is only ever non-interactive (``sudo -n``), behind a ``sudo -n true``
    probe, so a VM without passwordless sudo falls back to docker."""
    steps = load_ci_jobs()["test-backend"]["steps"]
    assert steps[0].get("name") == RECLAIM_STEP
    checkout_index = next(
        i for i, step in enumerate(steps) if "actions/checkout@" in step.get("uses", "")
    )
    assert checkout_index > 0
    reclaim = steps[0]
    assert reclaim.get("if") == "runner.environment == 'self-hosted'"
    script = reclaim["run"]
    assert 'dirname "$RUNNER_TEMP"' in script
    assert "if sudo -n true" in script
    assert "sudo " not in script.replace("sudo -n", "")
    assert "pgvector/pgvector:pg16" in script
    # Both ownership probes tolerate find errors, so an unreadable path
    # cannot hide a foreign-owned one from the re-check.
    probes = [line for line in script.splitlines() if "find " in line]
    assert len(probes) == 2
    assert all("|| true" in line for line in probes)


def test_root_only_steps_are_gated_to_the_github_image() -> None:
    """sudo/apt steps must not run on a VM whose user may have no sudo."""
    jobs = load_ci_jobs()
    for name in TEST_JOBS:
        for step in jobs[name]["steps"]:
            script = step.get("run", "")
            if not isinstance(script, str):
                continue
            if step.get("name") == RECLAIM_STEP:
                continue
            if "sudo" in script or "apt-get" in script:
                assert (
                    step.get("if", "").split(" && ")[0]
                    == "runner.environment == 'github-hosted'"
                ), f"{name}: step {step.get('name')!r} needs root but is not gated"


def test_test_jobs_are_bounded_and_start_clean() -> None:
    """A reused self-hosted workspace gets wiped, and no job can hang forever."""
    jobs = load_ci_jobs()
    for name in TEST_JOBS:
        job = jobs[name]
        assert isinstance(job["timeout-minutes"], int), name
        checkout = next(
            step
            for step in job["steps"]
            if str(step.get("uses", "")).startswith("actions/checkout@")
        )
        assert checkout["with"]["clean"] is True, name


@pytest.mark.parametrize(
    ("hosted_free", "idle_pools", "expected"),
    [
        (1, ["aws", "dip", "local", "asg"], "ubuntu-24.04"),
        (0, ["aws", "dip", "local", "asg"], "aws"),
        (0, ["dip", "local", "asg"], "dip"),
        (0, ["local", "asg"], "local"),
        (0, ["asg"], "asg"),
        (0, [], None),
    ],
)
def test_pool_priority(
    hosted_free: int, idle_pools: list[str], expected: str | None
) -> None:
    """Routing depends only on capacity and priority, regardless of job type."""
    idle = Counter(f"preloop-ci-pool-{pool}" for pool in idle_pools)
    route = picker.routes({"backend": 1}, hosted_free, idle, private=True)["backend"][0]
    if expected == "ubuntu-24.04":
        assert route == expected
    else:
        labels = ["self-hosted", "preloop-ci"]
        if expected:
            labels.append(f"preloop-ci-pool-{expected}")
        assert route == labels


def test_batch_consumes_each_observed_slot_once() -> None:
    """Matrix legs consume slots individually and share their batch snapshot."""
    routes = picker.routes(
        {"backend": 3, "frontend": 2, "skipped": 0},
        1,
        Counter({"preloop-ci-pool-aws": 1, "preloop-ci-pool-dip": 1}),
        private=True,
    )
    assert routes == {
        "backend": [
            picker.HOSTED,
            [*picker.PRIVATE, picker.POOLS[0]],
            [*picker.PRIVATE, picker.POOLS[1]],
        ],
        "frontend": [picker.PRIVATE, picker.PRIVATE],
        "skipped": [],
    }


def _runner(
    pool: str,
    *,
    busy: bool = False,
    status: str = "online",
    extra: tuple[str, ...] = (),
) -> dict:
    """Create one synthetic registration."""
    labels = ["self-hosted", "preloop-ci", f"preloop-ci-pool-{pool}", *extra]
    return {
        "labels": [{"name": label} for label in labels],
        "busy": busy,
        "status": status,
    }


def test_idle_slots_exclude_busy_offline_and_reserved_runners() -> None:
    """Pool queues and the shared queue spend observed capacity before new work."""
    runners = [
        _runner("aws"),
        _runner("aws", busy=True),
        _runner("dip"),
        _runner("local", status="offline"),
        _runner("local", extra=("gce-tests-only",)),
        _runner("asg", extra=("preloop-ci-pool-dip",)),
        _runner("asg"),
    ]
    idle = picker.idle_capacity(
        runners,
        Counter({"preloop-ci-pool-aws": 1, "preloop-ci": 1}),
    )
    assert idle == Counter({"preloop-ci-pool-asg": 1})


def test_queue_estimate_counts_all_hosted_platforms_and_private_queues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The snapshot charges waiting demand and reads each run only once."""
    calls = []

    def get(path: str, token: str) -> dict:
        assert token == "workflow-token"
        calls.append(path)
        if path.startswith("runs?"):
            return {"total_count": 1, "workflow_runs": [{"id": 123}]}
        assert path == "runs/123/jobs?per_page=100&filter=latest"
        jobs = [
            {"status": status, "labels": labels}
            for status, labels in [
                ("in_progress", ["ubuntu-24.04"]),
                ("queued", ["windows-latest"]),
                ("waiting", ["macos-26-intel"]),
                ("completed", ["ubuntu-latest"]),
                ("queued", picker.PRIVATE),
                ("queued", [*picker.PRIVATE, picker.POOLS[0]]),
                ("in_progress", picker.PRIVATE),
                ("queued", []),
            ]
        ]
        return {"total_count": len(jobs), "jobs": jobs}

    monkeypatch.setattr(picker, "get", get)
    assert picker.queue_estimate("workflow-token") == (
        3,
        Counter({picker.COMMON: 1, picker.POOLS[0]: 1}),
        False,
    )
    assert len(calls) == 3


@pytest.mark.parametrize(
    ("trusted", "inventory_failure", "attempt", "private"),
    [
        (True, False, "1", True),
        (True, False, "2", True),
        (False, False, "1", False),
        (True, True, "1", False),
    ],
)
def test_picker_credentials_and_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    trusted: bool,
    inventory_failure: bool,
    attempt: str,
    private: bool,
) -> None:
    """Only trusted sources can use a separate read credential for inventory."""

    def get(path: str, token: str) -> dict:
        assert trusted and token == "inventory-token"
        assert path == "runners?per_page=100"
        if inventory_failure:
            raise OSError("inventory unavailable")
        return {"runners": [_runner("aws", busy=True)]}

    def estimate(token: str) -> tuple[int, Counter[str], bool]:
        assert token == "workflow-token"
        return 2, Counter(), False

    output = tmp_path / "output"
    for key, value in {
        "TRUSTED_SOURCE": str(trusted).lower(),
        "GITHUB_RUN_ATTEMPT": attempt,
        "RUNNER_READ_TOKEN": "inventory-token",
        "GH_TOKEN": "workflow-token",
        "CI_BATCH": '{"backend":2}',
        "CI_HOSTED_MAX": "3",
        "GITHUB_OUTPUT": str(output),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(picker, "get", get)
    monkeypatch.setattr(picker, "queue_estimate", estimate)
    picker.main()
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert json.loads(outputs["routes"]) == {
        "backend": [picker.HOSTED, picker.PRIVATE if private else picker.HOSTED],
    }
    assert outputs["overflow"] == str(private).lower()
    assert outputs["private_backend"] == str(private).lower()


def test_ci_uses_fresh_batches_and_keeps_platform_specific_jobs_hosted() -> None:
    """Fast-gated Linux jobs use the post-gate snapshot and matrix legs get individual routes."""
    jobs = load_ci_jobs()
    for source in ("changes", "fast", "pick-runner"):
        step = jobs[source]["steps"][-1]
        assert step["run"] == "bash .github/scripts/pick-runners.sh"
        assert "github.run_attempt" not in str(step)
        assert (
            "head.repo.full_name == github.repository" in step["env"]["TRUSTED_SOURCE"]
        )
        assert "dependabot[bot]" in step["env"]["TRUSTED_SOURCE"]
    assert jobs["test-cli-windows"]["runs-on"] == "windows-latest"
    for job in ("test-frontend", "test-backend"):
        assert "needs.pick-runner.outputs.routes" in jobs[job]["runs-on"]
        assert "strategy.job-index" in jobs[job]["runs-on"]
    for job in ("test-egress-proxy", "test-browser-profile", "helm-lint"):
        assert "needs.fast.outputs.routes" in jobs[job]["runs-on"]
    for job in jobs.values():
        workflow = job.get("uses", "")
        if workflow.startswith("./.github/workflows/"):
            assert "needs.fast.outputs.routes" in job["with"]["runner"]
            callee = yaml.safe_load((REPO_ROOT / workflow).read_text())
            events = callee.get("on", callee.get(True))
            assert "runner" in events["workflow_call"]["inputs"]


def test_backend_postgres_reuses_a_listening_instance() -> None:
    """The database setup can use a runner's Postgres or start a job container."""
    backend = load_ci_jobs()["test-backend"]
    assert "services" not in backend
    assert "container" not in backend
    assert "scripts/ci_postgres.py prepare" in step_script(backend, "Prepare Postgres")
    assert "DATABASE_URL" not in backend["env"]


def test_requirements_and_docs_use_supported_python_range_on_all_pools() -> None:
    """The docs lock needs 3.11.5+, and uv can choose a supported patch release."""
    docs = yaml.safe_load((REPO_ROOT / ".github/workflows/docs.yml").read_text())[
        "jobs"
    ]["build"]
    for job in (docs, load_ci_jobs()["requirements-resolve"]):
        setup = step_script(job, "Set up Python")
        assert "uv venv --managed-python" in setup
        assert "--python '>=3.11.5,<3.12'" in setup
