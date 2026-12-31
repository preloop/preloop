"""Choose CI jobs and the backend tests a change affects.

Job selection: the legacy path filters stay authoritative, and security
paths and full events expand them to every job.

Backend test selection has two tiers.

Pull request pushes run the *direct* impact of the diff (``direct_tests``):
changed test files, ``test_<module>`` name matches, test files that import a
changed module at most ``DIRECT_DEPTH`` hops away, and the app-fixture tests
for ``preloop/api`` changes. ``run_backend_shard.py plan`` caps them at
``MAX_PR_SHARDS`` shards in that priority order. Files over the cap run
on ``main`` when the change can reach them, and in the nightly run. Approval
(``ci_control.py approve``) runs the whole inventory only for paths in
``approval_full`` in ``.github/ci-policy.json``. Stacked PRs select tests the
same way, from the diff against their own base. ``GUARDS`` run every time.

Settled pushes to ``main`` follow the transitive static import graph
(``impacted_tests``) and include the PR tier's direct matches. Changes to
test setup, CI, packaging or the migrated schema select the whole inventory.
Version tags, ``ci:full``, full PR reruns, merge queue, nightly and manual
runs also select the whole inventory. Pull requests diff against their
base, and main uses the last green main commit. Without a verified green base,
main runs the full inventory so a cancelled push's changes cannot escape.

Backend Fast files are left out of the shard plan (``shard_tests``) when the
fast lane runs in the same attempt, so no file runs twice.
"""

from __future__ import annotations

import argparse
import fnmatch
import functools
import json
import os
from pathlib import Path
import subprocess
import sys
import re
from typing import Any, Callable, NamedTuple
import urllib.request

import ci_import_graph
from run_backend_shard import MAX_PR_SHARDS, discover_files, needs_go

ROOT = Path(__file__).resolve().parents[1]
SMOKE = (
    "backend/tests/endpoints/test_auth.py",
    "backend/tests/endpoints/test_auth_comprehensive.py",
    "backend/tests/endpoints/test_health.py",
    "backend/tests/models/crud/test_permission_crud.py",
    "backend/tests/models/crud/test_subscription_columns_drivers.py",
    "backend/tests/services/test_permission_prompt.py",
    "backend/tests/services/test_policy_evaluator.py",
)
# Tests that check the whole codebase: every route, table, model or source
# file. A change anywhere can break them without an import edge, so they run
# with every backend selection.
GUARDS = (
    "backend/tests/services/test_operation_classes.py",
    "backend/tests/models/test_credentials_at_rest_doc.py",
    "backend/tests/models/test_account_delete_cascade.py",
    "backend/tests/services/test_application_log_metadata.py",
    "backend/tests/services/test_ci_github_dispatch.py",
    "backend/tests/services/test_retention_purge.py",
    # Every route must be in the restricted CI inventory.
    "backend/tests/api/test_ci_rest_boundary.py",
    "backend/tests/api/test_shared_email_exact_user.py",
    "backend/tests/test_system_roles.py",
)
# Paths whose impact the import graph cannot bound: everything loads them, or
# they change how every test runs. Any match selects the whole inventory.
SHARED_ROOTS = (
    # Every database fixture runs migrations. DDL and data changes are not
    # Python import edges and can affect any test that uses the database.
    "backend/preloop/models/alembic/**",
    "backend/preloop/models/alembic.ini",
    "backend/preloop/models/models/base.py",
    "backend/preloop/config.py",
    "**/conftest.py",
    "pyproject.toml",
    "**/pyproject.toml",
    "requirements/**",
    "**/requirements*.txt",
    "**/requirements*.in",
    "**/*.lock",
    ".github/actions/**",
    ".github/workflows/**",
    ".github/scripts/**",
    ".github/requirements/**",
    ".github/ci-policy.json",
    ".github/*durations.json",
    ".pre-commit-config.yaml",
    "scripts/ci/**",
    "scripts/ci_*.py",
    "scripts/run_backend_shard.py",
    "scripts/init_db.py",
)
# How many deferred (function-local) imports a dependency chain may cross.
# Following them without a bound joins almost every module into one import
# cycle; the replay recorded in the PR that introduced this showed one hop
# catches every historical failure.
LAZY_HOPS = 1
# Names too common to identify the file that mentions them.
GENERIC_NAMES = {
    "__init__.py",
    "Dockerfile",
    "Makefile",
    "README.md",
    "index.html",
    "index.js",
    "index.ts",
    "main.go",
    "package.json",
    "requirements.txt",
}
GRAPH_CACHE = ROOT / ".ci-import-graph.json"
# Backend Fast runs serially under FAST_TIMEOUT_MINUTES (the job's
# ``timeout-minutes`` in ci.yml). Setup (checkout, deps, Postgres, schema)
# takes 1.5 to 2.5 minutes before the first test: the job's Postgres is a
# fresh service container, so the schema template never hits and the schema
# is always migrated (20 s on hosted runners, up to 150 s on slower ones).
# FAST_SETUP_SECONDS is the typical case; the halved timeout covers the slow
# one. Recorded durations underestimate the real serial run by up to
# FAST_OVERRUN (a 755 s estimate ran in 824 s), but only for files they
# weigh: an unweighed file costs a fallback, so the selector reads main's
# latest refresh (CACHED_DURATIONS). The budget keeps a full lane under half
# the timeout; every file it leaves out still runs in the sharded Backend
# Tests job.
FAST_TIMEOUT_MINUTES = 10
# Per-node durations: main's latest refresh (restored from the Actions cache by
# the jobs that plan tests), else the committed snapshot.
CACHED_DURATIONS = ".ci-durations/pytest-durations.json"
COMMITTED_DURATIONS = ".github/pytest-split-durations.json"
FAST_SETUP_SECONDS = 120.0
FAST_OVERRUN = 1.25
FAST_BUDGET_SECONDS = 144.0
# Direct impact on PR pushes: importers at most this many hops from a change.
DIRECT_DEPTH = 2


