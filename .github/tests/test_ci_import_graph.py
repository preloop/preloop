"""Import-graph backend test selection, shard sizing and main-push diffs."""

import ast
import functools
import json
from pathlib import Path
import subprocess
import sys
from weakref import WeakSet

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_import_graph as graph_mod  # noqa: E402
import ci_select  # noqa: E402
from ci_select import SMOKE, impacted_tests, select  # noqa: E402

POLICY = json.loads((ROOT / ".github/ci-policy.json").read_text())


def refs(source: str, module: str = "preloop.pkg.mod", **kwargs: bool) -> dict:
    """Parse one synthetic module."""
    return graph_mod.direct_references(source, module, False, **kwargs)


def test_module_level_imports_are_top_and_function_imports_lazy() -> None:
    """Deferred imports are recorded apart from import-time ones."""
    result = refs(
        "import preloop.a\n"
        "from preloop.b import c\n"
        "try:\n    import preloop.d\nexcept ImportError:\n    pass\n"
        "class K:\n    from preloop import e\n"
        "def f():\n    import preloop.lazy\n"
        "async def g():\n    from preloop.other import thing\n"
        "import os\n"
    )
    assert result["top"] == [
        "preloop",
        "preloop.a",
        "preloop.b",
        "preloop.b.c",
        "preloop.d",
        "preloop.e",
    ]
    assert result["lazy"] == ["preloop.lazy", "preloop.other", "preloop.other.thing"]


def test_type_checking_imports_and_dotted_strings_are_lazy_in_source() -> None:
    """Annotation-only imports and import_module strings do not run at import."""
    result = refs(
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n    from preloop.typed import T\n"
        "else:\n    import preloop.runtime\n"
        "NAME = 'preloop.plugins.loader'\n"
    )
    assert result["top"] == ["preloop.runtime"]
    assert result["lazy"] == [
        "preloop.plugins.loader",
        "preloop.typed",
        "preloop.typed.T",
    ]


def test_test_files_count_every_reference_as_top() -> None:
    """A test runs the code that holds its imports and its patch targets."""
    result = refs(
        "def test_x():\n"
        "    from preloop.services import widget\n"
        "    with patch('preloop.services.gadget.build'):\n"
        "        pass\n",
        "tests.services.test_x",
        is_test=True,
    )
    assert result["lazy"] == []
    assert "preloop.services.widget" in result["top"]
    assert "preloop.services.gadget.build" in result["top"]


def test_relative_imports_resolve_against_the_package() -> None:
    """``from . import x`` and ``from ..y import z`` name absolute modules."""
    module = graph_mod.direct_references(
        "from . import sibling\nfrom ..up import thing\n", "preloop.pkg.mod", False
    )
    package = graph_mod.direct_references("from .child import x\n", "preloop.pkg", True)
    assert "preloop.pkg.sibling" in module["top"]
    assert "preloop.up.thing" in module["top"]
    assert "preloop.pkg.child" in package["top"]


def test_unparseable_source_has_no_references() -> None:
    """Pytest reports the syntax error; the graph must not crash on it."""
    assert refs("def broken(:\n") == {"top": [], "lazy": []}


GRAPH = {
    "backend/preloop/__init__.py": {"top": [], "lazy": []},
    "backend/preloop/core.py": {"top": [], "lazy": []},
    "backend/preloop/service.py": {"top": ["preloop.core"], "lazy": []},
    "backend/preloop/api.py": {"top": ["preloop.service"], "lazy": ["preloop.late"]},
    "backend/preloop/late.py": {"top": ["preloop.core"], "lazy": ["preloop.later"]},
    "backend/preloop/later.py": {"top": [], "lazy": []},
    "backend/tests/test_api.py": {"top": ["preloop.api"], "lazy": []},
    "backend/tests/test_core.py": {"top": ["preloop.core.helper"], "lazy": []},
    "backend/tests/test_gone.py": {"top": ["preloop.removed"], "lazy": []},
}


