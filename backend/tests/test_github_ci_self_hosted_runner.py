"""Exercise the backend runner picker and its hosted fallback."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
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
GENERAL = ["self-hosted", "Linux", "X64", "preloop-ci-general"]
HOSTED = "ubuntu-24.04"
GENERAL_GCP = [*GENERAL, "gcp"]
GENERAL_AWS = [*GENERAL, "aws"]

HOSTED_JOBS = ("test-runtime-plugins",)
TEST_JOBS = ("test-backend", "test-frontend", *HOSTED_JOBS)
# Control jobs read the general-pool choice of Detect changed paths.
CONTROL_JOBS = (
    "pick-runner",
    "backend-plan",
    "fast",
    "recover-capacity",
    "backend-durations",
    "cancel-fast-failure",
    "ci",
)
# Light jobs that wait for CI Fast and read a late picker output.
LATE_LIGHT_JOBS = {
    "test-cli-linux": "cli_linux_runner",
    "cli-vuln-scan": "cli_vuln_runner",
    "test-egress-proxy": "egress_runner",
    "test-runtime-plugins": "plugins_runner",
    "helm-lint": "helm_runner",
    "test-browser-profile": "browser_profile_runner",
}
TRUSTED_SOURCE = (
    "github.event_name == 'push' || (github.event_name == 'schedule' && "
    "github.ref == 'refs/heads/main') || (github.event_name == 'pull_request' && "
    "github.event.pull_request.head.repo.full_name == github.repository && "
    "github.actor != 'dependabot[bot]')"
)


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
    assert (
        "needs.pick-runner.outputs.routing_attempt == github.run_attempt"
        in backend["runs-on"]
    )
    assert backend["runs-on"].endswith("|| 'ubuntu-24.04' }}")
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


def test_late_light_jobs_require_a_current_picker_output() -> None:
    """Jobs after CI Fast use the late picker's choice for the current attempt."""
    jobs = load_ci_jobs()
    for name, output in LATE_LIGHT_JOBS.items():
        job = jobs[name]
        assert "pick-runner" in job["needs"], name
        assert job["runs-on"] == (
            "${{ fromJSON(needs.pick-runner.outputs.routing_attempt == github.run_attempt && "
            f"needs.pick-runner.outputs.{output} || '\"ubuntu-24.04\"') }}}}"
        ), name
        # A failed picker skips the job; the CI aggregator then fails.
        assert "needs.pick-runner.result == 'success'" in job["if"], name


def test_no_linux_job_is_pinned_to_hosted_runners() -> None:
    """Every Linux job can leave the hosted queue; Windows stays hosted."""
    jobs = load_ci_jobs()
    for name, job in jobs.items():
        if "uses" in job:
            continue
        runs_on = job["runs-on"]
        if name == "test-cli-windows":
            assert runs_on == "windows-latest"
            continue
        assert runs_on != "ubuntu-24.04", name
        assert "ubuntu-24.04" in runs_on, name
        assert "github.run_attempt" in runs_on, name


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


def test_changes_uses_the_general_pool_only_for_trusted_first_attempts() -> None:
    """The first job has no snapshot: trust, attempt and a kill switch gate it."""
    jobs = load_ci_jobs()
    assert jobs["changes"]["runs-on"] == (
        "${{ fromJSON(github.run_attempt == 1 && "
        "vars.CI_CONTROL_RUNNERS != 'hosted' && "
        f"({TRUSTED_SOURCE}) && "
        '\'["self-hosted","Linux","X64","preloop-ci-general"]\' '
        "|| '\"ubuntu-24.04\"') }}"
    )
    # Same rule the picker enforces for every private route.
    for name in ("changes", "pick-runner"):
        assert _pick_step(name)["env"]["TRUSTED_SOURCE"] == (
            f"${{{{ {TRUSTED_SOURCE} }}}}"
        ), name


