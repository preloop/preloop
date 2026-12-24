"""Protect the browser shard budget and full frontend job coverage."""

import json
from pathlib import Path
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from ci_frontend_shards import MAX_SESSIONS_PER_SHARD, plan  # noqa: E402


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
        "Check formatting and types",
        "Production build",
        "Run frontend config and fleet-map tests",
        "CSP violation sweep",
    ]
    assert all(steps[name]["if"] == "matrix.kind == 'checks'" for name in checks)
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


def test_checks_job_with_the_csp_sweep_never_uses_private_runners() -> None:
    """The sweep runs past the job's time limit on most private AWS runners."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    frontend = jobs["test-frontend"]
    sweep = next(
        step for step in frontend["steps"] if step.get("name") == "CSP violation sweep"
    )
    assert sweep["if"] == "matrix.kind == 'checks'"
    assert frontend["runs-on"].startswith(
        "${{ matrix.kind == 'checks' && 'ubuntu-24.04' || (fromJSON("
    )
    # Browser legs still follow the routes picked for the first attempt.
    assert "needs.pick-runner.outputs.routes" in frontend["runs-on"]