def matches(path: str, pattern: str) -> bool:
    """Match repository globs, including zero directories for double-star."""
    if fnmatch.fnmatchcase(path, pattern):
        return True
    if "**/" in pattern:
        return matches(path, pattern.replace("**/", "", 1))
    return False


def relevant(paths: list[str], patterns: list[str]) -> bool:
    """Apply include globs with exclusions to each changed path."""
    return any(
        any(matches(path, p) for p in patterns if not p.startswith("!"))
        and not any(matches(path, p[1:]) for p in patterns if p.startswith("!"))
        for path in paths
    )


def _module_name(path: str) -> str:
    """Return the dotted import name of a ``backend/`` source file."""
    parts = Path(path).relative_to("backend").with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


@functools.lru_cache(maxsize=None)
def _read_source(path: str) -> str:
    """Read a test file for import matching; unreadable files match nothing."""
    try:
        return (ROOT / path).read_text(errors="replace")
    except OSError:
        return ""


_DOTTED = re.compile(r"\bpreloop(?:\.\w+)+")
_FROM_IMPORT = re.compile(r"from\s+(preloop(?:\.\w+)*)\s+import\s+(\([^)]*\)|[^\n]*)")


@functools.lru_cache(maxsize=8)
def _import_index(
    inventory: tuple[str, ...], read: Callable[[str], str]
) -> dict[str, frozenset[str]]:
    """Map each test file to every ``preloop`` module name it references.

    A dotted reference also covers its parents (``a.b.c`` names ``a.b``), and
    ``from a import b`` names ``a.b``, so a submodule imported by name counts.
    """
    index: dict[str, frozenset[str]] = {}
    for test in inventory:
        source = read(test)
        names: set[str] = set()
        for match in _DOTTED.finditer(source):
            parts = match.group(0).split(".")
            names.update(".".join(parts[:i]) for i in range(2, len(parts) + 1))
        for match in _FROM_IMPORT.finditer(source):
            for member in re.findall(r"\w+", match.group(2)):
                names.add(f"{match.group(1)}.{member}")
        index[test] = frozenset(names)
    return index


def narrow_tests(
    paths: list[str],
    inventory: list[str],
    read: Callable[[str], str] = _read_source,
    *,
    importers: bool = True,
) -> list[str]:
    """Return changed test files plus module-level matches for changed code."""
    selected = set(paths).intersection(inventory)
    migration_guard = "backend/tests/models/test_alembic_single_head.py"
    if migration_guard in inventory and any(
        path.startswith("backend/preloop/models/alembic/versions/")
        and path.endswith(".py")
        for path in paths
    ):
        selected.add(migration_guard)
    modules = {
        _module_name(path)
        for path in paths
        if path.startswith("backend/preloop/") and path.endswith(".py")
    }
    if modules:
        prefixes = tuple({f"test_{module.rpartition('.')[2]}" for module in modules})
        index = _import_index(tuple(inventory), read) if importers else {}
        selected.update(
            test
            for test in inventory
            if Path(test).stem.startswith(prefixes)
            or (importers and not modules.isdisjoint(index[test]))
        )
    return sorted(selected)