def test_top_imports_are_transitive_and_include_packages() -> None:
    """A test reaches modules through any chain and every parent package."""
    found = graph_mod.importers(GRAPH, ["preloop.core"], lazy_hops=0)
    assert found == {
        "backend/preloop/core.py",
        "backend/preloop/service.py",
        "backend/preloop/api.py",
        "backend/preloop/late.py",
        "backend/tests/test_api.py",
        "backend/tests/test_core.py",
    }
    package = graph_mod.importers(GRAPH, ["preloop"], lazy_hops=0)
    assert "backend/tests/test_gone.py" in package


def test_lazy_imports_are_crossed_a_bounded_number_of_times() -> None:
    """One hop reaches ``late`` from ``api``; ``later`` needs a second hop."""
    one = graph_mod.importers(GRAPH, ["preloop.late"], lazy_hops=1)
    assert "backend/tests/test_api.py" in one
    assert "backend/tests/test_api.py" not in graph_mod.importers(
        GRAPH, ["preloop.late"], lazy_hops=0
    )
    assert "backend/tests/test_api.py" not in graph_mod.importers(
        GRAPH, ["preloop.later"], lazy_hops=1
    )
    assert "backend/tests/test_api.py" in graph_mod.importers(
        GRAPH, ["preloop.later"], lazy_hops=2
    )


def test_deleted_module_still_selects_its_old_importers() -> None:
    """A test that imports a removed module must run to show the break."""
    found = graph_mod.importers(GRAPH, ["preloop.removed"])
    assert found == {"backend/tests/test_gone.py"}


def test_build_reuses_cached_parses_by_blob(tmp_path: Path) -> None:
    """Only files whose blob changed are reparsed; the cache is rewritten."""

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    src = tmp_path / "backend/preloop"
    src.mkdir(parents=True)
    (src / "a.py").write_text("import preloop.b\n")
    (src / "b.py").write_text("")
    git("add", ".")
    cache = tmp_path / "cache.json"
    first = graph_mod.build(tmp_path, cache)
    assert first["backend/preloop/a.py"]["top"] == ["preloop.b"]
    data = json.loads(cache.read_text())
    data["files"]["backend/preloop/b.py"]["refs"] = {
        "top": ["preloop.cached"],
        "lazy": [],
    }
    cache.write_text(json.dumps(data))
    (src / "a.py").write_text("import preloop.c\n")
    second = graph_mod.build(tmp_path, cache)
    # b.py is unchanged, so its (doctored) cached parse is reused; the
    # modified a.py is reparsed from the working tree.
    assert second["backend/preloop/b.py"]["top"] == ["preloop.cached"]
    assert second["backend/preloop/a.py"]["top"] == ["preloop.c"]


INVENTORY = ["backend/tests/test_api.py", "backend/tests/test_core.py", *SMOKE]
DURATIONS = {f"{test}::t": 1.0 for test in SMOKE} | {
    "backend/tests/test_api.py::t": 600.0,
    "backend/tests/test_core.py::t": 600.0,
}
SOURCES = {
    "backend/preloop/late.py": "TEMPLATE = 'templates/review_note.md.j2'\n",
}


def read(path: str) -> str:
    """Synthetic sources keyed by path."""
    return SOURCES.get(path, "")


def test_data_file_selects_tests_of_the_module_that_names_it() -> None:
    """A template reaches tests through the module that loads it by name."""
    tests, reason = impacted_tests(
        ["backend/preloop/templates/review_note.md.j2"], INVENTORY, read, GRAPH
    )
    assert tests == ["backend/tests/test_api.py"]
    assert reason.startswith("import graph: 1 ")


def test_generic_file_name_alone_selects_nothing() -> None:
    """``Dockerfile`` is too common a name to tie a file to one module."""
    sources = {"backend/preloop/core.py": "build('Dockerfile')\n"}
    tests, _ = impacted_tests(
        ["environments/scanner/Dockerfile"],
        INVENTORY,
        lambda path: sources.get(path, ""),
        GRAPH,
    )
    assert tests == []


def test_changed_test_file_selects_itself() -> None:
    """Changed test files always run, even with no importers."""
    tests, _ = impacted_tests(["backend/tests/test_core.py"], INVENTORY, read, GRAPH)
    assert tests == ["backend/tests/test_core.py"]


