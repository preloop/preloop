"""Execute CI cleanup and final-gate failure paths without runner services."""

import os
from pathlib import Path
import re
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def workflow(name: str) -> dict:
    """Load a workflow's jobs without evaluating GitHub expressions."""
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text())


@pytest.mark.parametrize(
    "first,retryable,retry,windows,paths_result,expected",
    [
        ("success", "false", "skipped", "true", "success", 0),
        ("success", "true", "success", "true", "success", 0),
        ("success", "true", "failure", "true", "success", 1),
        ("success", "true", "skipped", "true", "success", 1),
        ("failure", "false", "skipped", "true", "success", 1),
        ("success", "", "skipped", "true", "success", 1),
        ("skipped", "", "skipped", "false", "success", 0),
        ("skipped", "", "skipped", "", "success", 1),
        ("skipped", "", "skipped", "unknown", "success", 1),
        ("skipped", "", "skipped", "false", "failure", 1),
        ("success", "false", "skipped", "true", "failure", 1),
    ],
)
def test_windows_gate_never_accepts_missing_validation(
    first: str,
    retryable: str,
    retry: str,
    windows: str,
    paths_result: str,
    expected: int,
) -> None:
    """A fresh-runner retry must complete the same tests and actual scan."""
    job = workflow("windows-security.yml")["jobs"]["windows-security-tests"]
    result = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", job["steps"][0]["run"]],
        env={
            **os.environ,
            "PATHS_RESULT": paths_result,
            "WINDOWS": windows,
            "FIRST": first,
            "RETRYABLE": retryable,
            "RETRY": retry,
        },
        check=False,
    )
    assert result.returncode == expected


def test_cleanup_removes_only_its_own_temporary_environments(tmp_path: Path) -> None:
    """Exercise the exact shell cleanup against a fake shared runner layout."""
    own = tmp_path / "runner1" / "_temp"
    sibling = tmp_path / "runner2" / "_temp" / "preloop-deps"
    sibling.mkdir(parents=True)
    shared = tmp_path / "toolcache" / "preloop-uv-cache"
    shared.mkdir(parents=True)
    own.mkdir(parents=True)
    keep = own / "unrelated"
    keep.write_text("retain")
    jobs = workflow("ci.yml")["jobs"]
    steps = [
        step
        for step in jobs["test-backend"]["steps"]
        if step.get("name", "").startswith("Remove ")
    ]
    assert len(steps) == 2
    all_steps = jobs["test-backend"]["steps"]
    positions = {step.get("name"): i for i, step in enumerate(all_steps)}
    checkout = next(
        i
        for i, step in enumerate(all_steps)
        if step.get("uses", "").startswith("actions/checkout@")
    )
    assert positions["Remove abandoned job environments"] < checkout
    completed = positions["Remove completed job environments"]
    assert positions["Upload coverage data"] < completed
    assert positions["Upload test results"] < completed
    for step in steps:
        for name in ("preloop-deps", "preloop-python"):
            (own / name).mkdir()
        subprocess.run(
            ["bash", "-c", step["run"]],
            env={**os.environ, "RUNNER_TEMP": str(own)},
            check=True,
            capture_output=True,
        )
        assert not (own / "preloop-deps").exists()
        assert not (own / "preloop-python").exists()
        assert sibling.is_dir() and shared.is_dir() and keep.is_file()
    assert "always()" in steps[-1]["if"]


def test_non_pr_runs_have_unique_concurrency_groups() -> None:
    """GitHub also cancels pending runs in a shared group when cancel is false."""
    for name in (
        "windows-security.yml",
        "discovery-parity.yml",
        "secret-scan.yml",
        "scorecard.yml",
        "release.yml",
    ):
        concurrency = workflow(name)["concurrency"]
        assert (
            "github.event.pull_request.number || github.run_id" in concurrency["group"]
        )
        assert (
            concurrency["cancel-in-progress"]
            == "${{ github.event_name == 'pull_request' }}"
        )


