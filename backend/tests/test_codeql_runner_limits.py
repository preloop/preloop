"""Guard CodeQL resource limits on shared self-hosted runners."""

import re
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/codeql.yml"


def test_codeql_limits_shared_runners_without_constraining_hosted() -> None:
    """Init limits cover extraction and analysis only on self-hosted runners."""
    workflow = yaml.safe_load(WORKFLOW.read_text())
    steps = workflow["jobs"]["analyze"]["steps"]
    init = next(step for step in steps if step["name"] == "Initialize CodeQL")
    analyze = next(step for step in steps if step["name"] == "Perform CodeQL analysis")

    # One-job AWS pool instances have 8 GiB to themselves.
    assert init["with"]["ram"] == (
        "${{ startsWith(runner.name, 'ci-aws-') && '6144' || "
        "(runner.environment == 'self-hosted' && '2560' || '') }}"
    )
    assert init["with"]["threads"] == (
        "${{ runner.environment == 'self-hosted' && '2' || '' }}"
    )
    assert "ram" not in analyze["with"]
    assert "threads" not in analyze["with"]


def test_large_codeql_scans_never_use_shared_runners() -> None:
    """JavaScript runs out of memory there and Python out of time."""
    workflow = yaml.safe_load(WORKFLOW.read_text())
    assert workflow["jobs"]["analyze"]["runs-on"].startswith(
        """${{ contains(fromJSON('["javascript-typescript","python"]'), """
        "matrix.language) && 'ubuntu-24.04' || "
    )


def test_javascript_codeql_sets_up_node_before_extraction() -> None:
    """The JavaScript extractor has Node on self-hosted ubuntu-latest runners."""
    workflow = yaml.safe_load(WORKFLOW.read_text())
    steps = workflow["jobs"]["analyze"]["steps"]
    setup_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Set up Node.js for CodeQL"
    )
    setup = steps[setup_index]
    assert setup["if"] == "matrix.language == 'javascript-typescript'"
    assert re.fullmatch(r"actions/setup-node@[0-9a-fA-F]{40}", setup["uses"])
    assert setup["with"]["node-version"] == "22"
    assert setup["with"]["package-manager-cache"] is False
    assert setup_index < next(
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Initialize CodeQL"
    )


def test_go_codeql_sets_up_go_before_autobuild() -> None:
    """Go analysis has a toolchain even on self-hosted ubuntu-latest runners."""
    workflow = yaml.safe_load(WORKFLOW.read_text())
    steps = workflow["jobs"]["analyze"]["steps"]
    setup_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Set up Go for CodeQL"
    )
    setup = steps[setup_index]
    assert setup["if"] == "matrix.language == 'go'"
    assert re.fullmatch(r"actions/setup-go@[0-9a-fA-F]{40}", setup["uses"])
    assert setup["with"]["go-version-file"] == "cli/go.mod"
    assert setup["with"]["cache"] is False
    assert setup_index < next(
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Initialize CodeQL"
    )


def test_codeql_avoids_private_ubuntu_latest_alias() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text())
    for job in ("changes", "analyze"):
        runner = workflow["jobs"][job]["runs-on"]
        assert "inputs.runner_routes" in runner
        assert "ubuntu-24.04" in runner
        assert "ubuntu-latest" not in runner


@pytest.mark.parametrize(
    ("filename", "job"),
    [
        ("zizmor.yml", "zizmor"),
        ("docs.yml", "build"),
        ("secret-scan.yml", "gitleaks"),
        ("preloop-flow-trigger.yml", "trigger"),
    ],
)
def test_pr_support_jobs_avoid_private_ubuntu_latest_alias(
    filename: str, job: str
) -> None:
    workflow = yaml.safe_load(WORKFLOW.with_name(filename).read_text())
    assert workflow["jobs"][job]["runs-on"] == (
        "${{ fromJSON(inputs.runner || '\"ubuntu-24.04\"') }}"
    )


def test_codeql_scans_shipped_code_without_test_suites() -> None:
    """Analysis skips test suites but never excludes production code."""
    workflow = yaml.safe_load(WORKFLOW.read_text())
    steps = workflow["jobs"]["analyze"]["steps"]
    init = next(step for step in steps if step["name"] == "Initialize CodeQL")
    config_path = init["with"]["config-file"]
    assert config_path == "./.github/codeql/codeql-config.yml"
    root = WORKFLOW.parents[2]
    config = yaml.safe_load((root / config_path).read_text())
    ignored = config["paths-ignore"]
    assert "backend/tests" in ignored
    # Only test suites and vendored dependencies may be ignored: any entry
    # outside them (e.g. ``backend/preloop/api``) drops production code.
    for path in ignored:
        parts = path.strip("/").split("/")
        assert parts[-1] in {"tests", "manual_tests", "node_modules"}, path
