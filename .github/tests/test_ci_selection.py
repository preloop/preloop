"""Exercise conservative selection with historical diffs and boundary cases."""

import json
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_import_graph  # noqa: E402
from ci_select import (  # noqa: E402
    GUARDS,
    SMOKE,
    changed_paths,
    impacted_tests,
    matches,
    select,
)
from run_backend_shard import discover_files  # noqa: E402

POLICY = json.loads((ROOT / ".github/ci-policy.json").read_text())
INVENTORY = discover_files(ROOT)
REPLAY = json.loads((ROOT / ".github/tests/fixtures/merged-pr-paths.json").read_text())


def every_pr_gate(live: dict[str, bool]) -> bool:
    """Expect the full PR selection to leave fuzzing and Windows disabled."""
    return all(
        v == (k not in {"fuzz", "windows", "claude_org_plugin"})
        for k, v in live.items()
    )


@pytest.mark.parametrize("pr", REPLAY["prs"], ids=lambda pr: f"pr-{pr['pr']}")
def test_historical_diffs_never_reduce_live_coverage(pr: dict) -> None:
    """Every historical legacy selection survives comparison-mode rollout."""
    result = select(pr["paths"], POLICY, INVENTORY)
    assert result["mode"] == "impact"
    assert result["legacy"] == pr["legacy_jobs"]
    assert all(
        not enabled or result["live"][name]
        for name, enabled in result["legacy"].items()
    )
    assert set(result["candidate_tests"]) <= set(INVENTORY)
    assert set(result["fast_tests"]) <= set(INVENTORY)
    assert set(SMOKE) <= set(result["candidate_tests"])
    assert result["backend_count"] == len(result["candidate_tests"])
    if result["full"]:
        assert every_pr_gate(result["live"])
    if result["backend_full"]:
        assert result["candidate_tests"] == INVENTORY


def test_replay_is_the_complete_measured_cohort() -> None:
    """Do not silently shrink the historical safety sample."""
    assert len(REPLAY["prs"]) == len({p["pr"] for p in REPLAY["prs"]}) == 100
    assert sum(len(p["paths"]) for p in REPLAY["prs"]) == 1811
    assert all((ROOT / path).is_file() for path in SMOKE)


def test_migration_revision_runs_graph_guard_before_shards() -> None:
    guard = "backend/tests/models/test_alembic_single_head.py"
    inventory = sorted([*SMOKE, guard])
    revision = "backend/preloop/models/alembic/versions/new_revision.py"
    result = select([revision], POLICY, inventory, read=lambda _: "")
    assert guard in result["fast_tests"]
    assert result["candidate_tests"] == inventory
    unrelated = select(["backend/preloop/models/widget.py"], POLICY, inventory)
    assert guard not in unrelated["fast_tests"]


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/ci.yml",
        "frontend/package-lock.json",
        "cli/go.sum",
        "requirements/docs.txt",
        "backend/preloop/models/alembic/versions/new.py",
        "backend/preloop/api/auth/jwt.py",
        "backend/preloop/services/permissions.py",
        "backend/preloop/services/session.py",
        "frontend/src/services/mfa.ts",
        "cli/internal/auth/token.go",
        "environments/egress-proxy/main.go",
    ],
)
def test_sensitive_paths_force_every_validation(path: str) -> None:
    """Dependencies and security boundaries override all narrow selectors."""
    result = select([path], POLICY, INVENTORY)
    assert result["full"] and every_pr_gate(result["live"])


@pytest.mark.parametrize(
    ("event", "ref"),
    [
        ("push", "refs/tags/v1.2.3"),
        ("merge_group", "refs/heads/gh-readonly-queue/main/pr-1"),
        ("schedule", "refs/heads/main"),
        ("workflow_dispatch", "refs/heads/main"),
    ],
)
def test_full_event_never_inherits_pr_filters(event: str, ref: str) -> None:
    """Full events select the entire backend inventory and reserve Windows for nightly."""
    result = select(["docs/index.md"], POLICY, INVENTORY, event=event, ref=ref)
    assert all(
        v == (k not in {"windows", "claude_org_plugin"})
        for k, v in result["live"].items()
    )
    assert result["candidate_tests"] == INVENTORY
    assert result["backend_full"]


def test_nightly_enables_windows_tests() -> None:
    """The nightly dispatch enables Windows even on a docs-only tree."""
    result = select(
        ["docs/index.md"],
        POLICY,
        INVENTORY,
        event="workflow_dispatch",
        ref="refs/heads/main",
        tier="nightly",
    )
    assert result["live"]["windows"] is True


