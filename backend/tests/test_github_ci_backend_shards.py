"""Guard GitHub Actions backend test sharding against config drift.

The suite is partitioned into complete files before collection, then coverage
is combined before the 88% floor. The shard count and matrix group list
must stay in lockstep, and the floor must not run on a single shard.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tomllib
from types import ModuleType

import pytest
import yaml
from pathlib import Path

from tests.ci_workflow import REPO_ROOT, load_ci_jobs, step_script

PYPROJECT = REPO_ROOT / "pyproject.toml"

BACKEND_TEST_SPLITS = 6


def test_pytest_plugins_are_dev_dependencies() -> None:
    """CI installs ``.[dev]`` from the hash-pinned lock, so the plugins must be there."""
    with PYPROJECT.open("rb") as handle:
        data = tomllib.load(handle)
    dev = data["project"]["optional-dependencies"]["dev"]
    assert any(item.startswith("pytest-split") for item in dev)
    assert any(item.startswith("pytest-xdist") for item in dev)
    lock = (REPO_ROOT / ".github/requirements/app-dev.txt").read_text()
    assert "\npytest-xdist==" in lock


def test_backend_shards_partition_before_collection() -> None:
    """Each matrix group must match the pre-collection file partition."""
    backend = load_ci_jobs()["test-backend"]
    groups = backend["strategy"]["matrix"]["group"]
    assert groups == "${{ fromJSON(needs.backend-plan.outputs.groups) }}"
    assert backend["name"] == (
        "Backend Tests (${{ matrix.group }}/${{ needs.backend-plan.outputs.count }})"
    )
    assert backend["strategy"]["fail-fast"] is False
    assert "max-parallel" not in backend["strategy"]

    script = step_script(backend, "Run tests")
    assert "scripts/run_backend_shard.py run --plan backend-shard-plan.json" in script
    assert '--group "$SHARD_GROUP"' in script
    assert '--workers "$SHARD_WORKERS"' in script
    run_env = next(s for s in backend["steps"] if s.get("name") == "Run tests")["env"]
    assert run_env["SHARD_WORKERS"] == (
        "${{ steps.shard-workers.outputs.count || 'auto' }}"
    )
    assert "backend-plan" in backend["needs"]
    assert "needs.backend-plan.result == 'success'" in backend["if"]
    assert "--splits" not in script
    assert "--splitting-algorithm" not in script
    assert "--cov-fail-under" not in script
    prepare = step_script(backend, "Prepare Postgres")
    assert "scripts/ci_postgres.py prepare" in prepare
    drop = next(
        step for step in backend["steps"] if step.get("name") == "Drop CI database"
    )
    # Runs after test failures, but not when Python never got set up
    # (a failed checkout would otherwise add a misleading exit 127).
    assert drop.get("if") == "always() && steps.setup-python.outcome == 'success'"
    assert any(step.get("id") == "setup-python" for step in backend["steps"])
    assert "scripts/ci_postgres.py drop" in drop["run"]
    assert backend["services"]["postgres"]["ports"] == ["20000-29999:5432"]
    # A hang bound for whole-suite shards (FULL_JOB_BUDGET), not a speed target.
    assert backend["timeout-minutes"] == 40
    coverage_upload = next(
        step for step in backend["steps"] if step.get("name") == "Upload coverage data"
    )
    assert "always()" not in str(coverage_upload.get("if", ""))
    assert backend["env"]["COVERAGE_FILE"] == "coverage-data.${{ matrix.group }}"
    assert backend["env"]["PRELOOP_DISABLE_TELEMETRY"] == "true"


def test_subscription_cli_is_prebuilt_only_for_its_shard() -> None:
    steps = load_ci_jobs()["test-backend"]["steps"]
    names = [step.get("name") for step in steps]
    build = names.index("Build CLI for subscription tests")
    assert names.index("Set up Go for CLI integration fixtures") < build
    assert build < names.index("Run tests")
    step = steps[build]
    assert step["if"] == "steps.needs.outputs.subscription_cli == 'true'"
    assert step["working-directory"] == "cli"
    assert 'go build -o "$binary" ./cmd/preloop' in step["run"]
    assert 'printf \'PRELOOP_TEST_CLI=%s\\n\' "$binary" >> "$GITHUB_ENV"' in step["run"]


def test_shards_load_one_prepared_schema_and_can_do_without_it() -> None:
    """One job migrates; a failure there must not stop or skip the shards."""
    jobs = load_ci_jobs()
    schema, backend = jobs["backend-schema"], jobs["test-backend"]
    steps = [step.get("name") for step in backend["steps"]]

    assert "backend-schema" in backend["needs"]
    assert "backend-schema" not in backend["if"]
    download = backend["steps"][steps.index("Download the prepared schema")]
    assert download["continue-on-error"] is True
    assert download["with"]["name"] == "backend-schema"
    assert (
        steps.index("Prepare Postgres")
        < steps.index("Download the prepared schema")
        < steps.index("Restore initialised schema template")
    )

    dump = schema["env"]["PRELOOP_CI_SCHEMA_DUMP"]
    assert backend["env"]["PRELOOP_CI_SCHEMA_DUMP"] == dump
    upload = next(
        s for s in schema["steps"] if s.get("with", {}).get("name") == "backend-schema"
    )
    assert upload["with"]["path"] == dump
    # The same server version has to write and read the dump.
    images = {job["services"]["postgres"]["image"] for job in (schema, backend)}
    assert len(images) == 1


def test_backend_coverage_job_combines_shards_before_floor() -> None:
    """The 88% floor applies only to the combined coverage data."""
    jobs = load_ci_jobs()
    coverage = jobs["ci"]
    assert "test-backend-coverage" not in jobs
    assert "changes" in coverage["needs"]
    assert "test-backend" in coverage["needs"]

    install = step_script(coverage, "Install coverage")
    assert ".github/requirements/coverage.txt" in install
    assert "--require-hashes" in install

    script = step_script(coverage, "Combine coverage and enforce floor")
    assert "coverage combine" in script
    assert "--fail-under=88" in script
    assert 'for group in $(seq 1 "$SHARDS")' in script
    assert 'if [ "$BACKEND_FULL" = "true" ]' in script
    # Backend Fast files leave the shard plan; their coverage joins in.
    assert "coverage-shards/coverage-data.fast" in script
    assert ".fast_deduped" in script
    step = next(
        s
        for s in coverage["steps"]
        if s.get("name") == "Combine coverage and enforce floor"
    )
    # Approval reruns enforce the full floor independently of XML upload.
    upload = next(s for s in coverage["steps"] if s.get("name") == "Upload coverage")
    assert step["env"] == {
        "SHARDS": "${{ needs.backend-plan.outputs.count }}",
        "BACKEND_FULL": "${{ needs.backend-plan.outputs.backend_full }}",
        "UPLOAD_COVERAGE": upload["if"],
    }


def test_coverage_lock_matches_app_dev_lock() -> None:
    """coverage.txt must pin the same coverage.py version as app-dev.txt.

    The combine/report job reads data files written by the shards, which use
    app-dev.txt; a version mismatch can make ``coverage combine`` reject or
    misread them.
    """
    coverage_version = _pinned_version(
        REPO_ROOT / ".github" / "requirements" / "coverage.txt", "coverage"
    )
    app_dev_version = _pinned_version(
        REPO_ROOT / ".github" / "requirements" / "app-dev.txt", "coverage"
    )
    assert coverage_version is not None, "coverage.txt must pin coverage==<version>"
    assert app_dev_version is not None, "app-dev.txt must pin coverage==<version>"
    assert coverage_version == app_dev_version


def _pinned_version(lock_path: Path, package: str) -> str | None:
    """Return the pinned ``package==x.y.z`` version from a requirements lock."""
    prefix = f"{package}=="
    with lock_path.open(encoding="utf-8") as handle:
        for line in handle:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            # Requirement lines may be backslash-continued; the first physical
            # line holds the name==version specifier.
            requirement = stripped.split("\\")[0].strip()
            if requirement.startswith(prefix):
                return requirement[len(prefix) :].strip()
    return None


def _path_filters() -> str:
    """Return the paths-filter document from the changes job."""
    policy = json.loads((REPO_ROOT / ".github/ci-policy.json").read_text())
    return yaml.safe_dump(policy["legacy"])


def _filter_patterns(filters: str, name: str) -> list[str]:
    """Return the include and exclude globs for one named filter."""
    patterns: list[str] = []
    collecting = False
    for line in filters.splitlines():
        if line.startswith(f"{name}:"):
            collecting = True
            continue
        if collecting and line and not line[:1].isspace() and line.endswith(":"):
            break
        if not collecting:
            continue
        stripped = line.strip()
        if stripped.startswith("- "):
            patterns.append(stripped[2:].strip("'\""))
    return patterns


def test_docs_lock_exclusion_kept_for_comparison_and_full_override() -> None:
    """The legacy filter still excludes the mkdocs lock; the override wins.

    The legacy backend filter keeps its docs-lock exclusion so the comparison
    decision is unchanged, but ``requirements/**`` is a full-suite path, so a
    docs-lock change now runs the full tier (approved dependency override).

    ``requirements/docs.txt`` is the docs build lock. Backend shards install
    ``.github/requirements/app-dev.txt``. Requirements Resolve still sees the
    docs lock, because that job is the one that checks hash-pinned locks.
    """
    filters = _path_filters()
    backend = _filter_patterns(filters, "backend")
    requirements = _filter_patterns(filters, "requirements")
    assert "!requirements/docs.in" in backend
    assert "!requirements/docs.txt" in backend
    assert "requirements/**" in requirements
    assert "!requirements/docs.in" not in requirements
    assert "!requirements/docs.txt" not in requirements
    # These exclusions are preserved for comparison. The approved dependency
    # override now expands docs-lock changes to the full validation tier.
    policy = json.loads((REPO_ROOT / ".github/ci-policy.json").read_text())
    assert "requirements/**" in policy["sensitive"]


def test_ci_does_not_publish_container_images() -> None:
    """CI must not push images. Release.yml does that, on version tags only.

    The old ``build-and-push`` job published after the coverage floor. A
    shard pass is no longer an image publish, so the job and its registry
    login are gone.
    """
    jobs = load_ci_jobs()
    assert "build-and-push" not in jobs
    for name, job in jobs.items():
        permissions = job.get("permissions") or {}
        assert permissions.get("packages") != "write", name
        for step in job.get("steps") or []:
            uses = str(step.get("uses") or "")
            assert "docker/build-push-action" not in uses, name
            assert "docker/login-action" not in uses, name


def test_ci_aggregator_fails_when_changes_fails() -> None:
    """A crashed path-filter job must not leave the required check green."""
    jobs = load_ci_jobs()
    aggregator = jobs["ci"]
    assert aggregator["needs"][0] == "changes"
    assert "changes" in aggregator["needs"]
    script = step_script(
        aggregator, "Enforce exact expected results and record candidate timings"
    )
    assert "python3 scripts/ci_receipt.py" in script
    assert "toJSON(needs)" in str(aggregator)


def test_browser_profile_does_not_require_sudo_on_self_hosted() -> None:
    """Self-hosted jobs install browsers, while host setup owns OS packages."""
    job = load_ci_jobs()["test-browser-profile"]
    step = next(
        step
        for step in job["steps"]
        if step.get("name") == "Install pinned Playwright MCP and Chromium"
    )
    assert step["env"]["WITH_DEPS"] == (
        "${{ runner.environment == 'github-hosted' && '--with-deps' || '' }}"
    )
    assert "npm ci" in step["run"]
    assert "npx playwright install $WITH_DEPS chromium" in step["run"]
    assert "PRELOOP_BROWSER_CI" in str(job)


def test_subscription_compatibility_installs_a_verified_lock() -> None:
    """The extra SQLAlchemy version must retain CI's pinned/hash-verified installs."""
    backend = load_ci_jobs()["test-backend"]
    step = next(
        step
        for step in backend["steps"]
        if step.get("name") == "Check subscription aggregates with current SQLAlchemy"
    )
    assert (
        step["if"]
        == "matrix.group == fromJSON(needs.backend-plan.outputs.compatibility_group)"
    )
    install = step["run"]
    assert "--require-hashes -r .github/requirements/sqlalchemy-21.txt" in install
    assert "test_subscription_columns_drivers.py" in install
    version = _pinned_version(
        REPO_ROOT / ".github" / "requirements" / "sqlalchemy-21.txt", "sqlalchemy"
    )
    assert version is not None and version.startswith("2.1.")
    paths = _filter_patterns(_path_filters(), "backend")
    assert ".github/requirements/sqlalchemy-21.in" in paths
    assert ".github/requirements/sqlalchemy-21.txt" in paths


def test_backend_plan_job_enforces_wall_time_budget() -> None:
    """The matrix is generated once from recorded durations and selected tests."""
    plan = load_ci_jobs()["backend-plan"]
    restore = next(s for s in plan["steps"] if s.get("id") == "durations")
    assert restore["uses"].startswith("actions/cache/restore@")
    assert restore["with"]["restore-keys"] == "pytest-durations-"
    name = "Plan shards within the wall-time budget"
    script = step_script(plan, name)
    assert "plan --budget" in script
    assert "--selection ci-selection.json" in script
    names = [s.get("name") for s in plan["steps"]]
    assert names.index("Download test selection") < names.index(name)
    assert ".github/backend-shard-durations.json" in script


def test_main_runs_refresh_durations_for_pull_requests() -> None:
    """Only green main runs write the durations cache that PRs restore."""
    job = load_ci_jobs()["backend-durations"]
    assert "needs.test-backend.result == 'success'" in job["if"]
    assert "github.ref == 'refs/heads/main'" in job["if"]
    assert "pull_request" not in job["if"]
    # A selective run times only its own files; never let it be the cache.
    assert "needs.changes.outputs.backend_full == 'true'" in job["if"]
    script = step_script(job, "Convert JUnit times to node durations")
    assert '--shards "$SHARDS"' in script
    convert = next(
        s for s in job["steps"] if s.get("name", "").startswith("Convert JUnit")
    )
    assert convert["env"]["SHARDS"] == "${{ needs.backend-plan.outputs.count }}"
    save = next(
        s for s in job["steps"] if s.get("name") == "Save durations for pull requests"
    )
    assert save["uses"].startswith("actions/cache/save@")
    assert save["with"]["key"].startswith("pytest-durations-")


def test_coverage_job_summarises_actual_shard_durations() -> None:
    coverage = load_ci_jobs()["ci"]
    script = step_script(coverage, "Summarise actual shard durations")
    assert '--shards "$SHARDS" --summary' in script
    step = next(
        s
        for s in coverage["steps"]
        if s.get("name") == "Summarise actual shard durations"
    )
    assert step["env"]["SHARDS"] == "${{ needs.backend-plan.outputs.count }}"


def _load_refresh_durations() -> ModuleType:
    """Import ``scripts/ci_refresh_durations.py`` without a package."""
    path = REPO_ROOT / "scripts" / "ci_refresh_durations.py"
    spec = importlib.util.spec_from_file_location("ci_refresh_durations", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_shard_report(directory: Path, shard: int, seconds: float) -> None:
    """Write a passing JUnit report the way a backend shard uploads it."""
    (directory / f"test-results.{shard}.xml").write_text(
        f'<testsuites><testsuite name="pytest" time="{seconds}">'
        '<testcase classname="backend.tests.test_github_ci_backend_shards" '
        'name="test_pytest_plugins_are_dev_dependencies" time="0.5"/>'
        "</testsuite></testsuites>"
    )


@pytest.mark.parametrize("shards", [1, BACKEND_TEST_SPLITS])
def test_refresh_durations_reads_one_shard_and_many(
    shards: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A selective one-shard run must summarise like a whole-suite run.

    download-artifact extracts a lone pattern match without its artifact
    directory, so CI merges every shard into one flat directory.
    """
    module = _load_refresh_durations()
    for shard in range(1, shards + 1):
        _write_shard_report(tmp_path, shard, 60.0 if shard == shards else 10.0)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(
        sys,
        "argv",
        ["ci_refresh_durations.py", str(tmp_path), "--shards", str(shards)]
        + ["--summary"],
    )
    module.main()
    out = capsys.readouterr().out
    assert f"- shard {shards}: 60.0s" in out
    assert out.count("- shard ") == shards
    median = 60.0 if shards == 1 else 10.0
    assert f"max / median {median:.1f}s = {60 / median:.3f}" in out


def test_zero_median_has_no_duration_ratio(tmp_path: Path) -> None:
    """Two zero-duration reports make the median zero even with a slow shard."""
    for shard, seconds in enumerate((0.0, 0.0, 3.0), start=1):
        _write_shard_report(tmp_path, shard, seconds)
    summary = _load_refresh_durations().summarise(sorted(tmp_path.glob("*.xml")))
    assert "max 3.0s / mean 1.0s = 3.000" in summary
    assert "max / median" not in summary


def test_refresh_durations_rejects_a_missing_shard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shard that uploaded nothing must still fail the summary."""
    module = _load_refresh_durations()
    _write_shard_report(tmp_path, 1, 10.0)
    _write_shard_report(tmp_path, 3, 30.0)
    monkeypatch.setattr(
        sys,
        "argv",
        ["ci_refresh_durations.py", str(tmp_path), "--shards", "3", "--summary"],
    )
    with pytest.raises(ValueError, match="exactly one report from each of 3"):
        module.main()


def _run_refresh(
    module: ModuleType,
    directory: Path,
    shards: int,
    monkeypatch: pytest.MonkeyPatch,
    *extra: str,
) -> None:
    """Run the script's ``main`` as the aggregate job does."""
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(
        sys,
        "argv",
        ["ci_refresh_durations.py", str(directory), "--shards", str(shards), *extra],
    )
    module.main()


@pytest.mark.parametrize("identity", ["", 'name="only"', 'classname="only"'])
def test_refresh_durations_ignores_an_unidentified_junit_entry(
    tmp_path: Path, identity: str
) -> None:
    report = tmp_path / "test-results.1.xml"
    report.write_text(
        '<testsuites><testsuite name="pytest" tests="1" failures="0" errors="0">'
        f'<testcase {identity} time="0.000"/>'
        '<testcase classname="backend.tests.test_github_ci_backend_shards" '
        'name="test_pytest_plugins_are_dev_dependencies" time="0.5"/>'
        "</testsuite></testsuites>"
    )

    assert _load_refresh_durations().read_durations([report], REPO_ROOT) == {
        "backend/tests/test_github_ci_backend_shards.py"
        "::test_pytest_plugins_are_dev_dependencies": 0.5
    }


def test_refresh_durations_rejects_an_anonymous_junit_error(tmp_path: Path) -> None:
    report = tmp_path / "test-results.1.xml"
    report.write_text(
        '<testsuite><testcase time="0.000"><error/></testcase></testsuite>'
    )

    with pytest.raises(ValueError, match="Only successful shard reports"):
        _load_refresh_durations().read_durations([report], REPO_ROOT)


def test_refresh_durations_ignores_a_stale_report_from_an_earlier_attempt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A full re-run that plans fewer shards must not fail on a leftover.

    Artifacts persist across attempts of one run, so attempt 3 planning 142
    shards still downloads ``backend-test-results-143`` from attempt 2. That
    report is neither summarised nor counted into durations.
    """
    module = _load_refresh_durations()
    for shard in range(1, 143):
        _write_shard_report(tmp_path, shard, 10.0)
    (tmp_path / "test-results.143.xml").write_text(
        '<testsuites><testsuite name="pytest" time="999">'
        '<testcase classname="backend.tests.test_github_ci_backend_shards" '
        'name="test_ci_does_not_publish_container_images" time="99"/>'
        "</testsuite></testsuites>"
    )
    out = tmp_path / "durations.json"
    _run_refresh(module, tmp_path, 142, monkeypatch, "--summary", "--out", str(out))
    printed = capsys.readouterr().out
    assert printed.count("- shard ") == 142
    assert "shard 143" not in printed
    assert "max 10.0s" in printed
    assert json.loads(out.read_text()) == {
        "backend/tests/test_github_ci_backend_shards.py"
        "::test_pytest_plugins_are_dev_dependencies": 0.5
    }


def test_refresh_durations_still_rejects_a_gap_below_a_stale_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A leftover above the plan cannot stand in for a missing planned shard."""
    module = _load_refresh_durations()
    for shard in (1, 2, 4):
        _write_shard_report(tmp_path, shard, 10.0)
    with pytest.raises(ValueError, match="exactly one report from each of 3"):
        _run_refresh(module, tmp_path, 3, monkeypatch, "--summary")


def test_refresh_durations_accepts_more_shards_than_an_earlier_attempt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A later attempt planning more shards uploads every one of its own.

    Reports ``1..N`` of the earlier, smaller plan are overwritten by the new
    attempt (``overwrite: true``), and the new ones above it are required.
    """
    module = _load_refresh_durations()
    for shard in range(1, 6):
        _write_shard_report(tmp_path, shard, 10.0)
    _run_refresh(module, tmp_path, 5, monkeypatch, "--summary")
    assert capsys.readouterr().out.count("- shard ") == 5
    with pytest.raises(ValueError, match="exactly one report from each of 7"):
        _run_refresh(module, tmp_path, 7, monkeypatch, "--summary")


def test_refresh_durations_after_rerunning_only_failed_shards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Re-running failed jobs keeps the plan; passed shards keep their reports.

    Only the re-run shards upload again, so the set is still exactly
    ``1..N`` and passes; a shard that never uploaded in any attempt fails.
    """
    module = _load_refresh_durations()
    for shard in (1, 2, 4):
        _write_shard_report(tmp_path, shard, 10.0)
    with pytest.raises(ValueError, match="exactly one report from each of 4"):
        _run_refresh(module, tmp_path, 4, monkeypatch, "--summary")
    _write_shard_report(tmp_path, 3, 30.0)
    _run_refresh(module, tmp_path, 4, monkeypatch, "--summary")
    assert "- shard 3: 30.0s" in capsys.readouterr().out


def test_shard_artifact_downloads_merge_into_one_layout() -> None:
    """Every pattern download must not depend on how many artifacts match."""
    jobs = load_ci_jobs()
    backend = jobs["test-backend"]
    run = step_script(backend, "Run tests")
    assert '--junitxml="test-results.$SHARD_GROUP.xml"' in run
    upload = next(s for s in backend["steps"] if s.get("name") == "Upload test results")
    assert upload["with"]["path"] == "test-results.${{ matrix.group }}.xml"
    downloads = [
        step
        for job in jobs.values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("actions/download-artifact@")
        and str(step.get("with", {}).get("pattern", "")).startswith("backend-")
    ]
    assert sorted(step["with"]["pattern"] for step in downloads) == [
        "backend-coverage-*",
        "backend-schema",
        "backend-test-results-*",
        "backend-test-results-*",
    ]
    for step in downloads:
        assert step["with"].get("merge-multiple") is True, step["name"]


def test_fast_reuses_available_schema_without_waiting_for_producer() -> None:
    """A missing or failed download leaves Fast on its migration path."""
    jobs = load_ci_jobs()
    fast, producer = jobs["backend-fast"], jobs["backend-schema"]
    assert fast["needs"] == "changes"
    assert (
        fast["services"]["postgres"]["image"]
        == producer["services"]["postgres"]["image"]
    )
    steps = fast["steps"]
    prepare = next(s for s in steps if s.get("name") == "Prepare Postgres")
    assert (
        prepare["env"]["PRELOOP_CI_POSTGRES_CONTAINER"]
        == "${{ job.services.postgres.id }}"
    )
    download = next(s for s in steps if s.get("id") == "fast-schema")
    assert download["uses"].startswith("actions/download-artifact@")
    assert download["continue-on-error"] is True
    path = (
        "${{ runner.temp }}/fast-schema-${{ github.run_id }}-${{ github.run_attempt }}"
    )
    assert download["with"] == {
        "pattern": "backend-schema",
        "merge-multiple": True,
        "path": path,
    }
    restore = next(s for s in steps if s.get("id") == "schema")
    assert restore["if"] == "steps.fast-schema.outcome == 'success'"
    assert (
        restore["env"]["PRELOOP_CI_SCHEMA_DUMP"]
        == f"{path}/{producer['env']['PRELOOP_CI_SCHEMA_DUMP']}"
    )
    assert restore["run"] == "python scripts/ci_postgres.py restore-template"
    init = next(s for s in steps if s.get("name") == "Initialize database")
    assert init["if"] == "steps.schema.outputs.hit != 'true'"
    assert (
        steps.index(prepare)
        < steps.index(download)
        < steps.index(restore)
        < steps.index(init)
    )
    assert "save-template" not in str(steps)