@pytest.mark.parametrize(
    ("event", "attempt", "kill_switch", "expected"),
    [
        ({"event_name": "push", "ref": "refs/heads/main"}, 1, "", GENERAL),
        ({"event_name": "push", "ref": "refs/tags/v1.0.0"}, 1, "", GENERAL),
        ({"event_name": "pull_request", "same_repo": True}, 1, "", GENERAL),
        ({"event_name": "pull_request", "same_repo": True}, 2, "", HOSTED),
        ({"event_name": "pull_request", "same_repo": True}, 1, "hosted", HOSTED),
        ({"event_name": "pull_request", "same_repo": False}, 1, "", HOSTED),
        (
            {"event_name": "pull_request", "same_repo": True, "bot": True},
            1,
            "",
            HOSTED,
        ),
        ({"event_name": "schedule", "ref": "refs/heads/main"}, 1, "", GENERAL),
        ({"event_name": "merge_group"}, 1, "", HOSTED),
        ({"event_name": "workflow_dispatch"}, 1, "", HOSTED),
    ],
)
def test_changes_runner_expression_splits_trusted_and_untrusted(
    event: dict, attempt: int, kill_switch: str, expected: object
) -> None:
    """Evaluate the routing expression the way GitHub would."""
    expression = load_ci_jobs()["changes"]["runs-on"]
    inner = expression.removeprefix("${{ fromJSON(").removesuffix(") }}")
    values = {
        "github.run_attempt == 1": attempt == 1,
        "vars.CI_CONTROL_RUNNERS != 'hosted'": kill_switch != "hosted",
        "github.event_name == 'push'": event["event_name"] == "push",
        "github.event_name == 'schedule'": event["event_name"] == "schedule",
        "github.event_name == 'pull_request'": event["event_name"] == "pull_request",
        "github.ref == 'refs/heads/main'": event.get("ref") == "refs/heads/main",
        "github.event.pull_request.head.repo.full_name == github.repository": bool(
            event.get("same_repo")
        ),
        "github.actor != 'dependabot[bot]'": not event.get("bot"),
    }
    python = inner
    for term, value in values.items():
        python = python.replace(term, repr(value))
    python = python.replace("&&", " and ").replace("||", " or ")
    assert json.loads(eval(python)) == expected  # noqa: S307 - fixed workflow text


def test_control_jobs_require_a_current_picker_output() -> None:
    """Everything after Detect changed paths reads its inventory snapshot."""
    jobs = load_ci_jobs()
    changes = jobs["changes"]
    assert changes["outputs"]["control_runner"] == (
        "${{ steps.light.outputs.control_runner }}"
    )
    assert "if" not in _pick_step("changes")
    assert changes["outputs"]["routing_attempt"] == (
        "${{ steps.light.outputs.routing_attempt }}"
    )
    for name in CONTROL_JOBS:
        assert jobs[name]["runs-on"] == (
            "${{ fromJSON(needs.changes.outputs.routing_attempt == github.run_attempt && "
            "needs.changes.outputs.control_runner || '\"ubuntu-24.04\"') }}"
        ), name
        assert "changes" in jobs[name]["needs"], name
        # Some general runners have no gh CLI.
        for step in jobs[name]["steps"]:
            script = str(step.get("run", ""))
            assert not re.search(r"(^|[\s;&|(])gh\s+(api|run|workflow)\b", script), (
                name,
                step.get("name"),
            )
    for name, output in (
        ("requirements-resolve", "requirements_runner"),
        ("backend-fast", "backend_fast_runner"),
    ):
        assert jobs[name]["runs-on"] == (
            "${{ fromJSON(needs.changes.outputs.routing_attempt == github.run_attempt && "
            f"needs.changes.outputs.{output} || '\"ubuntu-24.04\"') }}}}"
        ), name
    assert "pick-light" not in jobs
    for name in ("lint", "cli-fast"):
        assert jobs[name]["needs"] == "changes", name
        assert jobs[name]["runs-on"].endswith("|| 'ubuntu-24.04' }}"), name
        assert (
            "needs.changes.outputs.routing_attempt == github.run_attempt"
            in jobs[name]["runs-on"]
        ), name
    pick = jobs["pick-runner"]
    assert (
        pick["outputs"]["backend_runner"] == "${{ steps.pick.outputs.backend_runner }}"
    )
    assert (
        pick["outputs"]["routing_attempt"]
        == "${{ steps.pick.outputs.routing_attempt }}"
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
        assert env["CONTROL_RUNNERS"] == "${{ vars.CI_CONTROL_RUNNERS }}"
        assert env["LOCAL_PARALLELISM"] == "${{ vars.CI_LOCAL_PARALLELISM }}"
        assert env["RUN_ATTEMPT"] == "${{ github.run_attempt }}"
        assert env["RERUN_RUNNERS"] == "${{ vars.CI_RERUN_RUNNERS }}"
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


def _job(labels: list[str], status: str = "queued", name: str = "job") -> dict:
    """Return a synthetic job of an active workflow run."""
    return {"name": name, "status": status, "labels": labels}


def _pick(
    tmp_path: Path,
    mode: str,
    runners: list[dict] | str | None,
    *,
    active: dict[int, list[dict] | None] | None = None,
    hosted_used: int = 20,
    previous_jobs: list[dict] | None = None,
    **env: str,
) -> dict[str, str]:
    """Run the picker script against a fake ``gh`` and return its outputs.

    Args:
        tmp_path: Scratch directory for the fake binary and output files.
        mode: ``early`` or ``late``.
        runners: Registrations to report, raw stdout, or None for an API error.
        active: Jobs of each active run by run id; None for a failed page.
            Defaults to one run with ``hosted_used`` hosted jobs in progress.
        hosted_used: Hosted jobs in the default active run.
        previous_jobs: Jobs from attempt one of this run, or None for an API error.
        **env: Overrides for the picker environment.

    Returns:
        The ``GITHUB_OUTPUT`` key/value pairs.
    """
    if not shutil.which("jq"):
        pytest.skip("jq required to execute the picker")
    if active is None:
        active = {456: [_job([HOSTED], "in_progress")] * hosted_used}
    actions = "repos/example/repository/actions"
    ids = list(active)
    responses: dict[str, str | None] = {
        f"{actions}/runners": json.dumps({"runners": runners})
        if isinstance(runners, list)
        else runners,
        f"{actions}/runs?status=in_progress&per_page=100": json.dumps(
            {"workflow_runs": [{"id": run_id} for run_id in ids[:1]]}
        ),
        f"{actions}/runs?status=queued&per_page=100": json.dumps(
            {"workflow_runs": [{"id": run_id} for run_id in ids[1:]]}
        ),
    }
    for run_id, jobs in active.items():
        responses[f"{actions}/runs/{run_id}/jobs?per_page=100&filter=latest"] = (
            None if jobs is None else json.dumps({"jobs": jobs})
        )
    if previous_jobs is not None:
        for offset in range(0, len(previous_jobs), 100):
            page = offset // 100 + 1
            endpoint = f"{actions}/runs/123/attempts/1/jobs?per_page=100&page={page}"
            responses[endpoint] = json.dumps(
                {
                    "total_count": len(previous_jobs),
                    "jobs": previous_jobs[offset : offset + 100],
                }
            )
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
        HOSTED_LIMIT="",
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
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    print(result.stdout, end="")
    return dict(line.split("=", 1) for line in output.read_text().splitlines())


def _routes(outputs: dict[str, str]) -> list[object]:
    """Return the backend shard routes in group order."""
    return list(json.loads(outputs["backend_runner"]).values())


@pytest.mark.parametrize(
    ("hosted_used", "eligible_route"),
    [(18, HOSTED), (19, LOCAL_POSTGRES), (20, LOCAL_POSTGRES)],
)
def test_private_pool_only_receives_jobs_that_fit_its_budget(
    tmp_path: Path, hosted_used: int, eligible_route: str | list[str]
) -> None:
    """Hosted-only shards use capacity but cannot claim an idle private slot."""
    outputs = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL_POSTGRES)] * 2,
        hosted_used=hosted_used,
        BACKEND_SHARDS="3",
        PRIVATE_BACKEND_GROUPS="[2]",
    )
    assert json.loads(outputs["backend_runner"]) == {
        "1": HOSTED,
        "2": eligible_route,
        "3": HOSTED,
    }