def _mentions(path: str) -> list[str]:
    """Return the strings whose presence in a source file names ``path``."""
    parts = Path(path).parts
    # A match for a longer path already contains its basename. Generic
    # names need the directory, and noncanonical paths may not contain the
    # normalized suffix (for example, two adjacent slashes).
    if parts[-1] not in GENERIC_NAMES:
        return [parts[-1]]
    if len(parts) > 2:
        suffix = "/".join(parts[-2:])
        return [suffix] if suffix in path else [path, suffix]
    return [path]


class _DirectIndex(NamedTuple):
    """The graph and its lookup tables for bounded import walks."""

    graph: ci_import_graph.Graph
    by_name: dict[str, str]
    reverse: dict[str, set[str]]


def _direct_index(graph: ci_import_graph.Graph) -> _DirectIndex:
    """Combine top-level and deferred references for direct selection."""
    by_name = {ci_import_graph.module_name(path): path for path in graph}
    known = set(by_name)
    reverse: dict[str, set[str]] = {}
    for kind in ("top", "lazy"):
        for target, sources in ci_import_graph._reverse(graph, kind, known).items():
            reverse.setdefault(target, set()).update(sources)
    return _DirectIndex(graph, by_name, reverse)


@functools.lru_cache(maxsize=1)
def _checkout() -> _DirectIndex:
    """Index the fixed checkout once per process, never an injected graph."""
    return _direct_index(ci_import_graph.build(ROOT, GRAPH_CACHE))


def _graph(graph: ci_import_graph.Graph | None = None) -> ci_import_graph.Graph:
    """Use a supplied graph as-is or read the current checkout snapshot."""
    return _checkout().graph if graph is None else graph


_APP_TESTS: list[tuple[ci_import_graph.Graph, Callable[[str], str], set[str]]] = []


def _app_fixture_tests(
    graph: ci_import_graph.Graph, read: Callable[[str], str]
) -> set[str]:
    """Find app-fixture tests once per graph and reader (the parse is slow)."""
    for cached_graph, cached_read, cached in _APP_TESTS:
        if cached_graph is graph and cached_read is read:
            return cached
    tests: set[str] = ci_import_graph.app_fixture_tests(
        {path: read(path) for path in graph if path.startswith("backend/tests/")}
    )
    _APP_TESTS[:] = [(graph, read, tests)]
    return tests


def impacted_tests(
    paths: list[str],
    inventory: list[str],
    read: Callable[[str], str] = _read_source,
    graph: ci_import_graph.Graph | None = None,
) -> tuple[list[str], str]:
    """Select the test files a diff can affect.

    Args:
        paths: Changed repository paths, including deleted ones.
        inventory: Every collectable test file.
        read: Returns a file's source text.
        graph: Backend import graph; built from the checkout when omitted.

    Returns:
        The sorted selection (without the smoke set) and the reason recorded
        in the receipt. A shared root returns the whole inventory.
    """
    for path in paths:
        if any(matches(path, pattern) for pattern in SHARED_ROOTS):
            return inventory, f"shared root: {path}"
    modules = changed_modules(paths, _graph(graph), read)
    loaders = ci_import_graph.importers(_graph(graph), sorted(modules), LAZY_HOPS)
    # Include the PR tier's name matches, bounded deferred imports and
    # tests that reach the application through a fixture.
    direct = direct_tiers(paths, inventory, modules, graph, read)
    selected = sorted(
        (loaders & set(inventory)) | {test for tier in direct for test in tier}
    )
    return selected, (
        f"import graph: {len(modules)} changed or mentioning modules select "
        f"{len(selected)} test files"
    )


def _direct_importers(
    graph: ci_import_graph.Graph | None, changed: set[str], depth: int
) -> list[set[str]]:
    """Return the files that reference a changed module, one set per hop.

    Both module-level and deferred references count as one hop each. Unlike
    ``ci_import_graph.importers`` this never takes the transitive closure,
    which reaches about 80% of the suite from any core module.

    Args:
        graph: Supplied graph, or None to reuse the checkout index.
        changed: Dotted names of changed (or deleted) modules.
        depth: Number of hops to follow.

    Returns:
        ``depth`` sets of repository paths; set ``i`` holds the files first
        reached at hop ``i + 1``.
    """
    index = _checkout() if graph is None else _direct_index(graph)
    by_name, reverse = index.by_name, index.reverse
    seen = set(changed)
    frontier = set(changed)
    hops: list[set[str]] = []
    for _ in range(depth):
        frontier = {i for name in frontier for i in reverse.get(name, ())} - seen
        seen |= frontier
        hops.append({by_name[name] for name in frontier if name in by_name})
    return hops