def test_main_push_selects_by_diff_and_keeps_regular_jobs() -> None:
    """A main push narrows backend tests and keeps the regular suites."""
    result = select(
        ["backend/preloop/core.py"],
        POLICY,
        INVENTORY,
        event="push",
        ref="refs/heads/main",
        read=read,
        graph=GRAPH,
    )
    assert result["full"]
    # The CLI vulnerability scan follows go.mod/go.sum on main pushes.
    assert all(
        v == (k not in {"fuzz", "vuln", "windows", "claude_org_plugin"})
        for k, v in result["live"].items()
    )
    assert not result["backend_full"]
    assert result["candidate_tests"] == sorted(INVENTORY)
    assert result["backend_count"] == len(INVENTORY)
    assert result["impact_reason"].startswith("import graph:")


def test_main_push_outside_backend_runs_only_smoke() -> None:
    """A docs-only merge to main no longer pays for the whole suite."""
    result = select(
        ["docs/index.md"],
        POLICY,
        INVENTORY,
        event="push",
        ref="refs/heads/main",
        durations=DURATIONS,
        read=read,
        graph=GRAPH,
    )
    assert result["candidate_tests"] == sorted(SMOKE)


def test_heavy_file_follows_impact_selection() -> None:
    """A serial file is selected under the same impact rules as other files."""
    heavy = "backend/tests/api/test_gateway_import_footprint.py"
    inventory = sorted([*INVENTORY, heavy])
    for path, serial in [(heavy, True), ("backend/tests/test_core.py", False)]:
        result = select([path], POLICY, inventory, read=read, graph=GRAPH)
        assert (heavy in result["candidate_tests"]) == serial


def test_main_without_a_verified_diff_runs_everything() -> None:
    """A missing green baseline cannot drop commits of unknown impact."""
    result = select(
        [],
        POLICY,
        INVENTORY,
        event="push",
        ref="refs/heads/main",
        read=read,
        graph=GRAPH,
    )
    assert result["backend_full"]
    assert result["impact_reason"] == "empty or unavailable main diff"


def test_security_path_runs_every_job_but_selects_tests_by_graph() -> None:
    """Sensitive paths widen jobs; their tests come from the import graph."""
    path = "backend/preloop/services/rate_limit.py"
    result = select([path], POLICY, INVENTORY, read=read, graph=GRAPH)
    assert result["full"]
    assert all(
        v == (k not in {"fuzz", "windows", "claude_org_plugin"})
        for k, v in result["live"].items()
    )
    assert not result["backend_full"]
    assert result["candidate_tests"] == sorted(SMOKE)


def test_ci_full_label_selects_every_test() -> None:
    """``ci:full`` keeps meaning the whole suite."""
    result = select(
        ["backend/preloop/core.py"],
        POLICY,
        INVENTORY,
        labels=("ci:full",),
        read=read,
        graph=GRAPH,
    )
    assert result["backend_full"] and result["impact_reason"] == "ci:full"


def test_last_green_main_without_token_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without API credentials the caller cannot establish a green base."""
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert ci_select.last_green_main("HEAD") == ""


def test_last_green_main_skips_non_ancestors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A green run from a rewritten or unrelated history is never a base."""

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Jane Doe")
    git("config", "user.email", "jane@example.com")
    git("commit", "-q", "--allow-empty", "-m", "base")
    parent = git("rev-parse", "HEAD")
    git("commit", "-q", "--allow-empty", "-m", "head")
    head = git("rev-parse", "HEAD")
    runs = {
        "workflow_runs": [
            {"head_sha": head},
            {"head_sha": "f" * 40},
            {"head_sha": parent},
        ]
    }

    class Response:
        def __enter__(self) -> "Response":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(runs).encode()

    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/repo")
    monkeypatch.setattr(ci_select.urllib.request, "urlopen", lambda *a, **k: Response())
    monkeypatch.chdir(tmp_path)
    assert ci_select.last_green_main(head) == parent