@pytest.mark.parametrize("idle", [True, False])
def test_zero_private_eligible_shards_warn_only_with_idle_postgres(
    tmp_path: Path, idle: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    """Make an unusable plan visible when there is idle Postgres capacity."""
    outputs = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL_POSTGRES, busy=not idle)],
        BACKEND_SHARDS="3",
        PRIVATE_BACKEND_GROUPS="[]",
    )
    assert _routes(outputs) == [HOSTED] * 3
    summary = (tmp_path / "summary").read_text()
    assert "0/3 groups fit the job budget. 3 exceed it." in summary
    warning = "::warning title=No backend shards eligible for private runners"
    assert (warning in capsys.readouterr().out) == idle


@pytest.mark.parametrize(
    ("used", "expected"),
    [
        (0, [HOSTED] * 4),
        (18, [HOSTED, HOSTED, LOCAL_POSTGRES, LOCAL_POSTGRES]),
        (20, [LOCAL_POSTGRES, LOCAL_POSTGRES, HOSTED, HOSTED]),
        (35, [LOCAL_POSTGRES, LOCAL_POSTGRES, HOSTED, HOSTED]),
    ],
)
def test_backend_shards_use_free_hosted_slots_before_private(
    tmp_path: Path, used: int, expected: list[object]
) -> None:
    """Hosted first while it has free slots; idle Postgres slots next."""
    outputs = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL_POSTGRES)] * 2 + [_runner(GENERAL_GCP)] * 4,
        hosted_used=used,
        BACKEND_SHARDS="4",
        LOCAL_PARALLELISM="8",
    )
    assert _routes(outputs) == expected
    private = sum(route != HOSTED for route in expected)
    assert outputs["observed_idle"] == str(private)
    assert outputs["self_hosted"] == ("true" if private else "false")


@pytest.mark.parametrize(
    ("limit", "expected"),
    [("", [LOCAL_POSTGRES]), ("21", [HOSTED]), ("bad", [LOCAL_POSTGRES])],
)
def test_hosted_limit_is_configurable(
    tmp_path: Path, limit: str, expected: list[object]
) -> None:
    outputs = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL_POSTGRES)],
        BACKEND_SHARDS="1",
        HOSTED_LIMIT=limit,
    )
    assert _routes(outputs) == expected


