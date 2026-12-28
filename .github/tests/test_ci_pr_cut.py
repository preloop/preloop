"""Per-PR CI cut: direct impact, tests-only approval, main reuse, nightly dispatch."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import sys
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_control  # noqa: E402
import ci_import_graph  # noqa: E402
import ci_postgres  # noqa: E402
from ci_receipt import ALWAYS, JOB_PATHS, SCANNERS, validate  # noqa: E402
from ci_select import SMOKE, direct_tests, rerun_full, select  # noqa: E402
import run_backend_shard as sharding  # noqa: E402

POLICY = json.loads((ROOT / ".github/ci-policy.json").read_text())
INVENTORY = sharding.discover_files(ROOT)
WORKFLOWS = ROOT / ".github/workflows"
_SPEC = importlib.util.spec_from_file_location(
    "ci_reuse_cut", ROOT / "scripts/ci/reuse_tests.py"
)
assert _SPEC and _SPEC.loader
reuse = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(reuse)


def workflow(name: str) -> dict[str, Any]:
    """Load a workflow; PyYAML reads the ``on`` key as ``True``."""
    return yaml.safe_load((WORKFLOWS / name).read_text())


# --- direct impact -------------------------------------------------------

CHAIN_SOURCES = {
    "backend/preloop/c.py": "",
    "backend/preloop/b.py": "from preloop import c\n",
    "backend/preloop/a.py": "from preloop import b\n",
    "backend/tests/test_uses_c.py": "from preloop import c\n",
    "backend/tests/test_uses_b.py": "from preloop import b\n",
    "backend/tests/test_uses_a.py": "from preloop import a\n",
    "backend/tests/test_c.py": "",
}
CHAIN_TESTS = sorted(p for p in CHAIN_SOURCES if p.startswith("backend/tests/"))


def chain_graph() -> ci_import_graph.Graph:
    return {
        path: ci_import_graph.direct_references(
            source,
            ci_import_graph.module_name(path),
            False,
            is_test=path.startswith("backend/tests/"),
        )
        for path, source in CHAIN_SOURCES.items()
    }


def test_direct_impact_stops_at_two_import_hops() -> None:
    """A test three hops from the change waits for the full run."""
    tiers, reason = direct_tests(
        ["backend/preloop/c.py"],
        CHAIN_TESTS,
        lambda p: CHAIN_SOURCES.get(p, ""),
        chain_graph(),
    )
    changed, named, hop1, hop2, extra = tiers
    assert changed == []
    assert named == ["backend/tests/test_c.py"]
    assert hop1 == ["backend/tests/test_uses_c.py"]
    assert hop2 == ["backend/tests/test_uses_b.py"]
    assert extra == []
    assert "backend/tests/test_uses_a.py" not in sum(tiers, [])
    assert reason.startswith("direct impact:")


def test_pr_push_is_direct_and_capped_and_main_push_is_transitive() -> None:
    graph = chain_graph()
    inventory = sorted([*CHAIN_TESTS, *SMOKE])

    def read(path: str) -> str:
        return CHAIN_SOURCES.get(path, "")

    pr = select(["backend/preloop/c.py"], POLICY, inventory, read=read, graph=graph)
    assert pr["backend_tier"] == "direct" and pr["shard_cap"] == 8
    assert "backend/tests/test_uses_a.py" not in pr["candidate_tests"]
    # Smoke leads the planner's priority order.
    assert pr["shard_order"][: len(SMOKE)] == [
        t for t in SMOKE if t in pr["shard_tests"]
    ]
    main = select(
        ["backend/preloop/c.py"],
        POLICY,
        inventory,
        event="push",
        ref="refs/heads/main",
        read=read,
        graph=graph,
    )
    assert main["backend_tier"] == "main" and main["shard_cap"] == 0
    assert "backend/tests/test_uses_a.py" in main["candidate_tests"]


def test_fast_files_never_run_twice() -> None:
    result = select(["backend/tests/endpoints/test_health.py"], POLICY, INVENTORY)
    assert not set(result["fast_tests"]) & set(result["shard_tests"]) or (
        result["shard_tests"] == result["candidate_tests"]
    )
    full = select([], POLICY, INVENTORY, event="workflow_dispatch", tier="nightly")
    assert full["fast_deduped"]
    assert set(full["shard_tests"]) | set(full["fast_tests"]) == set(INVENTORY)
    assert not set(full["shard_tests"]) & set(full["fast_tests"])


def test_rerun_full_restores_the_whole_inventory_to_the_shards() -> None:
    first = select(["backend/tests/endpoints/test_health.py"], POLICY, INVENTORY)
    second = rerun_full(first, INVENTORY)
    assert second["backend_full"] and second["backend_tier"] == "full"
    assert second["shard_tests"] == INVENTORY and not second["fast_deduped"]
    assert second["shard_cap"] == 0
    assert second["paths"] == first["paths"]


# --- leaf gating ---------------------------------------------------------


def test_parity_is_path_gated_including_backend_discovery_schemas() -> None:
    backend_only = select(["backend/preloop/services/x.py"], POLICY, INVENTORY)
    assert not backend_only["live"]["parity"]
    schema = select(["backend/preloop/schemas/agent_discovery.py"], POLICY, INVENTORY)
    assert schema["live"]["parity"]
    assert select(["cli/cmd/preloop/main.go"], POLICY, INVENTORY)["live"]["parity"]


def test_fuzz_is_nightly_only_and_vuln_follows_go_modules() -> None:
    cli = select(["cli/internal/x/y.go"], POLICY, INVENTORY)
    assert not cli["live"]["fuzz"] and not cli["live"]["vuln"]
    mod = select(["cli/go.mod"], POLICY, INVENTORY)
    assert mod["live"]["vuln"] and not mod["live"]["fuzz"]
    main = select(["docs/x.md"], POLICY, INVENTORY, event="push", ref="refs/heads/main")
    assert not main["live"]["fuzz"] and not main["live"]["vuln"]
    nightly = select([], POLICY, INVENTORY, event="workflow_dispatch", tier="nightly")
    assert nightly["tier"] == "nightly" and nightly["reason"] == "nightly"
    assert all(
        selected
        for name, selected in nightly["live"].items()
        if name != "claude_org_plugin"
    )
    assert nightly["backend_full"]


# --- planner -------------------------------------------------------------


def _files(root: Path, count: int) -> list[str]:
    (root / "tests").mkdir(exist_ok=True)
    names = []
    for index in range(count):
        name = f"tests/test_{index:02d}.py"
        (root / name).write_text("def test_x():\n    pass\n")
        names.append(name)
    return names


def test_planner_caps_a_direct_selection_in_priority_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _files(tmp_path, 40)
    monkeypatch.setattr(sharding, "discover_files", lambda root: files)
    durations = tmp_path / "durations.json"
    durations.write_text(json.dumps({f: 500.0 for f in files}))
    selection = tmp_path / "sel.json"
    order = list(reversed(files))
    selection.write_text(
        json.dumps(
            {
                "candidate_tests": files,
                "shard_tests": files,
                "shard_order": order,
                "shard_cap": 2,
            }
        )
    )
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    out = tmp_path / "plan.json"
    args = argparse.Namespace(
        budget=True, durations=durations, out=out, selection=selection
    )
    assert sharding.command_plan(args, tmp_path) == 0
    plan = json.loads(out.read_text())
    assert len(plan["shards"]) <= 2
    planned = {f for shard in plan["shards"] for f in shard["files"]}
    assert planned and planned | set(plan["deferred"]) == set(files)
    # The highest-priority files are the ones kept.
    assert planned == set(order[: len(planned)])


def test_only_cli_fixture_tests_need_go(tmp_path: Path) -> None:
    for known in (
        "backend/tests/endpoints/test_cli_policy_export.py",
        "backend/tests/services/test_flow_environment.py",
        "backend/tests/test_flow_orchestrator.py",
    ):
        assert sharding.needs_go(ROOT / known), known
    assert not sharding.needs_go(ROOT / "backend/tests/endpoints/test_health.py")
    users = {p for p in INVENTORY if sharding.needs_go(ROOT / p)}
    assert 3 <= len(users) <= 15


def test_shard_needs_reports_toolchains_per_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps(
            {
                "shards": [
                    {
                        "go": False,
                        "files": ["backend/tests/sync/test_jetstream_rollout.py"],
                    },
                    {
                        "go": True,
                        "files": [
                            "backend/tests/services/test_subscription_handback.py"
                        ],
                    },
                    {},
                ]
            }
        )
    )
    output = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    for group in (1, 2, 3):
        args = argparse.Namespace(plan=plan, group=group)
        assert sharding.command_shard_needs(args) == 0
    assert output.read_text().splitlines() == [
        "go=false",
        "nats=true",
        "subscription_cli=false",
        "go=true",
        "nats=false",
        "subscription_cli=true",
        "go=true",
        "nats=false",
        "subscription_cli=false",
    ]


# --- schema template -----------------------------------------------------


class _Cursor:
    def __init__(self, server: "_Server") -> None:
        self.server = server
        self.row: tuple[int, ...] | None = None

    def __enter__(self) -> "_Cursor":
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False

    def execute(self, sql: str, params: tuple[Any, ...] | None = None) -> None:
        self.server.log.append(sql)
        if "datistemplate" in sql:
            assert params is not None
            self.row = (1,) if params[0] in self.server.templates else None
        elif sql.startswith("CREATE DATABASE") and "TEMPLATE" in sql:
            if self.server.fail_copy:
                raise RuntimeError("source database is being accessed")
            name = sql.split()[2]
            self.server.databases.add(name)
        elif sql.startswith("ALTER DATABASE") and "IS_TEMPLATE true" in sql:
            self.server.templates.add(sql.split()[2])
        elif sql.startswith("CREATE DATABASE"):
            self.server.databases.add(sql.split()[2])
        elif sql.startswith("DROP DATABASE"):
            self.server.databases.discard(sql.split()[-1])

    def fetchone(self) -> tuple[int, ...] | None:
        return self.row

    def fetchall(self) -> list[tuple[Any, ...]]:
        return []


class _Server:
    def __init__(self) -> None:
        self.databases: set[str] = set()
        self.templates: set[str] = set()
        self.log: list[str] = []
        self.fail_copy = False

    def cursor(self) -> _Cursor:
        return _Cursor(self)

    def close(self) -> None:
        pass


def test_schema_template_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    server = _Server()
    marker = {
        "database": "preloop_ci_1_1_1",
        "host": "127.0.0.1",
        "port": 5432,
        "user": "u",
        "maintenance_db": "postgres",
        "container": None,
    }
    monkeypatch.setattr(ci_postgres, "_read_marker", lambda: dict(marker))
    name = "preloop_tpl_0123456789abcdef"

    def opener(*_args: object) -> _Server:
        return server

    assert not ci_postgres.restore_template(opener=opener, name=name)
    assert ci_postgres.save_template(opener=opener, name=name)
    assert name in server.templates
    assert ci_postgres.restore_template(opener=opener, name=name)
    assert f"CREATE DATABASE preloop_ci_1_1_1 TEMPLATE {name}" in server.log
    # A failed copy falls back to migrating into a recreated empty database.
    server.fail_copy = True
    assert not ci_postgres.restore_template(opener=opener, name=name)
    assert "preloop_ci_1_1_1" in server.databases


def test_schema_template_skips_a_server_this_job_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        ci_postgres, "_read_marker", lambda: {"database": "x", "container": "c"}
    )

    def opener(*_args: object) -> None:
        raise AssertionError("an ephemeral server is never reused")

    assert not ci_postgres.restore_template(opener=opener)
    assert not ci_postgres.save_template(opener=opener)


def test_template_name_tracks_schema_inputs() -> None:
    first = ci_postgres.template_name(ROOT, {"OPENAI_API_KEY": "mock_key"})
    assert ci_postgres._TEMPLATE_NAME.fullmatch(first)
    assert first == ci_postgres.template_name(ROOT, {"OPENAI_API_KEY": "mock_key"})
    assert first != ci_postgres.template_name(ROOT, {})


# --- aggregate -----------------------------------------------------------


def needs() -> dict[str, Any]:
    result = {job: {"result": "success"} for job in ALWAYS | SCANNERS | set(JOB_PATHS)}
    result["changes"]["outputs"] = {output: "true" for output in JOB_PATHS.values()}
    result["changes"]["outputs"]["full"] = "false"
    for scanner in SCANNERS:
        result[scanner]["result"] = "skipped"
    return result


def test_aggregate_accepts_a_tests_only_rerun_and_path_gated_vuln_scan() -> None:
    result = needs()
    result["backend-plan"]["outputs"] = {"tests_only": "true"}
    result["test-frontend"]["result"] = "skipped"
    validate(result, "pull_request")
    # Outside a tests-only rerun a skipped frontend is still a failure.
    result["backend-plan"]["outputs"] = {"tests_only": "false"}
    with pytest.raises(ValueError, match="test-frontend"):
        validate(result, "pull_request")
    result = needs()
    result["changes"]["outputs"]["vuln"] = "false"
    result["cli-vuln-scan"]["result"] = "skipped"
    validate(result, "pull_request")
    result["cli-vuln-scan"]["result"] = "failure"
    with pytest.raises(ValueError, match="cli-vuln-scan"):
        validate(result, "pull_request")


def test_aggregate_accepts_main_push_reuse_only_on_main() -> None:
    result = needs()
    result["changes"]["outputs"].update(
        full="true",
        evidence_backend="https://github.com/o/r/actions/runs/10/attempts/2",
    )
    result["test-backend"]["result"] = "skipped"
    result["test-backend-coverage"]["result"] = "skipped"
    for scan in ("full-codeql", "full-zizmor"):
        result[scan]["result"] = "success"
    validate(result, "push", main_push=True)
    with pytest.raises(ValueError, match="fresh validation"):
        validate(result, "push", main_push=False)


# --- main-push reuse -----------------------------------------------------

TREE, PARENT, MERGE = "1" * 40, "2" * 40, "3" * 40
NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)


def _job(name: str, *steps: str) -> dict[str, Any]:
    return {
        "name": name,
        "run_id": 5,
        "status": "completed",
        "conclusion": "success",
        "steps": [
            {"name": s, "status": "completed", "conclusion": "success"} for s in steps
        ],
    }


class MainAPI:
    repo = "o/r"

    def __init__(self, full: bool, same: bool = True) -> None:
        scope = "full" if full else "selective"
        # Attempt 2 is the tests-only rerun: no Detect changed paths job.
        self.attempts = {
            2: [
                _job(
                    "CI",
                    f"Verify checkout {MERGE}",
                    "Combine coverage and enforce floor",
                ),
                _job("Plan backend shards", f"Record backend scope {scope}"),
                _job("Backend Tests (1/1)", "Run tests"),
            ],
            1: [
                _job("Detect changed paths", f"Verify checkout {MERGE}"),
                _job(
                    "CI",
                    f"Verify checkout {MERGE}",
                    "Combine coverage and enforce floor",
                ),
                _job("Plan backend shards", "Record backend scope selective"),
                _job("Backend Tests (1/1)", "Run tests"),
                *(
                    _job(name, *steps)
                    for name, steps in reuse.SUITES["frontend"].items()
                ),
                _job("Frontend Tests (Browser 1/1)", "Run browser tests"),
            ],
        }
        self.same = same

    def get(self, path: str) -> dict[str, Any]:
        if "workflows/" in path:
            self.query = path
            return {
                "workflow_runs": [
                    {
                        "id": 5,
                        "node_id": "N",
                        "run_attempt": 2,
                        "event": "pull_request",
                        "path": reuse.WORKFLOW,
                        "status": "completed",
                        "conclusion": "success",
                        "repository": {"full_name": "o/r"},
                        "head_repository": {"full_name": "o/r"},
                        "head_sha": "1" * 40,
                        "updated_at": "2026-12-07T11:00:00Z",
                    }
                ]
            }
        attempt = int(path.split("/attempts/")[1].split("/")[0])
        jobs = self.attempts[attempt]
        return {"jobs": jobs, "total_count": len(jobs)}

    def same_inputs(self, run: dict, commit: str, tree: str) -> bool:
        assert (commit, tree) == (MERGE, TREE)
        return self.same


def test_main_push_reuses_the_approved_full_backend_run() -> None:
    found = reuse.find_main_reuse(MainAPI(full=True), 9, TREE, NOW)
    assert found["backend"].endswith("/runs/5/attempts/2")
    assert found["frontend"].endswith("/runs/5/attempts/1")


def test_main_looks_up_the_merged_pr_head_beyond_the_recent_run_window() -> None:
    """Recent unrelated runs and the age of an exact passing run do not hide it."""
    api = MainAPI(full=True)
    found = reuse.find_main_reuse(
        api, 9, TREE, NOW + timedelta(days=4), source_head="1" * 40
    )
    assert f"head_sha={'1' * 40}" in api.query
    assert found["backend"].endswith("/runs/5/attempts/2")
    assert reuse.find_main_reuse(api, 9, TREE, NOW, source_head="2" * 40) == {}


def test_full_main_rerun_does_not_replace_failed_tests_with_pr_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An explicit full rerun must reach the suite that failed on main."""

    def unexpected_git(*args: str) -> bytes:
        pytest.fail("A full main rerun must skip the reuse lookup")

    monkeypatch.setattr(reuse, "git", unexpected_git)
    assert (
        reuse.plan(
            {},
            {
                "GITHUB_REPOSITORY": "o/r",
                "GITHUB_EVENT_NAME": "push",
                "GITHUB_REF": "refs/heads/main",
                "GITHUB_RUN_ATTEMPT": "2",
            },
            TREE,
        )
        == {}
    )


