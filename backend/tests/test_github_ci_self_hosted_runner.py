"""Verify the CI workflow routes Linux batches through the shared picker."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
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


def test_private_canary_is_manual_on_main_and_runs_the_backend_shard() -> None:
    workflow = yaml.safe_load(CANARY.read_text())
    assert set(workflow.get("on", workflow.get(True))) == {"workflow_dispatch"}
    assert list(workflow["jobs"]) == ["backend"]
    canary = workflow["jobs"]["backend"]
    assert canary["if"] == (
        "github.repository == 'preloop/preloop' && github.ref == 'refs/heads/main'"
    )
    assert canary["runs-on"] == ["self-hosted", "preloop-ci"]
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
def test_private_canary_reports_available_timings(tmp_path: Path, result: str) -> None:
    steps: list[dict[str, str]] = []
    run_job = {
        "name": "Private backend shard canary",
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


def test_capacity_benchmark_exports_database_url_before_initialization() -> None:
    """Apply the database URL written to GITHUB_ENV before initializing it."""
    workflow = REPO_ROOT / ".github/workflows/runner-image.yml"
    backend = yaml.safe_load(workflow.read_text())["jobs"]["capacity-backend"]
    steps = backend["steps"]
    prepare = next(
        i
        for i, step in enumerate(steps)
        if "ci_postgres.py prepare" in step.get("run", "")
    )
    initialize = next(
        i for i, step in enumerate(steps) if "init_db.py --force" in step.get("run", "")
    )
    assert prepare < initialize


def test_helm_checks_install_pinned_helm_before_rendering() -> None:
    """Use the pinned Helm version rather than the runner image default."""
    steps = load_ci_jobs()["helm-lint"]["steps"]
    setup_index = next(
        index for index, step in enumerate(steps) if step.get("name") == "Set up Helm"
    )
    setup = steps[setup_index]
    assert re.fullmatch(r"azure/setup-helm@[0-9a-fA-F]{40}", setup["uses"])
    assert setup["with"]["version"] == "v3.19.0"
    assert setup_index < next(
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Helm render checks (chart lint + CNPG backup wiring)"
    )


@pytest.mark.parametrize(
    "job",
    (
        "main-settle",
        "changes",
        "fast",
        "backend-durations",
        "cancel-fast-failure",
        "ci",
    ),
)
def test_ci_control_jobs_run_on_github_hosted(job: str) -> None:
    """Keep CI selection, recovery, and aggregation off the private queue."""
    assert load_ci_jobs()[job]["runs-on"] == "ubuntu-24.04"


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
    ("hosted_free", "trusted", "expected"),
    [
        (2, True, ["ubuntu-24.04", "ubuntu-24.04"]),
        (1, True, ["ubuntu-24.04", ["self-hosted", "preloop-ci"]]),
        (0, True, [["self-hosted", "preloop-ci"]] * 2),
        (0, False, ["ubuntu-24.04", "ubuntu-24.04"]),
    ],
)
def test_routing_without_fixed_capacity_uses_hosted_and_shared_labels(
    hosted_free: int,
    trusted: bool,
    expected: list,
) -> None:
    """Consume hosted slots once before putting jobs on the shared queue."""
    assert picker.routes(
        {"backend": 1, "frontend": 1, "skipped": 0},
        hosted_free,
        private=trusted,
    ) == {"backend": expected[:1], "frontend": expected[1:], "skipped": []}


def test_changed_paths_bootstraps_on_hosted_capacity() -> None:
    assert load_ci_jobs()["changes"]["runs-on"] == picker.HOSTED


def test_overflow_without_fixed_capacity_uses_the_common_private_label() -> None:
    """The common queue takes overflow when no fixed slots are available."""
    picked = picker.routes(
        {
            "cli_fast": 2,
            "backend_plan": 1,
            "leaf_docs": 1,
            "frontend": 1,
            "leaf_fuzz": 1,
        },
        1,
        private=True,
    )
    assert picked == {
        "cli_fast": [picker.HOSTED, picker.PRIVATE],
        "backend_plan": [picker.PRIVATE],
        "leaf_docs": [picker.PRIVATE],
        "frontend": [picker.PRIVATE],
        "leaf_fuzz": [picker.PRIVATE],
    }
    assert picker.PRIVATE == ["self-hosted", "preloop-ci"]
    assert picker.routes({"lint": 1, "backend": 1}, 0, private=False) == {
        "lint": [picker.HOSTED],
        "backend": [picker.HOSTED],
    }
    # 2026-12-08: the only runners with the dedicated label were removed.
    source = Path(picker.__file__).read_text()
    workflow = (Path(picker.__file__).parents[1] / "workflows/ci.yml").read_text()
    assert "preloop-ci-light" not in source + workflow
    assert "CI_LIGHT_READY" not in source + workflow


def test_queue_estimate_counts_all_hosted_platforms(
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
                ("queued", [*picker.PRIVATE, "preloop-ci-pool-aws"]),
                ("in_progress", picker.PRIVATE),
                ("queued", []),
            ]
        ]
        return {"total_count": len(jobs), "jobs": jobs}

    monkeypatch.setattr(picker, "get", get)
    assert picker.queue_estimate("workflow-token") == (3, False)
    assert len(calls) == 3


@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize(
    ("trusted", "api_failure", "attempt", "private"),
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
    api_failure: bool,
    attempt: str,
    private: bool,
    partial: bool,
) -> None:
    """Only trusted sources check queue pressure, using the workflow read token."""

    def estimate(token: str) -> tuple[int, bool]:
        assert trusted and token == "workflow-token"
        if api_failure:
            raise OSError("queue unavailable")
        return 2, partial

    output = tmp_path / "output"
    for key, value in {
        "TRUSTED_SOURCE": str(trusted).lower(),
        "GITHUB_RUN_ATTEMPT": attempt,
        "GH_TOKEN": "workflow-token",
        "CI_RUNNER_READ_TOKEN": "runner-read-token",
        "CI_BATCH": '{"backend":2}',
        "CI_HOSTED_MAX": "3",
        "GITHUB_OUTPUT": str(output),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(picker, "queue_estimate", estimate)
    picker.main()
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert json.loads(outputs["routes"]) == {
        "backend": [picker.HOSTED, picker.PRIVATE if private else picker.HOSTED],
    }
    assert outputs["overflow"] == str(private).lower()
    assert outputs["private_backend"] == str(private).lower()


@pytest.mark.parametrize(
    ("slots", "number", "expected"),
    [
        ("60", "11525", ["ci-slot-05"]),
        ("60", "11526", ["ci-slot-06"]),
        ("1", "7", ["ci-slot-00"]),
        ("", "11525", []),
        ("0", "11525", []),
        ("81", "11525", []),
        ("060", "11525", []),
        ("six", "11525", []),
        ("60", "", []),
    ],
)
def test_private_route_names_the_run_only_when_slots_are_configured(
    slots: str, number: str, expected: list[str]
) -> None:
    """Without the repository variable the labels stay as they were."""
    assert picker.private_route(slots, number) == [*picker.PRIVATE, *expected]


@pytest.mark.parametrize("trusted", [True, False])
def test_run_slot_reaches_only_trusted_private_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trusted: bool
) -> None:
    """A slot is no way onto the private runners, and hosted labels stay plain."""
    output = tmp_path / "output"
    for key, value in {
        "TRUSTED_SOURCE": str(trusted).lower(),
        "GH_TOKEN": "workflow-token",
        "CI_BATCH": '{"backend":2}',
        "CI_HOSTED_MAX": "1",
        "CI_RUN_SLOTS": "60",
        "GITHUB_RUN_NUMBER": "61",
        "GITHUB_OUTPUT": str(output),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(picker, "queue_estimate", lambda token: (0, False))
    picker.main()
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
    private = ["self-hosted", "preloop-ci", "ci-slot-01"]
    assert json.loads(outputs["routes"]) == {
        "backend": [picker.HOSTED, private if trusted else picker.HOSTED]
    }
    assert outputs["overflow"] == str(trusted).lower()
    assert outputs["private_backend"] == str(trusted).lower()


def test_no_workflow_selects_private_pools() -> None:
    """Keep all private pools interchangeable."""
    for workflow in (REPO_ROOT / ".github/workflows").glob("*.yml"):
        assert not any(
            label in workflow.read_text()
            for label in (
                "preloop-ci-pool-",
                "preloop-ci-aws",
                "preloop-ci-local",
                "gce-tests-only",
            )
        ), workflow.name


def test_ci_uses_fresh_batches_and_keeps_platform_specific_jobs_hosted() -> None:
    """Fast-gated Linux jobs use the post-gate snapshot and matrix legs get individual routes."""
    jobs = load_ci_jobs()
    for source in ("changes", "fast", "pick-runner"):
        step = next(s for s in jobs[source]["steps"] if s.get("id") == "pick")
        assert step["run"] == "bash .github/scripts/pick-runners.sh"
        assert "github.run_attempt" not in str(step)
        assert (
            "head.repo.full_name == github.repository" in step["env"]["TRUSTED_SOURCE"]
        )
        assert "dependabot[bot]" in step["env"]["TRUSTED_SOURCE"]
        assert step["env"]["CI_RUN_SLOTS"] == "${{ vars.CI_RUN_SLOTS }}"
    assert jobs["test-cli-windows"]["runs-on"] == "windows-latest"
    for job in ("test-frontend", "test-backend"):
        assert "needs.pick-runner.outputs.routes" in jobs[job]["runs-on"]
        assert "strategy.job-index" in jobs[job]["runs-on"]
    for job in ("test-egress-proxy", "test-browser-profile", "helm-lint"):
        assert "needs.fast.outputs.routes" in jobs[job]["runs-on"]
    for name, job in jobs.items():
        workflow = job.get("uses", "")
        if workflow.startswith("./.github/workflows/"):
            callee = yaml.safe_load((REPO_ROOT / workflow).read_text())
            if name == "leaf-claude-org-plugin":
                assert all(
                    j["runs-on"] == picker.HOSTED for j in callee["jobs"].values()
                )
                continue
            assert "needs.fast.outputs.routes" in job["with"]["runner"]
            events = callee.get("on", callee.get(True))
            assert "runner" in events["workflow_call"]["inputs"]


def test_maintainer_updates_do_not_make_dependabot_pull_requests_trusted() -> None:
    """Check the PR author even when a maintainer triggers a workflow."""
    jobs = load_ci_jobs()
    dependabot_guard = (
        "github.event.pull_request.user.login != 'dependabot[bot]' && "
        "github.actor != 'dependabot[bot]'"
    )
    for name in ("changes", "fast", "pick-runner"):
        batch = next(s["env"] for s in jobs[name]["steps"] if s.get("id") == "pick")
        assert dependabot_guard in batch["TRUSTED_SOURCE"], name
        if name == "fast":
            assert dependabot_guard in batch["CI_BATCH"]
    for name in (
        "fast",
        "backend-durations",
        "cancel-fast-failure",
        "ci",
    ):
        assert jobs[name]["runs-on"] == "ubuntu-24.04", name
    for name in ("review", "cancel-fast-failure"):
        assert dependabot_guard in jobs[name]["if"], name


def test_backend_jobs_have_isolated_postgres_services() -> None:
    """Every backend job uses a dynamic port so slots can run on one host."""
    jobs = load_ci_jobs()
    for name in ("backend-fast", "test-backend"):
        job = jobs[name]
        assert job["services"]["postgres"]["ports"] == ["20000-29999:5432"]
        assert job["services"]["postgres"]["image"] == "pgvector/pgvector:pg16"
        assert "container" not in job
        prepare = next(
            step for step in job["steps"] if step.get("name") == "Prepare Postgres"
        )
        assert prepare["env"]["PRELOOP_CI_POSTGRES_PORT"] == (
            "${{ job.services.postgres.ports['5432'] }}"
        )
        assert "scripts/ci_postgres.py prepare" in prepare["run"]
        assert "DATABASE_URL" not in job["env"]


def test_requirements_and_docs_use_supported_python_range_on_all_pools() -> None:
    """The docs lock needs 3.11.5+, and uv can choose a supported patch release."""
    docs = yaml.safe_load((REPO_ROOT / ".github/workflows/docs.yml").read_text())[
        "jobs"
    ]["build"]
    for job in (docs, load_ci_jobs()["requirements-resolve"]):
        setup = step_script(job, "Set up Python")
        assert "uv venv --managed-python" in setup
        assert "--python '>=3.11.5,<3.12'" in setup


def test_backend_jobs_provision_go_for_cli_integration_fixtures() -> None:
    """Backend jobs can build the CLI even when the runner lacks Go."""
    for name in ("backend-fast", "test-backend"):
        steps = load_ci_jobs()[name]["steps"]
        setup = next(
            step for step in steps if "actions/setup-go@" in step.get("uses", "")
        )
        assert setup["with"]["go-version-file"] == "cli/go.mod"
        assert setup["with"]["cache"] is False
        assert steps.index(setup) < next(
            index
            for index, step in enumerate(steps)
            if step.get("name") == "Prepare Postgres"
        )


def test_go_retry_uses_the_pool_python_entry_point() -> None:
    """Linux private runners need only the python3 command for Go retries."""
    jobs = load_ci_jobs()
    for name in ("cli-fast", "test-cli-linux", "test-egress-proxy"):
        steps = jobs[name]["steps"]
        script = next(
            step["run"] for step in steps if "ci_test_retry.py" in step.get("run", "")
        )
        assert "python3 " in script
    assert "python ../scripts/ci_test_retry.py" in step_script(
        jobs["test-cli-windows"], "Test"
    )


def test_review_can_use_the_image_pinned_gh_on_private_runners() -> None:
    """The review gate can run even when a native slot lacks GitHub CLI."""
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/preloop-flow-trigger.yml").read_text()
    )
    setup, gate = workflow["jobs"]["trigger"]["steps"][:2]
    assert gate["id"] == "gate"
    assert "command -v gh" in setup["run"]
    assert "sha256sum --check" in setup["run"]
    assert "$GITHUB_OUTPUT" in setup["run"]
    assert "$GITHUB_PATH" not in setup["run"]
    assert gate["env"]["GH_BIN"] == "${{ steps.gh.outputs.path }}"
    assert '"${GH_BIN:-gh}" api' in gate["run"]
    pin = re.search(r"\b[0-9a-f]{64}\b", setup["run"])
    assert pin
    assert (
        pin.group() in (REPO_ROOT / ".github/runner-image/install-tools.sh").read_text()
    )


@pytest.mark.parametrize("job_name", ["changes", "pick-runner", "fast"])
def test_picker_app_token_is_limited_to_trusted_sources(job_name: str) -> None:
    """Mint credentials only when trusted routing is enabled."""
    steps = load_ci_jobs()[job_name]["steps"]
    mint = next(step for step in steps if step.get("id") == "routing-token")
    pick = next(step for step in steps if step.get("id") == "pick")
    warning = next(
        step
        for step in steps
        if step.get("name") == "Warn when runner routing falls back"
    )
    assert steps.index(mint) < steps.index(warning) < steps.index(pick)
    assert warning["if"] == "steps.routing-token.outcome == 'failure'"
    assert "::warning::" in warning["run"]
    trust = pick["env"]["TRUSTED_SOURCE"].removeprefix("${{ ").removesuffix(" }}")
    condition = f"vars.CI_ROUTER_APP_CLIENT_ID != '' && ({trust})"
    assert re.sub(r"\s+", "", mint["if"]) == re.sub(r"\s+", "", condition)
    assert mint["with"]["permission-actions"] == "read"
    assert mint["continue-on-error"]
    assert (
        pick["env"]["GH_TOKEN"]
        == "${{ steps.routing-token.outputs.token || github.token }}"
    )


def test_planning_stays_hosted_outside_the_initial_batch() -> None:
    """Keep the serial planning jobs out of the private shard queue."""
    jobs = load_ci_jobs()
    for name in ("backend-plan", "pick-runner"):
        assert jobs[name]["runs-on"] == picker.HOSTED
    pick = next(s for s in jobs["changes"]["steps"] if s.get("id") == "pick")
    batch = json.loads(re.sub(r"\$\{\{.*?\}\}", "1", pick["env"]["CI_BATCH"]))
    assert list(batch) == ["lint", "requirements", "backend_fast", "cli_fast"]
    assert "backend_fast[0]" in jobs["backend-fast"]["runs-on"]