def test_hosted_usage_counts_every_os_and_queued_jobs(tmp_path: Path) -> None:
    """Windows and macOS jobs share the limit; private jobs do not use it."""
    active = {
        1: [_job([HOSTED], "in_progress")] * 10
        + [_job(["windows-latest"])] * 4
        + [_job(["macos-26-intel"], "in_progress")] * 2
        + [_job([HOSTED], "completed")] * 30,
        2: [_job(["ubuntu-latest"], "waiting")] * 3
        + [_job(LOCAL_POSTGRES, "in_progress")] * 5
        + [_job(GENERAL_GCP, "in_progress")] * 5,
    }
    # 19 hosted in use: one free slot, then private.
    outputs = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL_POSTGRES)] * 2,
        active=active,
        BACKEND_SHARDS="2",
        LOCAL_PARALLELISM="8",
    )
    assert _routes(outputs) == [HOSTED, LOCAL_POSTGRES]


def test_jobs_queued_on_private_labels_use_up_idle_runners(tmp_path: Path) -> None:
    """Two runs deciding apart do not both count the same idle runner."""
    active = {
        1: [_job([HOSTED], "in_progress")] * 20,
        2: [_job(LOCAL_POSTGRES), _job(GENERAL_GCP)],
    }
    outputs = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL_POSTGRES)] * 2 + [_runner(GENERAL_GCP)] * 3,
        active=active,
        BACKEND_SHARDS="2",
        LOCAL_PARALLELISM="8",
        CLI_REQUIRED="true",
        EGRESS_REQUIRED="true",
    )
    assert _routes(outputs) == [LOCAL_POSTGRES, HOSTED]
    # Three idle general, one queued, one reserved for control jobs.
    assert json.loads(outputs["cli_linux_runner"]) == GENERAL
    assert json.loads(outputs["egress_runner"]) == HOSTED


@pytest.mark.parametrize(
    "active",
    [{1: None}, {1: [_job([HOSTED], "in_progress")] * 20, 2: None}],
)
def test_unmeasured_hosted_usage_keeps_jobs_hosted(
    tmp_path: Path, active: dict
) -> None:
    """A failed page means usage is unknown: stay hosted."""
    outputs = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL_POSTGRES)] * 2,
        active=active,
        BACKEND_SHARDS="2",
        FRONTEND_REQUIRED="true",
    )
    assert _routes(outputs) == [HOSTED, HOSTED]
    assert json.loads(outputs["frontend_runner"]) == HOSTED


def test_aws_takes_overflow_only_when_hosted_is_full(tmp_path: Path) -> None:
    """AWS is capped and only used after hosted and local are exhausted."""
    config = {"AWS_RUNNERS": "true", "BACKEND_SHARDS": "4", "AWS_MAX_SHARDS": "1"}
    full = _pick(tmp_path, "late", [_runner(LOCAL_POSTGRES)], **config)
    assert _routes(full) == [LOCAL_POSTGRES, AWS_BACKEND, HOSTED, HOSTED]
    free = _pick(tmp_path, "late", [_runner(LOCAL_POSTGRES)], hosted_used=17, **config)
    assert _routes(free) == [HOSTED, HOSTED, HOSTED, LOCAL_POSTGRES]
    off = _pick(tmp_path, "late", [], **{**config, "AWS_RUNNERS": ""})
    assert set(_routes(off)) == {HOSTED}
    unrecoverable = _pick(
        tmp_path, "late", [], **{**config, "AWS_BACKEND_RECOVERABLE": "false"}
    )
    assert set(_routes(unrecoverable)) == {HOSTED}


@pytest.mark.parametrize(("cap", "expected"), [("", 1), ("2", 2), ("0", 0), ("bad", 1)])
def test_aws_backend_cap(tmp_path: Path, cap: str, expected: int) -> None:
    outputs = _pick(
        tmp_path, "late", [], BACKEND_SHARDS="4", AWS_RUNNERS="true", AWS_MAX_SHARDS=cap
    )
    assert _routes(outputs).count(AWS_BACKEND) == expected


@pytest.mark.parametrize(
    ("limit", "busy", "expected"),
    [("", 0, 3), ("", 2, 1), ("4", 2, 2), ("bad", 3, 0)],
)
def test_busy_local_slots_count_towards_measured_parallelism(
    tmp_path: Path, limit: str, busy: int, expected: int
) -> None:
    runners = [_runner(LOCAL_POSTGRES, busy=True)] * busy + [
        _runner(LOCAL_POSTGRES)
    ] * 5
    outputs = _pick(
        tmp_path, "late", runners, BACKEND_SHARDS="5", LOCAL_PARALLELISM=limit
    )
    assert _routes(outputs).count(LOCAL_POSTGRES) == expected