def direct_tests(
    paths: list[str],
    inventory: list[str],
    read: Callable[[str], str] = _read_source,
    graph: ci_import_graph.Graph | None = None,
) -> tuple[list[list[str]], str]:
    """Select a PR push's direct impact as priority tiers.

    Args:
        paths: Changed repository paths, including deleted ones.
        inventory: Every collectable test file.
        read: Returns a file's source text.
        graph: Backend import graph; built from the checkout when omitted.

    Returns:
        Tiers in priority order (changed tests, ``test_<module>`` matches,
        importers at hop 1, hop 2, then app-fixture tests and tests under a
        changed ``conftest.py``), each sorted and disjoint from earlier tiers,
        and the reason recorded in the receipt.
    """
    modules = changed_modules(paths, _graph(graph), read)
    tiers = direct_tiers(paths, inventory, modules, graph, read)
    return tiers, (
        f"direct impact: {len(modules)} changed or mentioning modules select "
        f"{sum(map(len, tiers))} test files (importers up to {DIRECT_DEPTH} hops)"
    )


def changed_modules(
    paths: list[str], graph: ci_import_graph.Graph, read: Callable[[str], str]
) -> set[str]:
    """Find changed modules and Python files that refer to changed data."""
    modules: set[str] = set()
    files: list[str] = []
    for path in paths:
        top = path.split("/")[:2]
        if path.endswith(".py") and top[:1] == ["backend"] and len(top) == 2:
            if top[1] in ci_import_graph.PACKAGES:
                modules.add(ci_import_graph.module_name(path))
                continue
        files.append(path)
    # A data file, template or doc reaches tests through whichever module
    # (or test) spells its name.
    needles = dict.fromkeys(needle for path in files for needle in _mentions(path))
    if needles:
        for source in graph:
            text = read(source)
            if any(needle in text for needle in needles):
                modules.add(ci_import_graph.module_name(source))
    return modules


def direct_tiers(
    paths: list[str],
    inventory: list[str],
    modules: set[str],
    graph: ci_import_graph.Graph | None,
    read: Callable[[str], str],
) -> list[list[str]]:
    """Build the priority tiers shared by PRs and main's impact floor."""
    known = set(inventory)
    changed = set(paths) & known
    guard = "backend/tests/models/test_alembic_single_head.py"
    if guard in known and any(
        p.startswith("backend/preloop/models/alembic/versions/") and p.endswith(".py")
        for p in paths
    ):
        changed.add(guard)
    named = set(narrow_tests(paths, inventory, read, importers=False)) - changed
    hops = _direct_importers(graph, modules, DIRECT_DEPTH)
    extra: set[str] = set()
    if any(m == "preloop.api" or m.startswith("preloop.api.") for m in modules):
        extra |= _app_fixture_tests(_graph(graph), read)
    for path in paths:
        if path.endswith("conftest.py") and path.startswith("backend/tests"):
            scope = path.rpartition("/")[0] + "/"
            extra |= {test for test in inventory if test.startswith(scope)}
    tiers: list[list[str]] = []
    taken: set[str] = set()
    for tier in (changed, named, *hops, extra):
        current = (set(tier) & known) - taken
        tiers.append(sorted(current))
        taken |= current
    return tiers