def test_label_expands_docs_only_changes() -> None:
    """The ci:full label selects every job and test for any diff."""
    result = select(["docs/index.md"], POLICY, INVENTORY, labels=("ci:full",))
    assert every_pr_gate(result["live"])
    assert result["backend_full"]


def test_guard_tests_run_with_every_backend_selection() -> None:
    """Whole-codebase checks have no import edge to the change they reject."""
    assert set(GUARDS) <= set(INVENTORY)
    for options in ({}, {"event": "push", "ref": "refs/heads/main"}):
        result = select(
            ["backend/preloop/services/chat_worker.py"], POLICY, INVENTORY, **options
        )
        assert set(GUARDS) <= set(result["candidate_tests"])
        assert set(GUARDS) <= set(result["shard_tests"]) | set(result["fast_tests"])
        assert not result["backend_full"]
    order = select(["backend/tests/conftest.py"], POLICY, INVENTORY)["shard_order"]
    expected = [t for t in SMOKE + GUARDS if t in order]
    assert order[: len(expected)] == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("requirements/base.txt", True),
        ("pyproject.toml", True),
        (".github/workflows/ci.yml", True),
        ("scripts/ci_select.py", True),
        ("backend/tests/conftest.py", True),
        ("scripts/init_db.py", True),
        ("backend/preloop/models/alembic/versions/new.py", False),
        ("backend/preloop/config.py", False),
        ("requirements/docs.txt", False),
        ("backend/preloop/services/policy_evaluator.py", False),
        ("backend/preloop/models/models/account.py", False),
        ("frontend/package.json", False),
    ],
)
def test_only_dependency_and_ci_changes_get_the_full_suite_at_approval(
    path: str, expected: bool
) -> None:
    """Security-sensitive source still uses selected tests."""
    assert select([path], POLICY, INVENTORY)["approval_full"] is expected


@pytest.mark.parametrize(
    "path",
    [
        "backend/tests/conftest.py",
        "backend/tests/services/audit/conftest.py",
        "backend/preloop/models/alembic/versions/new.py",
        "backend/preloop/config.py",
        "pyproject.toml",
        ".github/requirements/app-dev.txt",
        "requirements/base.txt",
        "uv.lock",
        ".github/workflows/ci.yml",
        "scripts/ci_import_graph.py",
    ],
)
def test_shared_roots_select_every_test(path: str) -> None:
    """Fixtures, migrations, config, packaging and CI files have unbounded reach."""
    tests, reason = impacted_tests([path, "docs/index.md"], INVENTORY)
    assert tests == INVENTORY
    assert reason == f"shared root: {path}"


def test_deleted_test_file_selects_nothing_extra() -> None:
    """A deleted test cannot run, and nothing that remains imports it."""
    tests, _ = impacted_tests(["backend/tests/test_deleted_example.py"], INVENTORY)
    assert tests == []


def test_test_only_diff_maps_complete_file() -> None:
    """A changed test file is never split into guessed individual nodes."""
    path = "backend/tests/endpoints/test_health.py"
    tests, _ = impacted_tests([path], INVENTORY)
    assert tests == [path]


def test_double_star_matches_root_and_nested_paths() -> None:
    """Manifest overrides include root manifests and direct PowerShell files."""
    assert matches("pyproject.toml", "**/pyproject.toml")
    assert matches("scripts/test.ps1", "scripts/**/*.ps1")
    assert matches("scripts/nested/test.ps1", "scripts/**/*.ps1")