@pytest.mark.parametrize(
    "env",
    [
        {"TRUSTED_SOURCE": "false"},
        {"RUN_ATTEMPT": "2"},
        {"RUNNER_READ_TOKEN": ""},
    ],
)
def test_hosted_for_disabled_untrusted_or_repeated_runs(
    tmp_path: Path, env: dict[str, str]
) -> None:
    """Unavailable inventory or rerun history and untrusted runs stay hosted."""
    runners = [_runner(LOCAL_BROWSER), _runner(LOCAL_POSTGRES)] + [
        _runner(GENERAL_GCP)
    ] * 4
    flags = {
        "AWS_RUNNERS": "true",
        "BACKEND_SHARDS": "2",
        "CLI_REQUIRED": "true",
        "REQUIREMENTS_REQUIRED": "true",
        "EGRESS_REQUIRED": "true",
        "PLUGINS_REQUIRED": "true",
        "HELM_REQUIRED": "true",
        "BROWSER_PROFILE_REQUIRED": "true",
        "FRONTEND_REQUIRED": "true",
        "LEAF_FUZZ": "true",
        "LEAF_BROWSER_FIXTURE": "true",
        "LOCAL_PARALLELISM": "8",
        **env,
    }
    for mode in ("early", "late"):
        outputs = _pick(tmp_path, mode, runners, **flags)
        for key, value in outputs.items():
            if key == "backend_runner":
                assert set(json.loads(value).values()) == {HOSTED}
            elif key.endswith("_runner"):
                assert json.loads(value) == HOSTED, (mode, key)


@pytest.mark.parametrize(
    ("labels", "runner_name", "conclusion", "force_hosted", "expected"),
    [
        ([HOSTED], "GitHub Actions 1", "failure", "", LOCAL_POSTGRES),
        (LOCAL_POSTGRES, "example-runner", "success", "", LOCAL_POSTGRES),
        (LOCAL_POSTGRES, None, "cancelled", "", LOCAL_POSTGRES),
        (LOCAL_POSTGRES, "example-runner", "failure", "", HOSTED),
        (LOCAL_POSTGRES, "example-runner", "timed_out", "", HOSTED),
        (LOCAL_POSTGRES, "example-runner", "cancelled", "", HOSTED),
        ([HOSTED], "GitHub Actions 1", "failure", "hosted", HOSTED),
    ],
)
def test_rerun_checks_the_previous_attempt_for_assigned_private_failures(
    tmp_path: Path,
    labels: list[str],
    runner_name: str | None,
    conclusion: str,
    force_hosted: str,
    expected: str | list[str],
) -> None:
    """Identify assigned private failures even on the second jobs page."""
    hosted_success = dict(_job([HOSTED], "completed"), conclusion="success")
    previous = dict(
        _job(labels, "completed"), runner_name=runner_name, conclusion=conclusion
    )
    outputs = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL_POSTGRES)],
        previous_jobs=[hosted_success] * 100 + [previous],
        RUN_ATTEMPT="2",
        RERUN_RUNNERS=force_hosted,
        BACKEND_SHARDS="2",
    )
    assert outputs["routing_attempt"] == "2"
    assert _routes(outputs) == [expected, HOSTED]


def test_hosted_light_setting_keeps_only_light_jobs_hosted(tmp_path: Path) -> None:
    """CI_LIGHT_RUNNERS=hosted leaves Postgres and browser routing alone."""
    runners = [_runner([*LOCAL_POSTGRES, "preloop-ci-browser"])] * 2 + [
        _runner(GENERAL_GCP)
    ] * 4
    flags = {
        "LIGHT_RUNNERS": "hosted",
        "BACKEND_SHARDS": "1",
        "CLI_REQUIRED": "true",
        "FRONTEND_REQUIRED": "true",
        "LOCAL_PARALLELISM": "8",
    }
    early = _pick(tmp_path, "early", runners, **flags)
    assert json.loads(early["control_runner"]) == GENERAL
    assert json.loads(early["backend_fast_runner"]) == LOCAL_POSTGRES
    for key in ("lint_runner", "cli_fast_runner"):
        assert json.loads(early[key]) == HOSTED, key
    late = _pick(tmp_path, "late", runners, **flags)
    assert _routes(late) == [LOCAL_POSTGRES]
    assert json.loads(late["frontend_runner"]) == HOSTED
    for key in ("cli_linux_runner", "cli_vuln_runner"):
        assert json.loads(late[key]) == HOSTED, key


@pytest.mark.parametrize("runners", [None, "", "null", "invalid json", "{}", []])
def test_inventory_failure_falls_back(
    tmp_path: Path, runners: list[dict] | str | None
) -> None:
    """A missing or invalid runner inventory must still return a hosted plan."""
    outputs = _pick(tmp_path, "late", runners, BACKEND_SHARDS="1")
    assert _routes(outputs) == [HOSTED]
    early = _pick(tmp_path, "early", runners)
    assert json.loads(early["control_runner"]) == HOSTED
    assert json.loads(early["lint_runner"]) == HOSTED