def test_ci_leaves_main_cancellation_to_the_hosted_gate() -> None:
    """Only PR pushes use automatic cancellation."""
    ci = workflow("ci.yml")
    assert (
        "github.event.pull_request.number || github.run_id"
        in ci["concurrency"]["group"]
    )
    assert (
        ci["concurrency"]["cancel-in-progress"]
        == "${{ github.event_name == 'pull_request' }}"
    )
    gate = ci["jobs"]["main-settle"]
    assert (
        gate["if"] == "github.event_name == 'push' && github.ref == 'refs/heads/main'"
    )
    assert gate["runs-on"] == "ubuntu-24.04"
    assert gate["permissions"] == {"contents": "read", "actions": "write"}
    assert ci["jobs"]["changes"]["needs"] == "main-settle"
    assert "needs.main-settle.result == 'success'" in ci["jobs"]["changes"]["if"]
    assert "needs.main-settle.result == 'skipped'" in ci["jobs"]["changes"]["if"]
    for scan in ("codeql", "zizmor"):
        assert "branches" not in workflow(f"{scan}.yml")[True]["push"]
        assert "github.ref == 'refs/heads/main'" in ci["jobs"][f"full-{scan}"]["if"]
    assert workflow("secret-scan.yml")[True]["push"]["branches"] == ["main"]


def test_direct_selection_jobs_accept_a_skipped_transitive_main_gate() -> None:
    """A deliberate skip of the main-only ancestor cannot skip selected work."""
    jobs = workflow("ci.yml")["jobs"]
    direct = [job for job in jobs.values() if job.get("needs") == "changes"]
    assert direct
    for job in direct:
        assert "!cancelled()" in job["if"]
        assert "needs.changes.result == 'success'" in job["if"]


def test_main_matrix_publishes_actual_codeql_size_and_gate_failures_explain_skip() -> (
    None
):
    """Measure the CodeQL fan-out and report selection failures before artifact access."""
    codeql = workflow("codeql.yml")["jobs"]["changes"]["steps"]
    matrix = next(step for step in codeql if step.get("id") == "out")
    assert "count={len(include)}" in matrix["run"]
    assert (
        codeql[-1]["name"]
        == "Record main CodeQL matrix size (${{ steps.out.outputs.count }})"
    )
    ci_steps = workflow("ci.yml")["jobs"]["ci"]["steps"]
    assert ci_steps[0]["if"] == "needs.changes.result != 'success'"
    assert "Settle main CI" in ci_steps[0]["run"]


def test_parallel_pr_work_keeps_fast_cancellation() -> None:
    """Speculative suites start from selection and keep the fast merge gate."""
    jobs = workflow("ci.yml")["jobs"]
    for suite in ("test-backend", "test-frontend"):
        assert "fast" not in jobs[suite]["needs"]
        assert suite in jobs["ci"]["needs"]
    assert "fast" in jobs["ci"]["needs"]
    assert "needs.pick-runner.result == 'success'" in jobs["test-frontend"]["if"]
    cancel = jobs["cancel-fast-failure"]
    assert set(cancel["needs"]) == set(jobs["fast"]["needs"])
    assert "failure()" in cancel["if"]
    assert "head.repo.full_name == github.repository" in cancel["if"]
    assert cancel["permissions"] == {"actions": "write"}


def test_codeql_keeps_candidate_changes_and_full_label_triggers() -> None:
    """Metadata events cannot displace scans of the current code."""
    codeql = workflow("codeql.yml")
    assert set(codeql[True]["pull_request"]["types"]) == {
        "opened",
        "synchronize",
        "reopened",
        "edited",
        "labeled",
    }
    guard = codeql["jobs"]["changes"]["if"]
    for condition in (
        "github.event.changes.base.ref.from",
        "github.event.label.name == 'ci:full'",
    ):
        assert condition in guard
        assert condition in codeql["concurrency"]["group"]
    assert "github.run_id" in codeql["concurrency"]["group"]


def test_frontend_browser_cache_keys_include_linux_distribution() -> None:
    """Hosted shell archives include architecture, distribution and version."""
    frontend = workflow("ci.yml")["jobs"]["test-frontend"]
    platform = next(s for s in frontend["steps"] if s.get("id") == "playwright")
    cache = next(s for s in frontend["steps"] if s.get("id") == "browser-cache")
    assert "/etc/os-release" in platform["run"]
    assert '"$RUNNER_ARCH" "$ID" "$VERSION_ID" "$version"' in platform["run"]
    assert "steps.playwright.outputs.key" in cache["with"]["key"]
    assert cache["if"] == "runner.environment == 'github-hosted'"