def test_real_repository_graph_selects_a_bounded_subset() -> None:
    """On this checkout a leaf service change selects well under the suite."""
    inventory = ci_select.discover_files(ROOT)
    tests, reason = impacted_tests(
        ["backend/preloop/services/db_pool_monitor.py"], inventory
    )
    assert reason.startswith("import graph:")
    assert 0 < len(tests) < len(inventory) // 2


CONFTEST = """
import pytest
from fastapi.testclient import TestClient

@pytest.fixture
def app(db_session):
    return create_app()

@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c

@pytest.fixture(name="authed")
def _authed(client):
    return client

@pytest.fixture
def db_session():
    return None
"""


def test_app_fixture_tests_follow_fixture_dependencies() -> None:
    """Tests requesting app, client or a fixture built on them are found."""
    sources = {
        "backend/tests/conftest.py": CONFTEST,
        "backend/tests/test_http.py": "def test_get(client):\n    pass\n",
        "backend/tests/test_named.py": "async def test_x(authed):\n    pass\n",
        "backend/tests/test_marked.py": (
            "import pytest\n"
            "pytestmark = pytest.mark.usefixtures('app')\n"
            "def test_x():\n    pass\n"
        ),
        "backend/tests/test_plain.py": "def test_x(db_session):\n    pass\n",
        "backend/tests/test_broken.py": "def broken(:\n",
    }
    assert graph_mod.app_fixture_tests(sources) == {
        "backend/tests/test_http.py",
        "backend/tests/test_named.py",
        "backend/tests/test_marked.py",
    }


def test_fixture_scan_finds_normalised_markers_before_conftest() -> None:
    """Python normalises identifiers before pytest sees the fixture marker."""
    sources = {
        "backend/tests/test_marked.py": "pytestmark = pytest.mark.ｕsefixtures('app')",
        "backend/tests/test_plain.py": "pytestmark = unrelated('app')",
        "backend/tests/conftest.py": CONFTEST,
    }
    assert graph_mod.app_fixture_tests(sources) == {"backend/tests/test_marked.py"}


def test_fixture_scan_does_not_keep_the_whole_suite_in_memory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the previous module can still be live when parsing the next."""
    live: WeakSet[ast.Module] = WeakSet()
    peak = 0
    parse = ast.parse

    def track(source: str) -> ast.Module:
        nonlocal peak
        tree = parse(source)
        live.add(tree)
        peak = max(peak, len(live))
        return tree

    sources = {f"tests/test_{index}.py": "def test_x(app): pass" for index in range(5)}
    sources["tests/conftest.py"] = CONFTEST
    with monkeypatch.context() as patch:
        patch.setattr(graph_mod.ast, "parse", track)
        selected = graph_mod.app_fixture_tests(sources)
    assert len(selected) == 5
    assert peak <= 2


def test_api_change_selects_tests_that_reach_it_over_http() -> None:
    """A router change runs client-fixture tests that never import it."""
    graph = GRAPH | {
        "backend/preloop/api/routes.py": {"top": [], "lazy": []},
        "backend/tests/conftest.py": {"top": [], "lazy": []},
        "backend/tests/test_http.py": {"top": [], "lazy": []},
    }
    sources = {
        "backend/tests/conftest.py": CONFTEST,
        "backend/tests/test_http.py": "def test_get(client):\n    pass\n",
    }
    inventory = [*INVENTORY, "backend/tests/test_http.py"]
    tests, _ = impacted_tests(
        ["backend/preloop/api/routes.py"],
        inventory,
        lambda path: sources.get(path, ""),
        graph,
    )
    assert tests == ["backend/tests/test_http.py"]
    service, _ = impacted_tests(
        ["backend/preloop/later.py"],
        inventory,
        lambda path: sources.get(path, ""),
        graph,
    )
    assert "backend/tests/test_http.py" not in service


@pytest.mark.parametrize("area", ["crud", "models"])
def test_main_model_changes_use_transitive_imports(area: str) -> None:
    """A model or CRUD leaf selects its users and direct PR matches."""
    leaf = f"backend/preloop/models/{area}/record.py"
    users = "backend/tests/services/test_record_users.py"
    named = "backend/tests/models/test_record.py"
    unrelated = "backend/tests/test_unrelated.py"
    graph = {
        leaf: {"top": [], "lazy": []},
        "backend/preloop/services/reader.py": {
            "top": [f"preloop.models.{area}.record"],
            "lazy": [],
        },
        "backend/preloop/services/report.py": {
            "top": ["preloop.services.reader"],
            "lazy": [],
        },
        users: {"top": ["preloop.services.report"], "lazy": []},
        named: {"top": [], "lazy": []},
        unrelated: {"top": [], "lazy": []},
    }
    inv = [unrelated, named, users]
    tests, reason = impacted_tests([leaf], inv, read=lambda _: "", graph=graph)
    assert tests == [named, users]
    assert reason.startswith("import graph:")


def test_main_keeps_direct_pr_matches_through_two_deferred_imports() -> None:
    """PR coverage survives the more conservative lazy-hop graph walk."""
    path = "backend/preloop/service.py"
    test = "backend/tests/test_dependency.py"
    graph = {
        path: {"top": [], "lazy": []},
        "backend/preloop/adapter.py": {"top": [], "lazy": ["preloop.service"]},
        test: {"top": [], "lazy": ["preloop.adapter"]},
    }
    tests, _ = impacted_tests([path], [test], read=lambda _: "", graph=graph)
    assert tests == [test]


def test_main_rerun_preserves_selective_impact() -> None:
    """A failed shard's rerun does not request another whole inventory."""
    result = select(
        ["backend/preloop/core.py"],
        POLICY,
        INVENTORY,
        event="push",
        ref="refs/heads/main",
        attempt=2,
        read=read,
        graph=GRAPH,
    )
    assert result["backend_tier"] == "main"
    assert result["backend_full"] is False