@pytest.mark.parametrize(
    ("runners", "env", "expected"),
    [
        ([_runner(GENERAL_GCP, busy=True)], {}, GENERAL),
        ([_runner(GENERAL_AWS)], {}, GENERAL),
        ([_runner(GENERAL_GCP, status="offline")], {}, HOSTED),
        ([_runner([*GENERAL, "gce-tests-only"])], {}, HOSTED),
        ([_runner(LOCAL_POSTGRES)], {}, HOSTED),
        ([_runner(GENERAL_GCP)], {"CONTROL_RUNNERS": "hosted"}, HOSTED),
        ([_runner(GENERAL_GCP)], {"TRUSTED_SOURCE": "false"}, HOSTED),
        ([_runner(GENERAL_GCP)], {"RUN_ATTEMPT": "2"}, HOSTED),
        ([_runner(GENERAL_GCP)], {"RUNNER_READ_TOKEN": ""}, HOSTED),
    ],
)
def test_control_jobs_need_an_online_general_runner(
    tmp_path: Path, runners: list[dict], env: dict, expected: object
) -> None:
    """Control jobs never queue on a pool with no online runner.

    They do not wait for hosted to fill: a router in the hosted queue cannot
    route anything.
    """
    outputs = _pick(tmp_path, "early", runners, hosted_used=0, **env)
    assert json.loads(outputs["control_runner"]) == expected


def test_fast_jobs_fill_hosted_then_local_then_general(tmp_path: Path) -> None:
    """Postgres work only goes to local; light work spills to general."""
    runners = [_runner(LOCAL_POSTGRES)] + [_runner(GENERAL_GCP)] * 3
    outputs = _pick(
        tmp_path,
        "early",
        runners,
        hosted_used=19,
        CLI_REQUIRED="true",
        REQUIREMENTS_REQUIRED="true",
        LOCAL_PARALLELISM="8",
    )
    # One hosted slot (Backend Fast), the local slot (Lint), then general
    # minus one reserved (CLI Fast, Requirements Resolve).
    assert json.loads(outputs["backend_fast_runner"]) == HOSTED
    assert json.loads(outputs["lint_runner"]) == LOCAL
    assert json.loads(outputs["cli_fast_runner"]) == GENERAL
    assert json.loads(outputs["requirements_runner"]) == GENERAL


def test_backend_fast_never_uses_a_runner_without_the_ci_postgres(
    tmp_path: Path,
) -> None:
    outputs = _pick(
        tmp_path,
        "early",
        [_runner(GENERAL_GCP)] * 4 + [_runner(LOCAL)],
        LOCAL_PARALLELISM="8",
    )
    assert json.loads(outputs["backend_fast_runner"]) == HOSTED
    assert json.loads(outputs["lint_runner"]) == LOCAL
    assert json.loads(outputs["cli_fast_runner"]) == HOSTED
    assert "requirements_runner" not in outputs


@pytest.mark.parametrize(
    ("preferred", "expected"),
    [
        ("", (LOCAL, GENERAL)),
        ("local", (LOCAL, HOSTED)),
        ("aws", (AWS, HOSTED)),
        ("hosted", (HOSTED, HOSTED)),
    ],
)
def test_light_pool_setting_narrows_private_choices(
    tmp_path: Path, preferred: str, expected: tuple
) -> None:
    outputs = _pick(
        tmp_path,
        "early",
        [_runner(LOCAL), _runner(AWS)] + [_runner(GENERAL_GCP)] * 2,
        BACKEND_REQUIRED="false",
        CLI_REQUIRED="true",
        AWS_RUNNERS="true",
        LIGHT_RUNNERS=preferred,
    )
    assert (
        json.loads(outputs["lint_runner"]),
        json.loads(outputs["cli_fast_runner"]),
    ) == expected


def test_browser_jobs_need_a_chromium_ready_local_slot(tmp_path: Path) -> None:
    """Frontend stays hosted; the fixture can use any local slot."""
    outputs = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL_BROWSER), _runner(LOCAL)] + [_runner(GENERAL_GCP)] * 4,
        BACKEND_REQUIRED="false",
        FRONTEND_REQUIRED="true",
        LEAF_BROWSER_FIXTURE="true",
        BROWSER_PROFILE_REQUIRED="true",
        LOCAL_PARALLELISM="8",
    )
    # Its timing-sensitive suite failed on loaded local browser slots.
    assert json.loads(outputs["frontend_runner"]) == HOSTED
    assert json.loads(outputs["browser_fixture_runner"]) == LOCAL
    assert json.loads(outputs["browser_profile_runner"]) == HOSTED
    # The slot frontend would have used goes to the next light job.
    assert json.loads(outputs["cli_vuln_runner"]) == LOCAL