def test_self_hosted_jobs_never_download_the_hosted_npm_cache() -> None:
    """A stalled archive download held a lint job until its time limit."""
    setups = [
        step["with"]
        for path in sorted((ROOT / ".github/workflows").glob("*.yml"))
        for job in workflow(path.name)["jobs"].values()
        for step in job.get("steps", [])
        if step.get("uses", "").startswith("actions/setup-node@")
        and "cache" in step["with"]
    ]
    assert len(setups) >= 7
    for setup in setups:
        assert setup["cache"] == (
            "${{ runner.environment == 'github-hosted' && 'npm' || '' }}"
        )
        assert setup["package-manager-cache"] is False


def test_secret_scanner_download_stays_bounded_and_digest_checked() -> None:
    """Keep the original install budget and fail before using a bad archive."""
    scanner = workflow("secret-scan.yml")["jobs"]["gitleaks"]
    install = next(s for s in scanner["steps"] if s.get("name") == "Install gitleaks")
    script = install["run"]
    assert "--retry 2" in script and "--retry-max-time 60" in script
    assert script.index("sha256sum --check") < script.index("tar -xzf")


def test_windows_reusable_jobs_join_the_nightly_dispatch() -> None:
    """CI includes Windows only when the selector enables nightly coverage."""
    ci = workflow("ci.yml")["jobs"]
    selected = "needs.changes.outputs.windows == 'true'"
    for job in ("test-cli-windows", "leaf-windows"):
        assert selected in ci[job]["if"]
    assert ci["leaf-parity"]["with"]["windows"] == "${{ " + selected + " }}"
    for name in ("windows-security.yml", "discovery-parity.yml"):
        assert set(workflow(name)[True]) == {"workflow_call"}
    parity = workflow("discovery-parity.yml")["jobs"]["discovery-parity"]
    assert parity["strategy"]["matrix"]["os"] == (
        "${{ fromJSON(inputs.windows && "
        """'["ubuntu-24.04","macos-26-intel","windows-latest"]' || """
        """'["ubuntu-24.04","macos-26-intel"]') }}"""
    )


def test_release_audit_is_the_windows_publication_gate() -> None:
    """Keep tag validation advisory on prereleases and required on final tags."""
    jobs = workflow("release.yml")["jobs"]
    validation = jobs["validate-windows-cli"]
    assert validation["needs"] == ["sign-windows-cli"]
    prerelease = "contains(github.ref_name, '-')"
    assert validation["continue-on-error"] == "${{ " + prerelease + " }}"
    assert "startsWith(github.ref, 'refs/tags/v')" in validation["if"]
    audit = jobs["release-audit"]
    assert "validate-windows-cli" in audit["needs"]
    assert "!cancelled()" in audit["if"]
    assert (
        f"({prerelease} || needs.validate-windows-cli.result == 'success')"
        in audit["if"]
    )
    for dependency in set(audit["needs"]) - {"validate-windows-cli"}:
        assert f"needs.{dependency}.result == 'success'" in audit["if"]
    for job in ("create-release", "publish-pypi"):
        assert "validate-windows-cli" not in jobs[job]["needs"]
        assert "release-audit" in jobs[job]["needs"]
        assert "!cancelled()" in jobs[job]["if"]
        assert "!contains(needs.*.result, 'failure')" in jobs[job]["if"]
        assert "!contains(needs.*.result, 'skipped')" in jobs[job]["if"]


def test_release_rehearsal_accepts_a_successful_empty_manifest() -> None:
    """Skipped signing and CLI builds must not suppress the rehearsal backend."""
    jobs = workflow("release.yml")["jobs"]
    manifest = jobs["cli-manifest"]
    assert "!cancelled() && !failure()" in manifest["if"]
    assert "github.event_name == 'pull_request'" in manifest["if"]
    backend = jobs["build-backend"]
    assert backend["needs"] == ["cli-manifest"]
    assert "!cancelled() && needs.cli-manifest.result == 'success'" in backend["if"]
    assert "github.event_name == 'pull_request'" in backend["if"]