def test_changed_data_reads_each_source_once() -> None:
    """Match basenames and qualified generic names in a single source pass."""
    sources = {
        "backend/preloop/core.py": "Dockerfile",
        "backend/preloop/service.py": "scanner/Dockerfile",
        "backend/preloop/api.py": "review_note.md.j2",
        "backend/preloop/late.py": "docs/guide.txt",
    }
    visits: list[str] = []

    def source(path: str) -> str:
        visits.append(path)
        return sources.get(path, "")

    changed = ci_select.changed_modules(
        [
            "environments/scanner/Dockerfile",
            "templates/review_note.md.j2",
            "copies/review_note.md.j2",
            "docs/guide.txt",
            "backend/preloop/later.py",
        ],
        GRAPH,
        source,
    )
    assert changed == {
        "preloop.service",
        "preloop.api",
        "preloop.late",
        "preloop.later",
    }
    assert sorted(visits) == sorted(GRAPH)


def test_checkout_index_reused_but_custom_graph_changes_are_seen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeated PRs share checkout work without retaining caller-owned edges."""
    calls: list[str] = []
    reverse = graph_mod._reverse

    def counted(
        graph: graph_mod.Graph, kind: str, known: set[str]
    ) -> dict[str, set[str]]:
        calls.append(kind)
        return reverse(graph, kind, known)

    monkeypatch.setattr(graph_mod, "_reverse", counted)
    monkeypatch.setattr(graph_mod, "build", lambda *_: GRAPH)
    # Isolate the synthetic checkout from the real one used in other tests.
    monkeypatch.setattr(
        ci_select,
        "_checkout",
        functools.lru_cache(maxsize=1)(ci_select._checkout.__wrapped__),
    )
    path = "backend/tests/test_api.py"
    for target in ("service", "late"):
        tiers, _ = ci_select.direct_tests(
            [f"backend/preloop/{target}.py"], INVENTORY, read
        )
        assert path in tiers[3]
    assert sorted(calls) == ["lazy", "top"]

    graph = dict(GRAPH)
    paths = ["backend/preloop/late.py"]
    assert path in ci_select.direct_tests(paths, INVENTORY, read, graph)[0][3]
    graph[path] = {"top": [], "lazy": []}
    assert path not in ci_select.direct_tests(paths, INVENTORY, read, graph)[0][3]