def test_renames_include_deleted_sensitive_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real git diff must retain the old path when a security file is renamed."""
    import subprocess

    monkeypatch.chdir(tmp_path)

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Jane Doe")
    git("config", "user.email", "jane@example.com")
    (tmp_path / "auth.py").write_text("pass\n")
    git("add", ".")
    git("commit", "-qm", "initial")
    base = git("rev-parse", "HEAD")
    git("mv", "auth.py", "ordinary.py")
    git("commit", "-qm", "rename")
    assert changed_paths(base, "HEAD") == ["auth.py", "ordinary.py"]


def test_every_pr_rerun_forces_full_validation() -> None:
    """Approval reruns cannot reuse the earlier subset selector decision."""
    result = select(["docs/index.md"], POLICY, INVENTORY, attempt=2)
    assert result["full"] and every_pr_gate(result["live"])


FAKE_INVENTORY = [
    "backend/tests/endpoints/test_health.py",
    "backend/tests/services/test_widget.py",
    "backend/tests/services/test_widget_edge.py",
    "backend/tests/services/test_other.py",
    "backend/tests/api/test_uses_widget.py",
    "backend/tests/api/test_patches_widget.py",
    "backend/tests/integration/test_flows.py",
    *SMOKE,
]
FAKE_SOURCES = {
    "backend/tests/api/test_uses_widget.py": (
        "from preloop.services import (\n    other,\n    widget,\n)\n"
    ),
    "backend/tests/api/test_patches_widget.py": (
        'patch("preloop.services.widget.build")\n'
    ),
    "backend/tests/services/test_other.py": "from preloop.services import widgets\n",
}
WIDGET = "backend/preloop/services/widget.py"


def fake_read(path: str) -> str:
    """Return synthetic test sources keyed by path."""
    return FAKE_SOURCES.get(path, "")


FAKE_GRAPH = {
    path: ci_import_graph.direct_references(
        fake_read(path), ci_import_graph.module_name(path), False, is_test=True
    )
    for path in FAKE_INVENTORY
} | {WIDGET: {"top": [], "lazy": []}}


@pytest.mark.parametrize("importers", [True, False])
def test_batch_module_matches_share_an_inventory_pass(
    monkeypatch: pytest.MonkeyPatch, importers: bool
) -> None:
    """Multiple changed packages preserve prefix matches and exact imports."""
    import ci_select

    def read(path: str) -> str:
        return "from preloop.second import widgets" if path.endswith("usage.py") else ""

    index = Mock(wraps=ci_select._import_index)
    monkeypatch.setattr(ci_select, "_import_index", index)
    paths = ["backend/preloop/first/widget.py", "backend/preloop/second/widgets.py"]
    inventory = [
        "tests/test_widgets_extra.py",
        "tests/test_usage.py",
        "tests/test_x.py",
    ]
    actual = ci_select.narrow_tests(paths, inventory, read, importers=importers)
    assert actual == sorted(inventory[:2] if importers else inventory[:1])
    assert index.call_count == int(importers)


def test_module_change_maps_to_importers_and_pr_name_matches() -> None:
    """Select importers and the module-name tests from the PR tier."""
    tests, reason = impacted_tests([WIDGET], FAKE_INVENTORY, fake_read, FAKE_GRAPH)
    assert reason == (
        "import graph: 1 changed or mentioning modules select 4 test files"
    )
    assert tests == [
        "backend/tests/api/test_patches_widget.py",
        "backend/tests/api/test_uses_widget.py",
        "backend/tests/services/test_widget.py",
        "backend/tests/services/test_widget_edge.py",
    ]


def test_fast_within_budget_keeps_module_selection() -> None:
    """A cheap selection is recorded with its impact reason."""
    result = select(
        [WIDGET],
        POLICY,
        FAKE_INVENTORY,
        durations={},
        read=fake_read,
        graph=FAKE_GRAPH,
    )
    assert result["fast_reason"].startswith("direct impact:")
    assert "backend/tests/api/test_uses_widget.py" in result["fast_tests"]


def test_fast_over_budget_drops_importers_and_records_reason() -> None:
    """Importers that blow the budget leave smoke, changed and test_<mod>."""
    durations = {f"{path}::t": 1.0 for path in FAKE_INVENTORY}
    durations["backend/tests/api/test_uses_widget.py::t"] = 10_000.0
    changed = "backend/tests/services/test_other.py"
    result = select(
        [WIDGET, changed],
        POLICY,
        FAKE_INVENTORY,
        durations=durations,
        read=fake_read,
        graph=FAKE_GRAPH,
    )
    assert result["fast_reason"].startswith("over fast budget")
    assert result["fast_reason"].endswith("test_<module> files")
    assert set(result["fast_tests"]) == set(SMOKE) | {
        changed,
        "backend/tests/services/test_widget.py",
        "backend/tests/services/test_widget_edge.py",
    }
    assert result["fast_estimated_seconds"] < 10_000
    assert result["candidate_tests"] != FAKE_INVENTORY


def test_conftest_selects_its_directory_on_a_pr_push() -> None:
    """A shared fixture change runs the tests under it, within the PR cap."""
    paths = ["backend/tests/conftest.py", WIDGET]
    result = select(
        paths,
        POLICY,
        FAKE_INVENTORY,
        durations={},
        read=fake_read,
        graph=FAKE_GRAPH,
    )
    assert result["backend_tier"] == "direct"
    assert result["shard_cap"] == 8
    assert result["candidate_tests"] == sorted(set(FAKE_INVENTORY))
    assert result["impact_reason"].startswith("direct impact:")
    assert "backend/tests/api/test_uses_widget.py" in result["fast_tests"]


def test_full_suite_fast_lane_fits_budget_on_real_inventory() -> None:
    """Sensitive CI paths still give a fast lane, not the whole inventory."""
    durations = json.loads((ROOT / ".github/pytest-split-durations.json").read_text())
    result = select(
        ["scripts/ci_select.py", "backend/preloop/services/flow_orchestrator.py"],
        POLICY,
        INVENTORY,
        durations=durations,
    )
    assert result["full"] and result["backend_tier"] == "direct"
    assert result["fast_estimated_seconds"] <= 240


def test_fast_caps_test_module_files_at_budget() -> None:
    """When even test_<module> files blow the budget, pack the closest ones."""
    from ci_select import FAST_BUDGET_SECONDS

    durations = {f"{path}::t": 1.0 for path in FAKE_INVENTORY}
    durations["backend/tests/services/test_widget.py::t"] = 10_000.0
    changed = "backend/tests/services/test_other.py"
    result = select(
        ["backend/tests/conftest.py", WIDGET, changed],
        POLICY,
        FAKE_INVENTORY,
        durations=durations,
        read=fake_read,
        graph=FAKE_GRAPH,
    )
    assert "capped at" in result["fast_reason"]
    assert result["fast_estimated_seconds"] <= FAST_BUDGET_SECONDS
    assert set(SMOKE) & set(FAKE_INVENTORY) <= set(result["fast_tests"])
    assert changed in result["fast_tests"]
    assert "backend/tests/services/test_widget_edge.py" in result["fast_tests"]
    assert "backend/tests/services/test_widget.py" not in result["fast_tests"]
    # Left-out files still run in the sharded job.
    assert "backend/tests/services/test_widget.py" in result["candidate_tests"]


def test_broad_main_push_fast_lane_fits_job_timeout_on_real_inventory() -> None:
    """A broad diff stays in budget when priced from either duration file."""
    import ci_select

    durations = json.loads((ROOT / ".github/pytest-split-durations.json").read_text())
    shard = json.loads((ROOT / ".github/backend-shard-durations.json").read_text())
    sources = sorted(
        str(p.relative_to(ROOT))
        for p in (ROOT / "backend/preloop").rglob("*.py")
        if "models" not in p.parts
    )
    for extra in ([], INVENTORY):
        result = select(
            [".github/pr-assets/example.png", *sources, *extra],
            POLICY,
            INVENTORY,
            event="push",
            ref="refs/heads/main",
            durations=durations,
            file_durations=shard,
        )
        fast = result["fast_tests"]
        assert result["candidate_tests"] == INVENTORY
        assert set(SMOKE) <= set(fast)
        assert result["fast_estimated_seconds"] <= ci_select.FAST_BUDGET_SECONDS
        # Re-price from the committed per-file shard timings alone; files
        # they do not measure cost the slowest known file.
        worst = max(shard.values())
        priced = sum(shard.get(test, worst) for test in fast)
        timeout = ci_select.FAST_TIMEOUT_MINUTES * 60
        assert (
            ci_select.FAST_SETUP_SECONDS + priced * ci_select.FAST_OVERRUN
            <= timeout / 2
        )


def test_fast_lane_prices_unmeasured_files_conservatively() -> None:
    """Unmeasured files cost a high percentile, and shard timings count."""
    from ci_select import fast_seconds

    durations = {f"backend/tests/t{i}.py::x": float(i) for i in range(1, 11)}
    cost = fast_seconds(durations, {"backend/tests/t1.py": 30.0, "new.py": 5.0})
    assert cost("backend/tests/t1.py") == 30.0
    assert cost("backend/tests/t9.py") == 9.0
    assert cost("new.py") == 5.0
    assert cost("backend/tests/unmeasured.py") >= 10.0


def test_fast_budget_stays_well_under_job_timeout() -> None:
    """The budget, with setup and estimate overrun, fits half the timeout."""
    import re

    import ci_select

    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    job = workflow.split("\n  backend-fast:\n", 1)[1].split("\n  cli-fast:\n", 1)[0]
    minutes = int(re.search(r"timeout-minutes: (\d+)", job).group(1))
    assert minutes == ci_select.FAST_TIMEOUT_MINUTES
    worst = (
        ci_select.FAST_SETUP_SECONDS
        + ci_select.FAST_BUDGET_SECONDS * ci_select.FAST_OVERRUN
    )
    assert worst <= ci_select.FAST_TIMEOUT_MINUTES * 60 / 2


def test_seed_hook_generator_runs_plugin_suite() -> None:
    """protects=seed coverage when only the managed hook generator changes;
    fails_when=the PR workflow or main selector skips the plugin suite;
    no_claim=path selection only, the image runs in the plugin workflow.
    """
    import yaml

    path = "backend/preloop/services/claude_org_hooks.py"
    workflow = ROOT / ".github/workflows/claude-org-plugin.yml"
    triggers = yaml.load(workflow.read_text(), Loader=yaml.BaseLoader)["on"]
    assert any(matches(path, pattern) for pattern in triggers["pull_request"]["paths"])
    result = select(
        [path], POLICY, INVENTORY, event="push", ref="refs/heads/main", graph={}
    )
    assert result["live"]["claude_org_plugin"]


def test_claude_org_plugin_main_paths_and_manual_events() -> None:
    """Debounce the existing plugin test paths without duplicating their PR runs."""
    path = "runtime-plugins/claude-org-governance/tests/test_hooks.py"
    args = {"graph": {}, "read": lambda _: ""}
    main = {"event": "push", "ref": "refs/heads/main", **args}
    assert select([path], POLICY, INVENTORY, **main)["live"]["claude_org_plugin"]
    assert not select(["docs/index.md"], POLICY, INVENTORY, **main)["live"][
        "claude_org_plugin"
    ]
    assert not select([path], POLICY, INVENTORY, **args)["live"]["claude_org_plugin"]


def test_selection_prefers_the_latest_main_durations(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Fast packing reads main's refreshed weights when the cache restored them.

    The committed snapshot has no weight for test files added after it, so
    each of them cost the fallback percentile and a selection estimated at
    the budget ran three times as long.
    """
    from ci_select import CACHED_DURATIONS, COMMITTED_DURATIONS, recorded_durations

    committed = tmp_path / COMMITTED_DURATIONS
    committed.parent.mkdir(parents=True)
    committed.write_text(json.dumps({"backend/tests/test_old.py::t": 1.0}))
    assert recorded_durations(tmp_path) == {"backend/tests/test_old.py::t": 1.0}
    assert "no cached main refresh" in capsys.readouterr().out

    cached = tmp_path / CACHED_DURATIONS
    cached.parent.mkdir(parents=True)
    cached.write_text("")
    assert recorded_durations(tmp_path) == {"backend/tests/test_old.py::t": 1.0}

    fresh = {"backend/tests/test_old.py::t": 1.0, "backend/tests/test_new.py::t": 90.0}
    cached.write_text(json.dumps(fresh))
    assert recorded_durations(tmp_path) == fresh
    assert "latest main refresh" in capsys.readouterr().out