def test_coverage_xml_uses_the_codecov_upload_condition() -> None:
    """The full-plan floor also applies to PRs that never upload coverage."""
    steps = {s.get("name"): s for s in workflow("ci.yml")["jobs"]["ci"]["steps"]}
    gate = steps["Combine coverage and enforce floor"]
    upload = steps["Upload coverage"]["if"]
    assert gate["env"]["UPLOAD_COVERAGE"] == upload
    assert (
        gate["env"]["BACKEND_FULL"] == "${{ needs.backend-plan.outputs.backend_full }}"
    )
    assert upload == (
        "${{ needs.changes.outputs.backend == 'true' && needs.test-backend.result == 'success' "
        "&& needs.changes.outputs.backend_full == 'true' && (github.event_name == 'push' "
        "|| github.event_name == 'schedule' || github.event_name == 'workflow_dispatch') }}"
    )


@pytest.mark.parametrize(
    "full,upload,deduped,missing,fail",
    [
        (False, False, True, "", ""),  # selective
        (True, False, True, "", ""),  # full PR
        (True, False, False, "", ""),  # approval rerun with stale fast data
        (True, True, True, "", ""),  # full push or dispatch
        (False, False, True, "2", ""),
        (False, False, True, "fast", ""),
        (False, False, True, "", "combine"),
        (True, True, True, "", "xml"),
        (True, False, False, "", "report"),
    ],
)
def test_coverage_commands(
    tmp_path: Path, full: bool, upload: bool, deduped: bool, missing: str, fail: str
) -> None:
    """Run the aggregate shell with a recording coverage command and fake jq."""
    steps = workflow("ci.yml")["jobs"]["ci"]["steps"]
    gate = next(
        s for s in steps if s.get("name") == "Combine coverage and enforce floor"
    )
    (tmp_path / "coverage-shards").mkdir()
    for group in ("1", "2", "fast"):
        if group != missing:
            (tmp_path / f"coverage-shards/coverage-data.{group}").touch()
    commands = """
        jq() { echo "$DEDUPED"; }
        coverage() { echo "$*" >> calls; test "$1" != "$FAIL"; }
    """
    result = subprocess.run(
        ["bash", "-e", "-c", commands + gate["run"]],
        cwd=tmp_path,
        env={
            **os.environ,
            "SHARDS": "2",
            "BACKEND_FULL": str(full).lower(),
            "UPLOAD_COVERAGE": str(upload).lower(),
            "DEDUPED": str(deduped).lower(),
            "FAIL": fail,
        },
        check=False,
    )
    assert result.returncode == int(bool(missing or fail))
    calls = tmp_path / "calls"
    if missing:
        assert not calls.exists()
        return
    combine = "combine coverage-shards/coverage-data.1 coverage-shards/coverage-data.2"
    expected = [combine + (" coverage-shards/coverage-data.fast" if deduped else "")]
    if upload and fail != "combine":
        expected.append("xml -o coverage.xml")
    if fail not in ("combine", "xml"):
        expected.append("report --fail-under=88" if full else "report")
    assert calls.read_text().splitlines() == expected


def test_schema_hook_excludes_only_test_trees_and_still_runs_in_ci() -> None:
    """Test-only commits need no app build. Mixed changes and CI still do."""
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    hook = next(
        entry
        for repo in config["repos"]
        for entry in repo["hooks"]
        if entry["id"] == "generate-openapi"
    )
    assert hook["types"] == ["python"]
    excluded = re.compile(hook.get("exclude", "^$"))
    assert excluded.search("backend/tests/api/test_access_requests.py")
    assert excluded.search(".github/tests/test_ci_efficiency.py")
    for path in (
        "backend/preloop/api/app.py",
        "backend/preloop/models/schemas/flow.py",
        "scripts/generate_openapi.py",
        "backend/tests_support.py",
        "other/backend/tests/example.py",
    ):
        assert not excluded.search(path)

    lint = workflow("ci.yml")["jobs"]["lint"]
    (step,) = [s for s in lint["steps"] if s.get("run") == "pre-commit run --all-files"]
    assert "generate-openapi" not in step.get("env", {}).get("SKIP", "").split(",")