@pytest.mark.parametrize("aws_enabled", ["", "true"])
def test_frontend_and_leaves_use_compatible_slots(
    tmp_path: Path, aws_enabled: str
) -> None:
    """Never claim one runner twice."""
    outputs = _pick(
        tmp_path,
        "late",
        [_runner([*LOCAL_POSTGRES, "preloop-ci-browser"])] * 2
        + [_runner(AWS_BROWSER)]
        + [_runner(AWS)] * 2,
        BACKEND_SHARDS="1",
        FRONTEND_REQUIRED="true",
        LEAF_BROWSER_FIXTURE="true",
        LEAF_FUZZ="true",
        AWS_RUNNERS=aws_enabled,
    )
    assert _routes(outputs) == [LOCAL_POSTGRES]
    assert json.loads(outputs["frontend_runner"]) == HOSTED
    assert json.loads(outputs["browser_fixture_runner"]) == LOCAL
    assert json.loads(outputs["fuzz_runner"]) == (AWS if aws_enabled else HOSTED)


def test_fuzz_needs_two_slots_of_one_kind(tmp_path: Path) -> None:
    one_hosted = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL)] * 2,
        hosted_used=19,
        BACKEND_REQUIRED="false",
        LEAF_FUZZ="true",
    )
    assert json.loads(one_hosted["fuzz_runner"]) == LOCAL
    two_hosted = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL)] * 2,
        hosted_used=18,
        BACKEND_REQUIRED="false",
        LEAF_FUZZ="true",
    )
    assert json.loads(two_hosted["fuzz_runner"]) == HOSTED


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
    for key in ("frontend_runner", "browser_fixture_runner", "cli_linux_runner"):
        assert key not in outputs


def test_late_light_jobs_follow_the_same_order(tmp_path: Path) -> None:
    outputs = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL_BROWSER)] + [_runner(GENERAL_GCP)] * 3,
        hosted_used=19,
        BACKEND_REQUIRED="false",
        CLI_REQUIRED="true",
        EGRESS_REQUIRED="true",
        PLUGINS_REQUIRED="true",
        HELM_REQUIRED="true",
        BROWSER_PROFILE_REQUIRED="true",
    )
    assert json.loads(outputs["browser_profile_runner"]) == HOSTED
    assert json.loads(outputs["cli_linux_runner"]) == LOCAL
    # The race detector needs a C compiler: egress never goes private.
    assert json.loads(outputs["egress_runner"]) == HOSTED
    assert json.loads(outputs["plugins_runner"]) == GENERAL
    assert json.loads(outputs["helm_runner"]) == GENERAL
    assert json.loads(outputs["cli_vuln_runner"]) == HOSTED


def test_picker_uses_curl_without_the_gh_cli(tmp_path: Path) -> None:
    """General runners on some hosts have no gh; the picker still measures."""
    if not shutil.which("jq"):
        pytest.skip("jq required to execute the picker")
    if shutil.which("gh", path="/usr/bin:/bin"):
        pytest.skip("a system gh shadows the curl path")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("jq", "timeout"):
        found = shutil.which(tool)
        assert found, tool
        (bin_dir / tool).symlink_to(found)
    base = "https://api.example.test/repos/example/repository/actions"
    pages = {
        f"{base}/runners?per_page=100": {
            "runners": [_runner(GENERAL_AWS)] * 3 + [_runner(LOCAL)]
        },
        f"{base}/runs?status=in_progress&per_page=100": {"workflow_runs": [{"id": 7}]},
        f"{base}/runs?status=queued&per_page=100": {"workflow_runs": []},
        f"{base}/runs/7/jobs?per_page=100&filter=latest": {
            "jobs": [_job([HOSTED], "in_progress")] * 20
        },
    }
    body = "".join(
        f"  '{url}') cat <<'EOF'\n{json.dumps(page)}\nEOF\n  ;;\n"
        for url, page in pages.items()
    )
    curl = bin_dir / "curl"
    curl.write_text(
        "#!/bin/sh\n"
        'for arg; do last="$arg"; done\n'
        'case "$*" in *"Bearer inventory-token"*|*"Bearer actions-token"*) ;;'
        " *) exit 22 ;; esac\n"
        f'case "$last" in\n{body}  *) exit 22 ;;\nesac\n'
    )
    curl.chmod(0o755)
    output = tmp_path / "output"
    output.write_text("")
    bash = shutil.which("bash")
    assert bash
    result = subprocess.run(
        [bash, str(PICKER), "early"],
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "TRUSTED_SOURCE": "true",
            "RUN_ATTEMPT": "1",
            "RUNNER_READ_TOKEN": "inventory-token",
            "GH_TOKEN": "actions-token",
            "REPO": "example/repository",
            "CLI_REQUIRED": "true",
            "GITHUB_API_URL": "https://api.example.test",
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert json.loads(outputs["control_runner"]) == GENERAL
    assert json.loads(outputs["lint_runner"]) == LOCAL
    assert json.loads(outputs["cli_fast_runner"]) == GENERAL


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
            "${{ needs.pick-runner.outputs.routing_attempt == github.run_attempt && "
            f"needs.pick-runner.outputs.{output} || '\"ubuntu-24.04\"' }}}}"
        )
        text = (root / f".github/workflows/{workflow}.yml").read_text()
        assert "fromJSON(inputs.runner || '\"ubuntu-24.04\"')" in text, workflow
        assert "default: '\"ubuntu-24.04\"'" in text, workflow