def test_main_reuse_reads_past_the_first_job_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A complete large rerun is evidence even when its gate is on page two."""
    api = MainAPI(full=True)
    first_page = [_job(f"Other check {i}") for i in range(100)]
    real_get = api.get

    def get(path: str) -> dict[str, Any]:
        if "/attempts/2/" in path:
            return {
                "total_count": 103,
                "jobs": api.attempts[2] if "page=2" in path else first_page,
            }
        return real_get(path)

    monkeypatch.setattr(api, "get", get)
    found = reuse.find_main_reuse(api, 9, TREE, NOW)
    assert found["backend"].endswith("/runs/5/attempts/2")


def test_main_keeps_a_proven_suite_if_older_attempts_are_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = MainAPI(full=True)
    real_get = api.get

    def get(path: str) -> dict[str, Any]:
        if "/attempts/1/" in path:
            raise TimeoutError
        return real_get(path)

    monkeypatch.setattr(api, "get", get)
    found = reuse.find_main_reuse(api, 9, TREE, NOW)
    assert found["backend"].endswith("/runs/5/attempts/2")
    assert "frontend" not in found


def test_main_push_never_reuses_a_selective_backend_or_other_tree() -> None:
    found = reuse.find_main_reuse(MainAPI(full=False), 9, TREE, NOW)
    assert "backend" not in found and "frontend" in found
    assert reuse.find_main_reuse(MainAPI(True, same=False), 9, TREE, NOW) == {}


# --- nightly -------------------------------------------------------------


def test_nightly_has_one_dispatch_entry() -> None:
    """The external scheduler is the only automatic nightly caller."""
    ci = workflow("ci.yml")
    assert "schedule" not in ci[True]
    assert ci[True]["workflow_dispatch"]["inputs"]["tier"]["options"] == [
        "full",
        "nightly",
    ]
    assert not (ROOT / ".github/workflows/nightly-idle.yml").exists()
    for name in ("fuzz.yml", "claude-code-e2e.yml"):
        assert "schedule" not in workflow(name)[True], name


def test_nightly_follow_up_accepts_only_nightly_dispatches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Api:
        repository = "o/r"

        def request(self, path: str) -> dict[str, Any]:
            return {
                "path": ".github/workflows/ci.yml",
                "event": "workflow_dispatch",
                "head_branch": "main",
                "status": "completed",
                "head_repository": {"full_name": "o/r"},
            }

        def pages(self, path: str, key: str = "") -> list[dict]:
            return []

    monkeypatch.setattr(ci_control, "read_selection", lambda api, run: {"tier": "full"})
    assert ci_control.follow_up_nightly(Api(), 1) == "not a completed trusted nightly"
    monkeypatch.setattr(
        ci_control, "read_selection", lambda api, run: {"tier": "nightly"}
    )
    assert ci_control.follow_up_nightly(Api(), 1) == "nightly has no failing jobs"


def test_ci_workflow_wires_the_cut() -> None:
    jobs = workflow("ci.yml")["jobs"]
    assert (
        "needs.pick-runner.outputs.tests_only != 'true'" in jobs["test-frontend"]["if"]
    )
    assert "needs.changes.outputs.vuln == 'true'" in jobs["cli-vuln-scan"]["if"]
    plan = jobs["backend-plan"]
    assert plan["permissions"] == {"contents": "read", "actions": "read"}
    assert any("--rerun-full" in s.get("run", "") for s in plan["steps"])
    rerun = next(s for s in plan["steps"] if s.get("id") == "rerun")
    # Scorecard treats `curl | python` as an unpinned download-then-run.
    assert "| python" not in rerun["run"]
    assert " -o " in rerun["run"]
    for name in ("test-backend", "backend-fast"):
        steps = jobs[name]["steps"]
        go = next(
            s
            for s in steps
            if s.get("name") == "Set up Go for CLI integration fixtures"
        )
        assert "if" in go, name
        init = next(s for s in steps if s.get("name") == "Initialize database")
        assert init["if"] == "steps.schema.outputs.hit != 'true'", name


def test_direct_selection_never_claims_the_full_suite() -> None:
    """Review: a capped direct selection must not skip the approval run."""
    every = select(["backend/tests/conftest.py"], POLICY, INVENTORY)
    assert every["backend_tier"] == "direct" and not every["backend_full"]


def test_tests_only_rerun_runs_backend_despite_reuse_evidence() -> None:
    result = needs()
    result["changes"]["outputs"]["evidence_backend"] = (
        "https://github.com/o/r/actions/runs/10/attempts/1"
    )
    result["backend-plan"]["outputs"] = {"tests_only": "true"}
    result["test-frontend"]["result"] = "skipped"
    validate(result, "pull_request")
    result["test-backend"]["result"] = "skipped"
    with pytest.raises(ValueError, match="test-backend"):
        validate(result, "pull_request")
    jobs = workflow("ci.yml")["jobs"]
    assert (
        "needs.backend-plan.outputs.tests_only == 'true'" in jobs["test-backend"]["if"]
    )


def test_template_name_tracks_ai_model_seed() -> None:
    base = {"OPENAI_API_KEY": "k"}
    assert ci_postgres.template_name(ROOT, base) != ci_postgres.template_name(
        ROOT, {**base, "AI_MODEL_NAME": "other"}
    )


def test_same_inputs_accepts_the_pr_head_workflow_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = reuse.GitHub("o/r", "t")
    head = "4" * 40
    monkeypatch.setattr(
        api,
        "get",
        lambda path: {
            "tree": {"sha": TREE},
            "parents": [{"sha": PARENT}, {"sha": head}],
        },
    )
    run = {"id": 5, "node_id": "N", "head_sha": head}
    for executed, ok in ((head, True), (MERGE, True), ("5" * 40, False)):
        monkeypatch.setattr(api, "executed_commit", lambda r, e=executed: e)
        assert api.same_inputs(run, MERGE, TREE) is ok


def test_rollover_broker_in_fast_and_sharded_jobs() -> None:
    jobs = workflow("ci.yml")["jobs"]
    for job, invocation in (
        ("backend-fast", "ci_select.py --run-fast"),
        ("test-backend", "run_backend_shard.py run"),
    ):
        steps = jobs[job]["steps"]
        setup = next(
            i
            for i, step in enumerate(steps)
            if "install-ci-nats.sh" in step.get("run", "")
        )
        assert any(invocation in step.get("run", "") for step in steps[setup + 1 :])
        if job == "backend-fast":
            assert "fast_tests" in steps[setup]["run"]
            assert "test_jetstream_rollout.py" in steps[setup]["run"]
        else:
            assert steps[setup]["if"] == "steps.needs.outputs.nats == 'true'"
