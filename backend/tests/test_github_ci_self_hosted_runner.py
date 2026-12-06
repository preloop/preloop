"""Exercise the backend runner picker and its hosted fallback."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from tests.ci_workflow import REPO_ROOT, load_ci_jobs, step_script

PICKER = Path(__file__).resolve().parents[2] / ".github/scripts/pick-runners.sh"
CANARY = REPO_ROOT / ".github/workflows/ci-aws-backend-canary.yml"
LOCAL = ["self-hosted", "Linux", "X64", "preloop-ci-local"]
LOCAL_POSTGRES = [*LOCAL, "preloop-ci-postgres"]
LOCAL_BROWSER = [*LOCAL, "preloop-ci-browser"]
AWS = ["self-hosted", "Linux", "X64", "preloop-ci-aws"]
AWS_BACKEND = ["self-hosted", "preloop-ci-aws"]
AWS_BROWSER = [*AWS, "preloop-ci-browser"]

HOSTED_JOBS = ("test-runtime-plugins",)
PINNED_JOBS = (
    "requirements-resolve",
    "helm-lint",
    "cli-vuln-scan",
    *HOSTED_JOBS,
)
TEST_JOBS = ("test-backend", "test-frontend", *HOSTED_JOBS)


def _pick_step(job: str) -> dict:
    """Return the picker step of a CI job."""
    for step in load_ci_jobs()[job]["steps"]:
        if step.get("id") in {"pick", "light"}:
            return step
    raise AssertionError(f"{job} has no step with id 'pick'")


def _pick_script() -> str:
    """Return the shared picker script both pick jobs run."""
    assert _pick_step("pick-runner")["run"].strip() == (
        "bash .github/scripts/pick-runners.sh late"
    )
    assert _pick_step("changes")["run"].strip() == (
        "bash .github/scripts/pick-runners.sh early"
    )
    return PICKER.read_text()


def test_backend_shards_route_through_pick_runner_plan() -> None:
    """Every matrix group reads its own runner assignment."""
    backend = load_ci_jobs()["test-backend"]
    assert "format('{0}', matrix.group)" in backend["runs-on"]
    assert "github.run_attempt > 1 && 'ubuntu-24.04'" in backend["runs-on"]
    assert "fromJSON(needs.pick-runner.outputs.backend_runner)" in backend["runs-on"]
    assert "pick-runner" in backend["needs"]
    assert "container" not in backend
    # GitHub expressions have no arithmetic. `matrix.group - 1` makes the
    # workflow file invalid and no job starts.
    assert "matrix.group - 1" not in str(backend)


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
    assert canary["runs-on"] == AWS_BACKEND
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


def test_extra_suites_stay_on_hosted_and_do_not_wait() -> None:
    """Runtime plugin tests retain their hosted toolchain."""
    jobs = load_ci_jobs()
    for name in HOSTED_JOBS:
        job = jobs[name]
        assert job["runs-on"] == "ubuntu-24.04", name
        assert "pick-runner" not in job["needs"], name


def test_non_test_jobs_stay_on_their_own_runners() -> None:
    """Code-quality jobs and the Windows CLI job are not rerouted."""
    jobs = load_ci_jobs()
    for name in PINNED_JOBS:
        assert jobs[name]["runs-on"] == "ubuntu-24.04", name
    assert jobs["test-cli-windows"]["runs-on"] == "windows-latest"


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


def test_bootstrap_and_aggregation_do_not_depend_on_optional_capacity() -> None:
    """An offline spot pool must not prevent the fallback picker from running."""
    jobs = load_ci_jobs()
    for name in ("changes", "pick-runner", "ci"):
        assert jobs[name]["runs-on"] == "ubuntu-24.04", name
    assert "pick-light" not in jobs
    for name in ("lint", "cli-fast"):
        assert jobs[name]["needs"] == "changes", name
        assert jobs[name]["runs-on"].endswith("|| 'ubuntu-24.04' }}"), name
        assert "github.run_attempt == 1 &&" in jobs[name]["runs-on"], name
    pick = jobs["pick-runner"]
    assert (
        pick["outputs"]["backend_runner"] == "${{ steps.pick.outputs.backend_runner }}"
    )
    assert "timeout-minutes" in pick


def test_private_picker_keeps_the_pr_trust_checks() -> None:
    """Only trusted sources can use a private picker output."""
    _pick_script()
    for name in ("changes", "pick-runner"):
        env = _pick_step(name)["env"]
        assert (
            "github.event.pull_request.head.repo.full_name == github.repository"
            in (env["TRUSTED_SOURCE"])
        )
        assert "dependabot[bot]" in env["TRUSTED_SOURCE"]
        assert env["AWS_RUNNERS"] == "${{ vars.CI_AWS_RUNNERS }}"
        assert env["LIGHT_RUNNERS"] == "${{ vars.CI_LIGHT_RUNNERS }}"
        assert env["LOCAL_PARALLELISM"] == "${{ vars.CI_LOCAL_PARALLELISM }}"
    late = _pick_step("pick-runner")["env"]
    assert late["AWS_MAX_SHARDS"] == "${{ vars.CI_AWS_MAX_SHARDS }}"
    assert late["GH_TOKEN"] == "${{ github.token }}"


def test_ci_aggregator_fails_when_pick_runner_fails() -> None:
    """A crashed pick must not read as a path-filter skip on the required check."""
    aggregator = load_ci_jobs()["ci"]
    assert "pick-runner" in aggregator["needs"]
    step = next(s for s in aggregator["steps"] if "CI_NEEDS" in s.get("env", {}))
    assert step["env"]["CI_NEEDS"] == "${{ toJSON(needs) }}"
    assert "python3 scripts/ci_receipt.py" in step["run"]


RECLAIM_STEP = "Reclaim self-hosted workspace ownership"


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


def test_backend_postgres_reuses_a_listening_instance() -> None:
    """Shards do not start a service container before checking the machine."""
    pick = load_ci_jobs()["pick-runner"]
    assert pick["outputs"]["backend_runner"] == (
        "${{ steps.pick.outputs.backend_runner }}"
    )
    script = _pick_script()
    assert "bookworm" not in script

    backend = load_ci_jobs()["test-backend"]
    assert "services" not in backend
    assert "container" not in backend
    prepare = step_script(backend, "Prepare Postgres")
    assert "scripts/ci_postgres.py prepare" in prepare
    assert "DATABASE_URL" not in backend["env"]
    for name in HOSTED_JOBS:
        assert "container" not in load_ci_jobs()[name]
        assert "services" not in load_ci_jobs()[name]


def _runner(labels: list[str], **extra: object) -> dict:
    """Return a synthetic runner registration."""
    runner: dict = {
        "name": "runner",
        "status": "online",
        "busy": False,
        "labels": [{"name": name} for name in labels],
    }
    runner.update(extra)
    return runner


def _pick(
    tmp_path: Path,
    mode: str,
    runners: list[dict] | str | None,
    *,
    other_jobs: list[dict] | None = None,
    prerequisites_age_seconds: int = 180,
    **env: str,
) -> dict[str, str]:
    """Run the picker script against a fake ``gh`` and return its outputs.

    Args:
        tmp_path: Scratch directory for the fake binary and output files.
        mode: ``early`` or ``late``.
        runners: Registrations to report, raw stdout, or None for an API error.
        other_jobs: Jobs in another active CI run. None simulates an API error.
        prerequisites_age_seconds: Time since completion of that run's prerequisites.
        **env: Overrides for the picker environment.

    Returns:
        The ``GITHUB_OUTPUT`` key/value pairs.
    """
    if not shutil.which("jq"):
        pytest.skip("jq required to execute the picker")
    actions = "repos/example/repository/actions"
    jobs = load_ci_jobs()
    completed = datetime.now(timezone.utc) - timedelta(
        seconds=prerequisites_age_seconds
    )
    prerequisites = [
        {
            "name": jobs[dependency]["name"],
            "conclusion": "success",
            "completed_at": completed.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        for dependency in jobs["test-backend"]["needs"]
    ]
    responses = {
        f"{actions}/runners": json.dumps({"runners": runners})
        if isinstance(runners, list)
        else runners,
        f"{actions}/workflows/ci.yml/runs?status=in_progress&per_page=6": json.dumps(
            {"workflow_runs": [{"id": 123}, {"id": 456}]}
        )
        if other_jobs is not None
        else None,
        f"{actions}/runs/456/jobs?per_page=100": json.dumps(
            {"jobs": [*prerequisites, *(other_jobs or [])]}
        ),
    }
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/usr/bin/env python3\nimport os\nimport sys\n"
        f"responses = {responses!r}\n"
        "endpoint = sys.argv[2]\n"
        "assert os.environ['GH_TOKEN'] == "
        "('inventory-token' if endpoint.endswith('/runners') else 'actions-token')\n"
        "response = responses[endpoint]\n"
        "if response is None:\n    sys.exit(1)\n"
        "print(response)\n"
    )
    gh.chmod(0o755)
    output = tmp_path / "output"
    output.write_text("")
    full_env = dict(
        os.environ,
        PATH=f"{tmp_path}:{os.environ['PATH']}",
        BACKEND_REQUIRED="true",
        BACKEND_SHARDS="7",
        PRIVATE_BACKEND_GROUPS="[1,2,3,4,5,6,7]",
        TRUSTED_SOURCE="true",
        RUN_ATTEMPT="1",
        RUNNER_READ_TOKEN="inventory-token",
        GH_TOKEN="actions-token",
        GITHUB_RUN_ID="123",
        AWS_RUNNERS="",
        AWS_MAX_SHARDS="",
        AWS_BACKEND_RECOVERABLE="true",
        LOCAL_RUNNERS="",
        REPO="example/repository",
        GITHUB_OUTPUT=str(output),
        GITHUB_STEP_SUMMARY=str(tmp_path / "summary"),
    )
    full_env.update(env)
    result = subprocess.run(
        ["bash", str(PICKER), mode],
        env=full_env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    return dict(line.split("=", 1) for line in output.read_text().splitlines())


HOSTED = "ubuntu-24.04"


def _queued_backend(age_seconds: int = 180, **overrides: object) -> dict:
    """Build a hosted shard queue record as returned by the Actions API."""
    created = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    return {
        "name": "Backend Tests (1/7)",
        "labels": [HOSTED],
        "status": "queued",
        "created_at": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
        **overrides,
    }


def test_local_ready_slots_take_priority_over_aws_then_hosted(tmp_path: Path) -> None:
    """Only a ready local slot can claim a shard ahead of AWS spillover."""
    runners = [
        _runner(LOCAL_POSTGRES),
        _runner(LOCAL_POSTGRES),
        _runner(LOCAL_POSTGRES, busy=True),
        _runner(LOCAL),
        _runner(LOCAL_POSTGRES, status="offline"),
        _runner([*LOCAL_POSTGRES, "gce-tests-only"]),
        _runner([*LOCAL[:-3], LOCAL[-1]]),
    ]
    outputs = _pick(
        tmp_path,
        "late",
        runners,
        other_jobs=[_queued_backend()],
        BACKEND_SHARDS="4",
        AWS_RUNNERS="true",
        LOCAL_PARALLELISM="8",
    )
    assert list(json.loads(outputs["backend_runner"]).values()) == [
        LOCAL_POSTGRES,
        LOCAL_POSTGRES,
        AWS_BACKEND,
        HOSTED,
    ]
    assert outputs["observed_idle"] == "2"
    assert outputs["self_hosted"] == "true"


def test_private_pool_only_receives_jobs_that_fit_its_budget(tmp_path: Path) -> None:
    """An idle private slot cannot claim a shard budgeted for hosted only."""
    outputs = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL_POSTGRES)] * 2,
        BACKEND_SHARDS="3",
        PRIVATE_BACKEND_GROUPS="[2]",
    )
    assert json.loads(outputs["backend_runner"]) == {
        "1": HOSTED,
        "2": LOCAL_POSTGRES,
        "3": HOSTED,
    }


def test_aws_off_even_with_hosted_congestion(tmp_path: Path) -> None:
    outputs = _pick(tmp_path, "late", [], other_jobs=[_queued_backend()])
    assert set(json.loads(outputs["backend_runner"]).values()) == {HOSTED}
    assert outputs["self_hosted"] == "false"


def test_aws_on_without_hosted_queue_pressure(tmp_path: Path) -> None:
    outputs = _pick(
        tmp_path,
        "late",
        [_runner(AWS)],
        other_jobs=[
            _queued_backend(age_seconds=30),
            _queued_backend(status="in_progress"),
            _queued_backend(labels=AWS_BACKEND),
            _queued_backend(name="Plan backend shards"),
        ],
        AWS_RUNNERS="true",
    )
    assert set(json.loads(outputs["backend_runner"]).values()) == {HOSTED}
    assert outputs["self_hosted"] == "false"


def test_dependency_wait_does_not_count_as_hosted_queue(tmp_path: Path) -> None:
    outputs = _pick(
        tmp_path,
        "late",
        [],
        other_jobs=[_queued_backend()],
        prerequisites_age_seconds=30,
        AWS_RUNNERS="true",
    )
    assert set(json.loads(outputs["backend_runner"]).values()) == {HOSTED}


@pytest.mark.parametrize("runners", [[], None])
@pytest.mark.parametrize(("cap", "expected"), [("", 1), ("2", 2), ("0", 0), ("bad", 1)])
def test_congested_hosted_queue_routes_aws_up_to_cap_from_zero(
    tmp_path: Path, runners: list[dict] | None, cap: str, expected: int
) -> None:
    outputs = _pick(
        tmp_path,
        "late",
        runners,
        other_jobs=[_queued_backend()],
        AWS_RUNNERS="true",
        AWS_MAX_SHARDS=cap,
        BACKEND_SHARDS="4",
    )
    assert list(json.loads(outputs["backend_runner"]).values()) == (
        [AWS_BACKEND] * expected + [HOSTED] * (4 - expected)
    )
    assert outputs["self_hosted"] == str(expected > 0).lower()
    assert outputs["observed_idle"] == "0"


@pytest.mark.parametrize(
    ("limit", "local"), [("", 2), ("invalid", 2), ("1", 0), ("6", 4)]
)
def test_busy_local_slots_count_towards_measured_parallelism(
    tmp_path: Path, limit: str, local: int
) -> None:
    """Idle registrations can outnumber concurrent jobs the VM can sustain."""
    outputs = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL_POSTGRES)] * 5 + [_runner(LOCAL, busy=True)],
        BACKEND_SHARDS="4",
        LOCAL_PARALLELISM=limit,
    )
    assert list(json.loads(outputs["backend_runner"]).values()) == (
        [LOCAL_POSTGRES] * local + [HOSTED] * (4 - local)
    )


@pytest.mark.parametrize(
    "env",
    [
        {"LOCAL_RUNNERS": "false", "AWS_RUNNERS": "false"},
        {"TRUSTED_SOURCE": "false"},
        {"RUN_ATTEMPT": "2"},
        {"RUNNER_READ_TOKEN": ""},
    ],
)
def test_hosted_for_disabled_untrusted_or_repeated_runs(
    tmp_path: Path, env: dict[str, str]
) -> None:
    """Forks, bots and reruns stay hosted even with compatible idle slots."""
    runners = [_runner(LOCAL_POSTGRES), _runner(AWS_BROWSER)]
    config = {"AWS_RUNNERS": "true", **env}
    late = _pick(
        tmp_path,
        "late",
        runners,
        other_jobs=[_queued_backend()],
        BACKEND_SHARDS="1",
        FRONTEND_REQUIRED="true",
        LEAF_FUZZ="true",
        LEAF_BROWSER_FIXTURE="true",
        **config,
    )
    early = _pick(tmp_path, "early", runners, LIGHT_RUNNERS="local", **config)
    assert json.loads(late["backend_runner"]) == {"1": HOSTED}
    for key in ("frontend_runner", "browser_fixture_runner", "fuzz_runner"):
        assert json.loads(late[key]) == HOSTED
    for key in ("lint_runner", "cli_fast_runner"):
        assert json.loads(early[key]) == HOSTED


def test_aws_backends_require_a_recoverable_event(tmp_path: Path) -> None:
    outputs = _pick(
        tmp_path,
        "late",
        [],
        other_jobs=[_queued_backend()],
        AWS_RUNNERS="true",
        AWS_BACKEND_RECOVERABLE="false",
    )
    assert set(json.loads(outputs["backend_runner"]).values()) == {HOSTED}


@pytest.mark.parametrize("runners", [None, "", "null", "invalid json", "{}", []])
def test_inventory_failure_falls_back(
    tmp_path: Path, runners: list[dict] | str | None
) -> None:
    """A missing or invalid runner inventory must still return a hosted plan."""
    outputs = _pick(tmp_path, "late", runners, BACKEND_SHARDS="1", AWS_RUNNERS="true")
    assert json.loads(outputs["backend_runner"]) == {"1": HOSTED}


@pytest.mark.parametrize(
    ("preferred", "local", "aws", "cli", "expected"),
    [
        ("", 3, 3, "true", (HOSTED, HOSTED)),
        ("local", 1, 3, "true", (LOCAL, HOSTED)),
        ("local", 2, 3, "true", (LOCAL, LOCAL)),
        ("local", 2, 3, "false", (LOCAL, HOSTED)),
        ("aws", 3, 1, "true", (AWS, HOSTED)),
        ("aws", 3, 0, "true", (HOSTED, HOSTED)),
    ],
)
def test_light_jobs_default_hosted_and_use_only_the_preferred_private_pool(
    tmp_path: Path, preferred: str, local: int, aws: int, cli: str, expected: tuple
) -> None:
    """Light jobs preserve slots for shards unless a faster pool is configured."""
    outputs = _pick(
        tmp_path,
        "early",
        [_runner(LOCAL)] * local + [_runner(AWS)] * aws,
        LIGHT_RUNNERS=preferred,
        CLI_REQUIRED=cli,
        AWS_RUNNERS="true",
    )
    assert (
        tuple(json.loads(outputs[key]) for key in ("lint_runner", "cli_fast_runner"))
        == expected
    )
    assert int(outputs["light_claimed"]) == sum(route != HOSTED for route in expected)


@pytest.mark.parametrize("aws_enabled", ["", "true"])
def test_frontend_and_leaves_use_compatible_unclaimed_slots(
    tmp_path: Path, aws_enabled: str
) -> None:
    """Never claim slots already lent to light jobs or one runner twice."""
    outputs = _pick(
        tmp_path,
        "late",
        [_runner([*LOCAL_POSTGRES, "preloop-ci-browser"])] * 3
        + [_runner(AWS_BROWSER)]
        + [_runner(AWS)] * 2,
        BACKEND_SHARDS="1",
        LIGHT_RUNNERS="local",
        LIGHT_CLAIMED="1",
        FRONTEND_REQUIRED="true",
        LEAF_BROWSER_FIXTURE="true",
        LEAF_FUZZ="true",
        AWS_RUNNERS=aws_enabled,
    )
    assert json.loads(outputs["backend_runner"]) == {"1": LOCAL_POSTGRES}
    assert json.loads(outputs["frontend_runner"]) == LOCAL_BROWSER
    assert json.loads(outputs["browser_fixture_runner"]) == (
        AWS_BROWSER if aws_enabled else HOSTED
    )
    assert json.loads(outputs["fuzz_runner"]) == (AWS if aws_enabled else HOSTED)


def test_generic_local_slot_cannot_take_frontend(tmp_path: Path) -> None:
    """Keep normal frontend tests hosted until the local browser canary passes."""
    outputs = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL)],
        BACKEND_REQUIRED="false",
        FRONTEND_REQUIRED="true",
        LEAF_BROWSER_FIXTURE="true",
    )
    assert json.loads(outputs["frontend_runner"]) == HOSTED
    assert json.loads(outputs["browser_fixture_runner"]) == LOCAL


@pytest.mark.parametrize("shards", ["0", "not-a-number", "7"])
def test_unselected_backend_and_leaves_do_not_claim_slots(
    tmp_path: Path, shards: str
) -> None:
    """An unselected job leaves its capacity for selected jobs."""
    outputs = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL)] * 2,
        BACKEND_SHARDS=shards,
        BACKEND_REQUIRED="false",
        LEAF_FUZZ="true",
    )
    assert json.loads(outputs["backend_runner"]) == {}
    assert json.loads(outputs["fuzz_runner"]) == LOCAL
    assert "frontend_runner" not in outputs
    assert "browser_fixture_runner" not in outputs


def test_leaf_workflows_accept_the_picked_runner() -> None:
    """Each leaf passes the picker output and its callee defaults to hosted."""
    jobs = load_ci_jobs()
    root = PICKER.parents[2]
    # Docs stays hosted: its lock needs Python >= 3.11.5, Debian 12 has 3.11.2.
    assert "runner" not in jobs["leaf-docs"]["with"]
    for leaf, output, workflow in (
        ("leaf-fuzz", "fuzz_runner", "fuzz"),
        ("leaf-browser-fixture", "browser_fixture_runner", "browser-fixture"),
    ):
        job = jobs[leaf]
        assert "pick-runner" in job["needs"], leaf
        assert job["with"]["runner"] == (
            "${{ github.run_attempt == 1 && "
            f"needs.pick-runner.outputs.{output} || '\"ubuntu-24.04\"' }}}}"
        )
        text = (root / f".github/workflows/{workflow}.yml").read_text()
        assert "fromJSON(inputs.runner || '\"ubuntu-24.04\"')" in text, workflow
        assert "default: '\"ubuntu-24.04\"'" in text, workflow