@pytest.mark.parametrize(
    ("labels", "missing"),
    [
        (LOCAL, {"postgres", "browser"}),
        (LOCAL_POSTGRES, {"browser"}),
        ([*LOCAL_POSTGRES, "preloop-ci-browser"], set()),
    ],
)
def test_missing_capability_labels_raise_a_warning(
    tmp_path: Path, labels: list[str], missing: set[str]
) -> None:
    """Online local runners without a capability label must not idle quietly."""
    _pick(tmp_path, "late", [_runner(labels)] * 3, BACKEND_SHARDS="1")
    summary = (tmp_path / "summary").read_text()
    for capability in ("postgres", "browser"):
        flagged = f"none with preloop-ci-{capability}" in summary
        assert flagged == (capability in missing), capability


@pytest.mark.parametrize(
    ("runners", "light", "expected"),
    [
        ([_runner(LOCAL)] * 3, "", HOSTED),
        ([_runner(LOCAL)] * 3 + [_runner(GENERAL_GCP)] * 2, "local", GENERAL),
        ([_runner(GENERAL_GCP)] * 2, "hosted", HOSTED),
    ],
)
def test_requirements_resolve_needs_an_ubuntu_runner(
    tmp_path: Path, runners: list[dict], light: str, expected: object
) -> None:
    """Debian 12's Python 3.11.2 cannot resolve the docs lock."""
    outputs = _pick(
        tmp_path,
        "early",
        runners,
        BACKEND_REQUIRED="false",
        REQUIREMENTS_REQUIRED="true",
        LIGHT_RUNNERS=light,
        LOCAL_PARALLELISM="8",
    )
    assert json.loads(outputs["requirements_runner"]) == expected


def test_frontend_browser_shards_stay_hosted() -> None:
    """Only the checks leg can consume the frontend picker output."""
    frontend = load_ci_jobs()["test-frontend"]
    assert frontend["runs-on"] == (
        "${{ fromJSON(matrix.kind == 'checks' && "
        "needs.pick-runner.outputs.routing_attempt == github.run_attempt && "
        """needs.pick-runner.outputs.frontend_runner || '"ubuntu-24.04"') }}"""
    )


def test_too_many_active_runs_count_as_a_full_hosted_pool(tmp_path: Path) -> None:
    """The scan stops at its run cap instead of paging every run's jobs."""
    active: dict[int, list[dict] | None] = {run: None for run in range(1, 42)}
    outputs = _pick(
        tmp_path,
        "late",
        [_runner(LOCAL_POSTGRES)],
        active=active,
        BACKEND_SHARDS="2",
    )
    # No job page was read (each would fail), yet the plan is not all hosted.
    assert _routes(outputs) == [LOCAL_POSTGRES, HOSTED]
    assert "hosted counted as full" in (tmp_path / "summary").read_text()


def test_unreadable_hosted_usage_is_reported(tmp_path: Path) -> None:
    """A failed scan routes hosted and says so instead of failing silently."""
    _pick(tmp_path, "late", [_runner(LOCAL_POSTGRES)], active={1: None})
    assert "could not measure hosted usage" in (tmp_path / "summary").read_text()


def test_hosted_control_jobs_use_the_hosted_budget(tmp_path: Path) -> None:
    """Control jobs on hosted runners leave fewer slots for the fast jobs."""
    outputs = _pick(
        tmp_path,
        "early",
        [_runner(LOCAL_POSTGRES)] * 3,
        hosted_used=14,
        CLI_REQUIRED="true",
        CONTROL_RUNNERS="hosted",
        LOCAL_PARALLELISM="8",
    )
    # 6 free minus 4 control jobs: Backend Fast and Lint take the last two.
    assert json.loads(outputs["control_runner"]) == HOSTED
    assert json.loads(outputs["backend_fast_runner"]) == HOSTED
    assert json.loads(outputs["lint_runner"]) == HOSTED
    assert json.loads(outputs["cli_fast_runner"]) == LOCAL


def test_hosted_control_setting_keeps_general_for_light_jobs(tmp_path: Path) -> None:
    """CI_CONTROL_RUNNERS=hosted moves only the control jobs."""
    outputs = _pick(
        tmp_path,
        "early",
        [_runner(GENERAL_GCP)] * 3,
        BACKEND_REQUIRED="false",
        REQUIREMENTS_REQUIRED="true",
        CONTROL_RUNNERS="hosted",
    )
    assert json.loads(outputs["control_runner"]) == HOSTED
    assert json.loads(outputs["lint_runner"]) == GENERAL
    assert json.loads(outputs["requirements_runner"]) == GENERAL