def file_seconds(durations: dict[str, float]) -> Callable[[str], float]:
    """Return a per-file cost; files without history cost the median file."""
    weights: dict[str, float] = {}
    for node, seconds in durations.items():
        file = node.split("::", 1)[0]
        weights[file] = weights.get(file, 0.0) + seconds
    known = sorted(w for w in weights.values() if w > 0)
    fallback = known[len(known) // 2] if known else 1.0
    return lambda test: weights.get(test, fallback)


def estimated_seconds(tests: list[str], durations: dict[str, float]) -> float:
    """Estimate serial runtime; files without history use the median file."""
    return sum(map(file_seconds(durations), tests))


def fast_seconds(
    durations: dict[str, float], file_durations: dict[str, float]
) -> Callable[[str], float]:
    """Return a conservative per-file cost for packing the fast lane.

    The fast lane must not overrun its timeout, so each file costs the larger
    of its per-node total and its per-file shard timing, and a file with
    neither costs the 90th percentile known file. A median fallback would let
    the cheapest-first packer favour exactly the files nobody has measured.

    Args:
        durations: Recorded per-node durations in seconds.
        file_durations: Recorded per-file shard durations in seconds.

    Returns:
        A function from test file to estimated seconds.
    """
    weights: dict[str, float] = dict(file_durations)
    for node, seconds in durations.items():
        file = node.split("::", 1)[0]
        weights[file] = weights.get(file, 0.0) + seconds
    for file, seconds in file_durations.items():
        weights[file] = max(weights[file] - seconds, seconds)
    known = sorted(w for w in weights.values() if w > 0)
    fallback = known[len(known) * 9 // 10] if known else 1.0
    return lambda test: weights.get(test, fallback)


def fast_selection(
    paths: list[str],
    inventory: list[str],
    tests: list[str],
    impact_reason: str,
    cost: Callable[[str], float],
    read: Callable[[str], str] = _read_source,
) -> tuple[list[str], str]:
    """Choose Backend Fast files within the serial time budget.

    Unknown impact (``tests == inventory``) keeps the full heavy tier in the
    shards, so fast feedback narrows to smoke, changed tests and module
    matches. Any selection over ``FAST_BUDGET_SECONDS`` narrows the same way;
    if module importers alone still exceed it, only ``test_<module>*`` files
    are kept, and if those still exceed it ``capped_tests`` packs the closest
    files into the budget.

    Args:
        paths: Changed repository paths.
        inventory: Every collectable test file.
        tests: The impact selection for the heavy tier.
        impact_reason: Why ``tests`` was chosen.
        cost: Conservative per-file seconds (``fast_seconds``).
        read: Returns a test file's source text.

    Returns:
        The sorted fast files and the reason recorded in the receipt.
    """
    fast = sorted(set(SMOKE) | set(tests))
    if tests == inventory:
        why = impact_reason
    else:
        total = sum(map(cost, fast))
        if total <= FAST_BUDGET_SECONDS:
            return fast, impact_reason
        why = f"over fast budget ({total:.0f}s > {FAST_BUDGET_SECONDS:.0f}s)"
    fast = sorted(set(SMOKE) | set(narrow_tests(paths, inventory, read)))
    if sum(map(cost, fast)) <= FAST_BUDGET_SECONDS:
        return fast, f"{why}: smoke, changed tests and module importers"
    names = narrow_tests(paths, inventory, read, importers=False)
    fast = sorted(set(SMOKE) | set(names))
    if sum(map(cost, fast)) <= FAST_BUDGET_SECONDS:
        return fast, f"{why}: smoke, changed tests and test_<module> files"
    fast = capped_tests(paths, inventory, names, cost, read)
    return fast, (
        f"{why}: smoke, changed tests and test_<module> files capped at "
        f"{FAST_BUDGET_SECONDS:.0f}s ({len(fast)} files; the rest run sharded)"
    )


def capped_tests(
    paths: list[str],
    inventory: list[str],
    names: list[str],
    cost: Callable[[str], float],
    read: Callable[[str], str] = _read_source,
) -> list[str]:
    """Pack the closest tests into ``FAST_BUDGET_SECONDS``.

    Smoke always runs. Then, tier by tier, changed test files, ``test_<module>``
    matches and module importers are added cheapest first while they fit, so
    a broad diff gets as many of its closest tests as the budget allows.

    Args:
        paths: Changed repository paths.
        inventory: Every collectable test file.
        names: Changed tests plus ``test_<module>`` matches.
        cost: Conservative per-file seconds (``fast_seconds``).
        read: Returns a test file's source text.

    Returns:
        The sorted fast files; only smoke may exceed the budget.
    """
    changed = [p for p in paths if p in inventory]
    tiers = (changed, names, narrow_tests(paths, inventory, read))
    chosen = set(SMOKE) & set(inventory) or set(SMOKE)
    spent = sum(map(cost, chosen))
    for tier in tiers:
        for test in sorted(set(tier) - chosen, key=lambda t: (cost(t), t)):
            if spent + cost(test) <= FAST_BUDGET_SECONDS:
                chosen.add(test)
                spent += cost(test)
    return sorted(chosen)


def select(
    paths: list[str],
    policy: dict[str, Any],
    inventory: list[str],
    *,
    event: str = "pull_request",
    ref: str = "",
    labels: tuple[str, ...] = (),
    attempt: int = 1,
    durations: dict[str, float] | None = None,
    read: Callable[[str], str] = _read_source,
    graph: ci_import_graph.Graph | None = None,
    file_durations: dict[str, float] | None = None,
    tier: str = "",
) -> dict[str, Any]:
    """Return job and backend test decisions with their reasons.

    Args:
        paths: Changed repository paths (PR diff, or the ``main`` push diff).
        policy: Parsed ``.github/ci-policy.json``.
        inventory: Every collectable test file.
        event: ``GITHUB_EVENT_NAME``.
        ref: ``GITHUB_REF``; a push to ``refs/heads/main`` is selective.
        labels: Pull request label names.
        attempt: ``GITHUB_RUN_ATTEMPT``.
        durations: Recorded per-node durations in seconds.
        read: Returns a file's source text.
        graph: Backend import graph; built from the checkout when omitted.
        file_durations: Recorded per-file shard durations in seconds, used
            with ``durations`` to price the fast lane conservatively.
        tier: ``workflow_dispatch`` input; ``nightly`` enables Windows jobs.

    Returns:
        The receipt: job outputs (``live``), the backend test files, their
        reason, count and shard plan, and the fast-lane selection.
    """
    durations = durations or {}
    fast_cost = fast_seconds(durations, file_durations or {})
    main_push = event == "push" and ref == "refs/heads/main"
    nightly = event == "workflow_dispatch" and tier == "nightly"
    legacy = {k: relevant(paths, v) for k, v in policy["legacy"].items()}
    reason = ""
    if nightly:
        reason = "nightly"
    elif event != "pull_request":
        reason = event
    elif attempt > 1:
        reason = "full PR rerun"
    elif "ci:full" in labels:
        reason = "ci:full"
    elif relevant(paths, policy["sensitive"]):
        reason = "security, dependency or CI path"
    elif not paths:
        reason = "empty or unavailable diff"
    full = bool(reason)
    live = {k: full or legacy["workflow"] or v for k, v in legacy.items()}
    candidate = {k: full or relevant(paths, v) for k, v in policy["leaves"].items()}
    live.update(candidate)
    live["windows"] = nightly
    live["claude_org_plugin"] = main_push and (
        not paths or relevant(paths, policy.get("main_claude_org_plugin", []))
    )
    # Fuzzing and the CLI vulnerability scan are not per-change gates: fuzz
    # runs only in full-event runs (nightly, tags, manual, merge queue), and
    # the scan runs when Go modules change and in those runs (new advisories
    # land without a diff). A main push path-gates the scan like a PR.
    live["fuzz"] = event != "pull_request" and not main_push
    live["vuln"] = relevant(paths, policy["leaves"]["vuln"]) or (
        full and (not main_push or not paths)
    )

    # Backend tests: only the jobs' full reasons that mean "validate
    # everything" select the whole inventory. A security path still runs
    # every job, but its tests come from the import graph like any module.
    tests_full = ""
    if main_push:
        if not paths:
            tests_full = "empty or unavailable main diff"
    elif event != "pull_request" or reason in {
        "full PR rerun",
        "ci:full",
        "empty or unavailable diff",
    }:
        tests_full = reason
    order: list[str] = []
    if tests_full:
        tests, impact_reason = inventory, tests_full
        backend_tier = "full"
    elif main_push:
        tests, impact_reason = impacted_tests(paths, inventory, read, graph)
        backend_tier = "main"
    else:
        tiers, impact_reason = direct_tests(paths, inventory, read, graph)
        tests = sorted(t for tier in tiers for t in tier)
        order = [t for tier in tiers for t in tier]
        backend_tier = "direct"
    # A direct selection is capped by the planner, so it never proves the
    # whole suite even when it names every file.
    backend_full = backend_tier != "direct" and set(tests) >= set(inventory)
    backend = sorted(set(tests) | (set(SMOKE + GUARDS) & set(inventory)))
    fast: list[str] = []
    fast_reason = "backend not selected"
    if live["backend"]:
        fast, fast_reason = fast_selection(
            paths, inventory, tests, impact_reason, fast_cost, read
        )
    # Backend Fast already runs its files in this attempt; never run them
    # again in a shard. An all-fast selection keeps one shard so the suite
    # still produces its coverage and result receipt.
    shard_tests = sorted(set(backend) - set(fast)) or backend
    # The planner caps a direct selection at MAX_PR_SHARDS shards with its own
    # duration weights, keeping files in this priority order. Smoke and guard
    # tests go first, so a broad diff cannot push them past the cap.
    if order:
        always = [t for t in SMOKE + GUARDS if t in inventory]
        keep = set(shard_tests)
        order = [t for t in dict.fromkeys([*always, *order]) if t in keep]
    return {
        "version": policy["version"],
        "mode": "impact",
        "tier": "nightly" if nightly else backend_tier,
        "full": full,
        "reason": reason or "legacy job paths remain authoritative",
        "paths": paths,
        "legacy": legacy,
        "live": live,
        "candidate_leaves": candidate,
        "candidate_tests": backend,
        "shard_tests": shard_tests,
        "shard_order": order,
        "shard_cap": MAX_PR_SHARDS if backend_tier == "direct" else 0,
        "fast_deduped": len(shard_tests) < len(backend),
        "impact_reason": impact_reason,
        "backend_tier": backend_tier,
        "backend_full": backend_full,
        # ci_control.py approve runs the full suite only for these PRs. The list
        # is deliberately shorter than SHARED_ROOTS: migrations and config.py
        # change often, so their full run happens once, on main.
        "approval_full": relevant(paths, policy["approval_full"]),
        "backend_count": len(backend),
        "backend_estimated_seconds": round(estimated_seconds(backend, durations), 1),
        "fast_tests": fast,
        "fast_needs_go": any(needs_go(ROOT / test) for test in fast),
        "fast_reason": fast_reason,
        "fast_estimated_seconds": round(sum(map(fast_cost, fast)), 1),
    }


def rerun_full(receipt: dict[str, Any], inventory: list[str]) -> dict[str, Any]:
    """Turn a green PR receipt into the approval-time full backend selection.

    ``ci_control.py approve`` re-runs only ``Plan backend shards`` and its
    dependants on the unchanged commit. Every other job already passed on
    this SHA, and Backend Fast is not re-run, so its files go back into the
    shards.

    Args:
        receipt: The ``ci-selection.json`` written by the first attempt.
        inventory: Every collectable test file.

    Returns:
        The receipt with the whole inventory selected for the shards.
    """
    return {
        **receipt,
        "candidate_tests": inventory,
        "shard_tests": inventory,
        "shard_order": [],
        "shard_cap": 0,
        "fast_deduped": False,
        "backend_tier": "full",
        "backend_full": True,
        "backend_count": len(inventory),
        "impact_reason": "approval: full backend suite on the unchanged commit",
        "attempt": os.environ.get("GITHUB_RUN_ATTEMPT", receipt.get("attempt")),
    }


def changed_paths(base: str, head: str) -> list[str]:
    """Read the complete PR diff; renames include both old and new paths."""
    result = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", f"{base}...{head}"],
        check=True,
        capture_output=True,
    )
    return sorted(set(result.stdout.decode().strip("\0").split("\0")) - {""})


def _is_commit(sha: str) -> bool:
    """Whether ``sha`` names a commit present in the checkout."""
    if not sha or set(sha) == {"0"}:
        return False
    return (
        subprocess.run(
            ["git", "cat-file", "-e", f"{sha}^{{commit}}"], capture_output=True
        ).returncode
        == 0
    )


def last_green_main(head: str) -> str:
    """Return the newest ``main`` commit before ``head`` whose CI run passed.

    Superseded runs can leave several untested commits on main. Any
    API or ancestry problem returns an empty string so the caller
    selects the full inventory.

    Args:
        head: The commit under test.

    Returns:
        A commit SHA that is an ancestor of ``head``, or ``""``.
    """
    token = os.environ.get("GITHUB_TOKEN", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not token or not repo:
        return ""
    url = (
        f"https://api.github.com/repos/{repo}/actions/workflows/ci.yml/runs"
        "?branch=main&event=push&status=success&per_page=30"
    )
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            runs = json.load(response).get("workflow_runs", [])
    except (OSError, ValueError):
        return ""
    for run in runs:
        sha = str(run.get("head_sha") or "")
        if sha == head or not _is_commit(sha):
            continue
        ancestor = subprocess.run(
            ["git", "merge-base", "--is-ancestor", sha, head], capture_output=True
        )
        if ancestor.returncode == 0:
            return sha
    return ""


def recorded_durations(root: Path) -> dict[str, float]:
    """Return per-node test durations, preferring main's latest refresh.

    ``main`` rewrites ``CACHED_DURATIONS`` after every complete backend run,
    and the shard planner already reads it. The committed file is a fallback
    that ages: a test file added after it was written has no weight, costs
    the fallback percentile, and can fill Backend Fast far past its budget.

    Args:
        root: Repository root.

    Returns:
        Node ids mapped to seconds.
    """
    cached = root / CACHED_DURATIONS
    if cached.is_file() and cached.stat().st_size:
        print(f"durations: {CACHED_DURATIONS} (latest main refresh)")
        return dict(json.loads(cached.read_text()))
    print(f"durations: {COMMITTED_DURATIONS} (no cached main refresh)")
    return dict(json.loads((root / COMMITTED_DURATIONS).read_text()))


def main() -> int:
    """Write job outputs and the auditable selector receipt."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-fast", action="store_true")
    parser.add_argument(
        "--rerun-full",
        action="store_true",
        help="rewrite ci-selection.json for the approval-time full backend run",
    )
    args = parser.parse_args()
    receipt_path = ROOT / "ci-selection.json"
    if args.rerun_full:
        receipt = rerun_full(json.loads(receipt_path.read_text()), discover_files(ROOT))
        receipt_path.write_text(json.dumps(receipt, indent=2) + "\n")
        return 0
    if args.run_fast:
        tests = json.loads(receipt_path.read_text())["fast_tests"]
        if not tests:
            return 0
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                *tests,
                "-q",
                "-m",
                "not integration",
                # Fast files leave the shard plan, so the fast lane feeds
                # the combined coverage floor instead.
                "--cov=preloop",
                "--cov-report=",
                "--junitxml=fast-test-results.xml",
            ],
            check=False,
            env={**os.environ, "PRELOOP_DISABLE_TELEMETRY": "true"},
        ).returncode
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    pr = event.get("pull_request", {})
    name = os.environ["GITHUB_EVENT_NAME"]
    ref = os.environ.get("GITHUB_REF", "")
    group = event.get("merge_group", {})
    head = (
        pr.get("head", {}).get("sha")
        or group.get("head_sha")
        or os.environ.get("CI_HEAD_SHA")
        or os.environ["GITHUB_SHA"]
    )
    main_push = name == "push" and ref == "refs/heads/main"
    if main_push:
        base = last_green_main(head)
    else:
        base = (
            pr.get("base", {}).get("sha")
            or group.get("base_sha")
            or os.environ.get("CI_BASE_SHA")
            or event.get("before")
            or subprocess.check_output(["git", "rev-parse", "HEAD^"], text=True).strip()
        )
    paths: list[str] = []
    if name == "pull_request":
        paths = changed_paths(base, head)
    elif main_push and _is_commit(base):
        paths = changed_paths(base, head)
    durations = recorded_durations(ROOT)
    receipt = select(
        paths,
        json.loads((ROOT / ".github/ci-policy.json").read_text()),
        discover_files(ROOT),
        event=name,
        ref=ref,
        labels=tuple(label["name"] for label in pr.get("labels", [])),
        attempt=int(os.environ["GITHUB_RUN_ATTEMPT"]),
        tier=os.environ.get("CI_TIER", ""),
        durations=durations,
        file_durations=json.loads(
            (ROOT / ".github/backend-shard-durations.json").read_text()
        ),
    )
    receipt.update(
        head_sha=head,
        base_sha=base,
        tested_sha=subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True
        ).strip(),
        pr_created_at=pr.get("created_at"),
        pr_ready=not pr.get("draft", False) if pr else None,
        actor_kind="bot" if event.get("sender", {}).get("type") == "Bot" else "unknown",
        trigger=name,
        run_id=os.environ["GITHUB_RUN_ID"],
        attempt=os.environ["GITHUB_RUN_ATTEMPT"],
    )
    receipt_path.write_text(json.dumps(receipt, indent=2) + "\n")
    outputs = {
        **{k: str(v).lower() for k, v in receipt["live"].items()},
        "full": str(receipt["full"]).lower(),
        "backend_full": str(receipt["backend_full"]).lower(),
        "fast_needs_go": str(receipt["fast_needs_go"]).lower(),
        "attempt": os.environ["GITHUB_RUN_ATTEMPT"],
    }
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        for key, value in outputs.items():
            output.write(f"{key}={value}\n")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        summary.write(
            f"### Backend test selection\n\n{receipt['backend_count']} of "
            f"{len(discover_files(ROOT))} test files: "
            f"{receipt['impact_reason']}\n\n"
        )
        summary.write("### Selection receipt\n\n```json\n")
        summary.write(json.dumps(receipt, indent=2) + "\n```\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
