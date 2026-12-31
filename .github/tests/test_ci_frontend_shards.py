"""Protect the browser shard budget and full frontend job coverage."""

import json
from pathlib import Path
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from ci_frontend_shards import (  # noqa: E402
    CSP_SWEEP,
    MAX_SESSIONS_PER_SHARD,
    csp_groups,
    plan,
)


def test_frontend_budget_keeps_new_files_and_ignores_removed_files() -> None:
    """Costs are a planning hint. The current inventory owns membership."""
    files = ["src/one.test.ts", "src/two.test.js", "src/new.test.ts"]
    durations = {files[0]: 200.0, files[1]: 200.0, "src/removed.test.ts": 999.0}
    groups = plan(files, durations)
    assert sorted(file for group in groups for file in group["files"]) == sorted(files)
    assert all(group["seconds"] <= 300 for group in groups)
    assert len(groups) > 1


def test_frontend_new_file_cost_uses_only_current_durations() -> None:
    """Removed timings cannot skew the median or fail validation."""
    files = ["src/one.test.ts", "src/two.test.ts"]
    durations = {files[0]: 10.0, "src/removed.test.ts": 9999.0, "src/old.test.ts": 0.0}
    (group,) = plan(files, durations)
    assert group["seconds"] == 60
    assert group["files"] == files


def test_frontend_all_new_files_get_a_fallback() -> None:
    """A wholesale rename retains all current browser tests."""
    files = ["src/new.test.ts"]
    (group,) = plan(files, {"src/removed.test.ts": 9999.0})
    assert group["files"] == files
    assert group["seconds"] == 47


def test_frontend_budget_rejects_an_indivisible_file() -> None:
    """A browser session over budget must fail planning."""
    with pytest.raises(ValueError, match="exceeds the five-minute job budget"):
        plan(["src/slow.test.ts"], {"src/slow.test.ts": 260.0})


def test_typescript_format_is_checked_once_in_required_lint() -> None:
    """Keep the read-only format gate even when the frontend matrix is skipped."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    assert "lint" in jobs["fast"]["needs"]
    assert "lint" in jobs["ci"]["needs"]
    lint = jobs["lint"]["steps"]
    checks = [
        step
        for job in ("lint", "test-frontend")
        for step in jobs[job]["steps"]
        if "npm run format" in step.get("run", "")
    ]
    (check,) = checks
    assert check in lint
    assert check["run"] == "npm run format:check"
    assert check["working-directory"] == "frontend"
    assert "if" not in check and not check.get("continue-on-error")
    (commit,) = [
        step for step in lint if step.get("run") == "pre-commit run --all-files"
    ]
    assert commit["env"]["SKIP"] == "frontend-format"
    package = json.loads((ROOT / "frontend/package.json").read_text())
    assert package["scripts"]["format:check"] == 'prettier --check "src/**/*.ts"'


def test_frontend_matrix_keeps_build_config_fleet_map_and_csp() -> None:
    """All frontend checks remain in the matrix result consumed by CI."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    frontend = jobs["test-frontend"]
    assert frontend["strategy"]["matrix"]["include"] == (
        "${{ fromJSON(needs.changes.outputs.frontend_groups) }}"
    )
    assert "test-frontend" in jobs["ci"]["needs"]
    assert frontend["strategy"]["fail-fast"] is False
    assert frontend["timeout-minutes"] == 10
    steps = {step["name"]: step for step in frontend["steps"] if "name" in step}
    checks = [
        "Check frontend types",
        "Production build",
        "Run frontend config and fleet-map tests",
    ]
    assert all(steps[name]["if"] == "matrix.kind == 'checks'" for name in checks)
    assert steps["Check frontend types"]["run"] == "npm run typecheck"
    assert steps["CSP violation sweep"]["if"] == "matrix.kind == 'csp'"
    assert steps["Run browser tests"]["if"] == "matrix.kind == 'browser'"
    assert steps["Run browser tests"]["env"]["PRELOOP_TEST_CONCURRENCY"] == "2"
    package = json.loads((ROOT / "frontend/package.json").read_text())
    assert "npm run test:checks" in package["scripts"]["test"]


def test_frontend_bounds_browser_sessions_even_for_fast_files() -> None:
    """A small time estimate cannot create an oversized browser process."""
    files = [f"src/example-{index}.test.ts" for index in range(300)]
    groups = plan(files, dict.fromkeys(files, 0.1))
    assert len(groups) == 3
    assert max(len(group["files"]) for group in groups) <= MAX_SESSIONS_PER_SHARD
    assert sorted(file for group in groups for file in group["files"]) == sorted(files)


def test_checks_and_csp_jobs_never_use_private_runners() -> None:
    """The sweep runs past the job's time limit on most private AWS runners."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    frontend = jobs["test-frontend"]
    assert frontend["runs-on"].startswith(
        "${{ matrix.kind != 'browser' && 'ubuntu-24.04' || (fromJSON("
    )
    # Browser legs still follow the routes picked for the first attempt.
    assert "needs.pick-runner.outputs.routes" in frontend["runs-on"]


def test_every_csp_spec_runs_in_exactly_one_job() -> None:
    """Splitting the CSP specs must not drop one, also not a new one."""
    frontend = ROOT / "frontend"
    files = [
        path.relative_to(frontend).as_posix()
        for path in (frontend / "tests/csp").rglob("*.spec.ts")
    ]
    groups = csp_groups([*files, "tests/csp/new.spec.ts"])
    planned = [file for group in groups for file in group["files"]]
    assert sorted(planned) == sorted([*files, "tests/csp/new.spec.ts"])
    assert groups[0]["files"] == [CSP_SWEEP]
    with pytest.raises(ValueError, match="route sweep"):
        csp_groups(["tests/csp/new.spec.ts"])


def test_csp_job_names_match_the_evidence_reader() -> None:
    """Reused evidence must name every CSP job that the plan creates."""
    sys.path.insert(0, str(ROOT / "scripts/ci"))
    from reuse_tests import SUITES

    names = {group["name"] for group in csp_groups([CSP_SWEEP, "tests/csp/a.spec.ts"])}
    assert names | {"Frontend Tests"} == set(SUITES["frontend"])