def test_fresh_weights_keep_a_heavy_new_file_out_of_the_fast_lane() -> None:
    """A heavy file missing from old weights fits; its real weight does not."""
    from ci_select import FAST_BUDGET_SECONDS

    heavy = "backend/tests/services/test_widget.py"
    old = {f"{path}::t": 1.0 for path in FAKE_INVENTORY if path != heavy}
    old["backend/tests/services/test_rare.py::t"] = 50.0
    args = (["backend/tests/conftest.py", WIDGET], POLICY, FAKE_INVENTORY)
    before = select(*args, durations=old, read=fake_read, graph=FAKE_GRAPH)
    after = select(
        *args,
        durations={**old, f"{heavy}::t": 2 * FAST_BUDGET_SECONDS},
        read=fake_read,
        graph=FAKE_GRAPH,
    )
    assert heavy in before["fast_tests"]
    assert heavy not in after["fast_tests"]
    assert heavy in after["candidate_tests"]


def test_changes_job_restores_main_durations_before_selecting() -> None:
    """The selector sees the same weights as the shard planner."""
    import yaml

    from ci_select import CACHED_DURATIONS

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    for job, select_step in (
        ("changes", "Select jobs and affected backend tests"),
        ("backend-plan", "Plan shards within the wall-time budget"),
    ):
        steps = jobs[job]["steps"]
        names = [step.get("name") for step in steps]
        restore = steps[names.index("Restore latest main test durations")]
        assert names.index("Restore latest main test durations") < names.index(
            select_step
        )
        assert str(restore["uses"]).startswith("actions/cache/restore@")
        assert restore["with"]["path"] == CACHED_DURATIONS
        assert restore["with"]["restore-keys"] == "pytest-durations-"
