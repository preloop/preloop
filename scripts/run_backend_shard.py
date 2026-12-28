"""Plan and run balanced backend test shards before pytest imports the suite.

``plan`` packs test files into shards greedily, heaviest first, so groups are
not contiguous. A file heavier than a third of the per-shard target is split
into node-level slices: each shard that owns a slice runs the file and
deselects the recorded nodes of the other slices. Stale duration entries can
only deselect tests that no longer exist; tests without history run, and are
weighed at the median test duration. ``run`` executes one planned shard with
pytest-xdist work stealing, each worker on its own database clone.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import math
import os
import re
from pathlib import Path
import statistics
import subprocess
import sys
import tomllib


def _conftest_ignores(directory: Path) -> tuple[list[str], list[str]]:
    """Read static pytest ignore declarations without importing conftest."""
    conftest = directory / "conftest.py"
    if not conftest.is_file():
        return [], []
    ignored: list[str] = []
    globs: list[str] = []
    tree = ast.parse(conftest.read_text())
    handled_targets: set[int] = set()
    for node in tree.body:
        target = None
        value = None
        if isinstance(node, ast.Assign):
            if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                target, value = node.targets[0].id, node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target, value = node.target.id, node.value
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            target, value = node.target.id, node.value
        if target not in {"collect_ignore", "collect_ignore_glob"}:
            continue
        if value is None:
            continue
        if isinstance(node, ast.Assign):
            handled_targets.add(id(node.targets[0]))
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            handled_targets.add(id(node.target))
        try:
            entries = ast.literal_eval(value)
        except (ValueError, TypeError, SyntaxError) as exc:
            raise ValueError(
                f"Dynamic pytest ignore is unsupported: {conftest}"
            ) from exc
        if not isinstance(entries, (list, tuple)) or not all(
            isinstance(entry, str) for entry in entries
        ):
            raise ValueError(f"Pytest ignore must be a list of paths: {conftest}")
        destination = ignored if target == "collect_ignore" else globs
        if isinstance(node, ast.AugAssign):
            if not isinstance(node.op, ast.Add):
                raise ValueError(f"Unsupported pytest ignore update: {conftest}")
            destination.extend(entries)
        else:
            destination[:] = entries
    for walked in ast.walk(tree):
        if isinstance(walked, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if walked.name == "pytest_ignore_collect":
                raise ValueError(
                    f"Dynamic pytest ignore hook is unsupported: {conftest}"
                )
        if (
            isinstance(walked, ast.Name)
            and isinstance(walked.ctx, ast.Store)
            and walked.id in {"collect_ignore", "collect_ignore_glob"}
            and id(walked) not in handled_targets
        ):
            raise ValueError(f"Dynamic pytest ignore is unsupported: {conftest}")
    return ignored, globs


def discover_files(root: Path) -> list[str]:
    """Discover configured test files without importing tests or fixtures."""
    config = tomllib.loads((root / "pyproject.toml").read_text())["tool"]["pytest"][
        "ini_options"
    ]
    patterns = config["python_files"]
    if isinstance(patterns, str):
        patterns = patterns.split()
    excluded = config.get("norecursedirs", [])
    ignores: dict[Path, tuple[list[str], list[str]]] = {}

    def ignored(path: Path) -> bool:
        for directory in (path.parent, *path.parent.parents):
            if not directory.is_relative_to(root):
                break
            if directory not in ignores:
                ignores[directory] = _conftest_ignores(directory)
            rules, globs = ignores[directory]
            relative = path.relative_to(directory).as_posix()
            if any(
                relative == rule or relative.startswith(f"{rule}/") for rule in rules
            ):
                return True
            if any(fnmatch.fnmatch(relative, pattern) for pattern in globs):
                return True
        return False

    files: set[str] = set()
    for test_root in config["testpaths"]:
        for directory, dirs, names in os.walk(root / test_root):
            dirs[:] = sorted(
                name
                for name in dirs
                if not (Path(directory) / name / "pyvenv.cfg").is_file()
                and not any(
                    fnmatch.fnmatch(
                        (Path(directory) / name).relative_to(root).as_posix()
                        if "/" in rule
                        else name,
                        rule,
                    )
                    for rule in excluded
                )
                and not ignored(Path(directory) / name)
            )
            for name in names:
                path = Path(directory) / name
                if any(
                    fnmatch.fnmatch(name, pattern) for pattern in patterns
                ) and not ignored(path):
                    files.add(path.relative_to(root).as_posix())
    return sorted(files)


# JUnit outliers: cold Go builds, fresh interpreters and bulk database fixtures.
# Keep their module-scoped fixtures together in one pytest process.
SERIAL_FILES = frozenset(
    {
        "backend/tests/api/test_ci_tool_evidence.py",
        "backend/tests/api/test_gateway_import_footprint.py",
        "backend/tests/api/test_multiuser_edition.py",
        "backend/tests/models/crud/test_ai_model_detail_bounds.py",
        "backend/tests/test_flow_orchestrator.py",
    }
)

SPLIT_FRACTION = 1 / 3
DEFAULT_MAX_RATIO = 1.15
_PARAMS = re.compile(r"\[.*\]$")

# JUnit totals include worker contention. Plan for the slowest runner a shard
# can be routed to: the matrix is planned before runners are picked. The AWS
# pool (ci-aws-*) instances have two vCPUs ("configured=4, effective=2"), and
# two xdist workers next to the job's PostgreSQL deliver 1.4-1.8 case-seconds
# per wall second (run 48179847778); the deb/preloop runners measured the same.
# At the former 2.0 (calibrated on 4-vCPU hosted runners) every private shard
# ran 8-10.5 minutes and about half hit the ten-minute timeout; hosted shards
# finished in about seven. Reserve time for setup, collection and teardown
# independently. Applies to pull request pushes.
JOB_BUDGET = 540
# The whole suite (main, nightly, approval reruns) packs into fewer, longer
# jobs. At nine minutes each it needed 172, and on our own runners a job spent
# more time on setup and cleanup than on tests. This is a prediction for the
# slowest runner: a shard planned to it takes roughly 13 minutes on ours.
FULL_JOB_BUDGET = 1900
WORKER_RATE = 1.3
# A pull request push (ci_select's "direct" tier) runs at most this many
# shards. Files past the cap are left to main and the nightly run, and to
# the approval-time full run for dependency and CI changes. The cap fills to CAP_FILL of the shards' capacity so the
# greedy packing still fits every shard in the budget.
MAX_PR_SHARDS = 8
CAP_FILL = 0.9
# Keep extra setup headroom for hosted jobs that restore cold or slow caches.
HOSTED_OVERHEAD = 115
SQLALCHEMY_CHECK = 12


# Tests that build or run the Go CLI. Only shards holding one of them pay
# for the Go toolchain setup.
_GO_USE = re.compile(
    r"""shutil\.which\(\s*["']go["']\s*\)|\[\s*["']go["']\s*,\s*["'](?:build|run|test|vet)["']"""
)


def needs_go(path: Path) -> bool:
    """Whether a test file builds or runs the Go toolchain.

    Args:
        path: Test file.

    Returns:
        True when the source calls ``shutil.which("go")`` or runs
        ``go build``/``run``/``test``/``vet``; unreadable files count as
        needing Go, which only costs setup time.
    """
    try:
        return bool(_GO_USE.search(path.read_text(errors="replace")))
    except OSError:
        return True


def _test_functions(path: Path) -> set[str]:
    """Return ``Class::test`` / ``test`` names defined in one file, statically."""
    try:
        tree = ast.parse(path.read_text())
    except (OSError, SyntaxError, ValueError):
        return set()
    names: set[str] = set()

    def visit(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("test"):
                    names.add(f"{prefix}{node.name}")
            elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                visit(node.body, f"{prefix}{node.name}::")

    visit(tree.body, "")
    return names


def _function_of(node: str) -> str:
    """Strip the file and parametrize id from a node id."""
    return _PARAMS.sub("", node.split("::", 1)[1]) if "::" in node else ""


def file_weights(
    files: list[str], durations: dict[str, float], root: Path
) -> tuple[dict[str, float], dict[str, dict[str, float]]]:
    """Estimate each file's serial seconds and collect its known node timings.

    Args:
        files: Test files that exist now.
        durations: Node ids (``path::test``) or whole files mapped to seconds.
        root: Repository root, used to count test functions in each file.

    Returns:
        File weights, and the recorded node durations of each file.

    Raises:
        ValueError: A duration is negative or not finite.
    """
    nodes: dict[str, dict[str, float]] = {}
    whole: dict[str, float] = {}
    for node, duration in durations.items():
        if not math.isfinite(duration) or duration < 0:
            raise ValueError(f"invalid test duration for {node}")
        path = node.split("::", 1)[0]
        if "::" in node:
            nodes.setdefault(path, {})[node] = duration
        else:
            whole[path] = whole.get(path, 0.0) + duration
    node_values = [v for per in nodes.values() for v in per.values()]
    median_test = max(statistics.median(node_values), 0.001) if node_values else 0.0
    known_files = [w for path, w in whole.items() if w > 0]
    median_file = max(statistics.median(known_files), 1.0) if known_files else 1.0
    weights: dict[str, float] = {}
    for path in files:
        recorded = nodes.get(path, {})
        if path in whole:
            weights[path] = max(whole[path], 0.001)
            continue
        if not median_test:
            weights[path] = median_file
            continue
        seen = {_function_of(node) for node in recorded}
        new = _test_functions(root / path) - seen
        if not recorded and not new:
            new = {"<unknown>"}
        weights[path] = max(sum(recorded.values()) + median_test * len(new), 0.001)
    return weights, {path: nodes.get(path, {}) for path in files}


def _lpt(items: list[tuple[str, float]], bins: int) -> list[list[str]]:
    """Assign weighted items to bins, heaviest first, onto the lightest bin."""
    loads = [0.0] * bins
    groups: list[list[str]] = [[] for _ in range(bins)]
    for name, weight in sorted(items, key=lambda item: (-item[1], item[0])):
        index = min(range(bins), key=lambda i: (loads[i], i))
        loads[index] += weight
        groups[index].append(name)
    return groups


def plan_shards(
    files: list[str], durations: dict[str, float], shards: int, root: Path
) -> dict:
    """Pack files (and slices of heavy files) into balanced shards.

    Args:
        files: Test files that exist now.
        durations: Recorded node or file durations in seconds.
        shards: Number of shards.
        root: Repository root.

    Returns:
        A JSON-serialisable plan with ``shards``: one entry per shard holding
        ``files``, ``deselect`` and predicted ``seconds``.

    Raises:
        ValueError: ``shards`` is not between one and the number of files.
    """
    if shards < 1 or shards > len(files):
        raise ValueError("shards must be between one and the number of test files")
    weights, nodes = file_weights(files, durations, root)
    target = sum(weights.values()) / shards
    limit = target * SPLIT_FRACTION
    items: list[tuple[str, float]] = []
    slices: dict[str, list[str]] = {}
    for path in files:
        weight = weights[path]
        recorded = nodes[path]
        count = min(shards, len(recorded), math.ceil(weight / limit))
        if weight <= limit or count < 2:
            items.append((path, weight))
            continue
        groups = _lpt(list(recorded.items()), count)
        extra = (weight - sum(recorded.values())) / count
        for index, group in enumerate(groups):
            key = f"{path}#{index}"
            slices[key] = group
            items.append((key, sum(recorded[n] for n in group) + extra))
    packed = _lpt(items, shards)
    loads = dict(items)
    plan: list[dict] = []
    for group in packed:
        owned = set(group)
        selected = sorted({name.split("#", 1)[0] for name in group})
        own_nodes = [n for key in group if key in slices for n in slices[key]]
        # pytest's --deselect matches node-id prefixes: deselecting
        # ``test_get`` would also drop an owned ``test_get_user``. Such a
        # node runs here as well; a duplicate is safe, a lost test is not.
        deselect = sorted(
            node
            for key, members in slices.items()
            if key not in owned and key.split("#", 1)[0] in selected
            for node in members
            if not any(own.startswith(node) for own in own_nodes)
        )
        plan.append(
            {
                "files": selected,
                "deselect": deselect,
                "seconds": round(sum(loads[name] for name in group), 3),
            }
        )
    return {"shards": plan, "split_files": sorted({k.split("#")[0] for k in slices})}


def spread(plan: dict) -> tuple[float, float]:
    """Return the predicted max and mean shard seconds of a plan."""
    seconds = [shard["seconds"] for shard in plan["shards"]]
    return max(seconds), statistics.fmean(seconds)


def _load_durations(path: Path) -> dict[str, float]:
    loaded = json.loads(path.read_text())
    if not isinstance(loaded, dict):
        raise ValueError(f"{path} must map test ids to seconds")
    return {str(k): float(v) for k, v in loaded.items()}


def budget_plan(
    files: list[str],
    durations: dict[str, float],
    root: Path,
    max_shards: int = 0,
    job_budget: int = JOB_BUDGET,
) -> dict:
    """Pack every selected file into jobs within the predicted wall-time budget.

    Args:
        files: Test files to run.
        durations: Recorded node or file durations in seconds.
        root: Repository root.
        max_shards: When positive, never plan more regular shards than this
            (serial groups included); the shards then run over budget rather
            than multiply.
        job_budget: Predicted seconds one job may take, setup included.

    Returns:
        The plan: shards with files, node slices, predicted seconds, the serial
        flag and whether the shard needs Go, the split files and the shard that
        runs the SQLAlchemy compatibility check.
    """
    weights, nodes = file_weights(files, durations, root)
    shards: list[dict] = []
    split_files: list[str] = []
    for serial in (True, False):
        rate = 1.0 if serial else WORKER_RATE
        overhead = HOSTED_OVERHEAD
        # Leave space for the compatibility check on at least one group,
        # including a selective run that has only one group.
        capacity = (job_budget - overhead - SQLALCHEMY_CHECK) * rate
        items: dict[str, tuple[str, list[str] | None, float]] = {}
        for path in sorted(files):
            if (path in SERIAL_FILES) != serial:
                continue
            weight = weights[path]
            recorded = nodes[path]
            if weight <= capacity or serial or not recorded:
                items[path] = (path, None, weight)
                continue
            extra = max(0.0, weight - sum(recorded.values()))
            count = math.ceil(weight / (0.85 * capacity))
            if not extra:
                count = min(count, len(recorded))
            for index, group in enumerate(_lpt(list(recorded.items()), count)):
                # The collector distributes unseen nodes across these slices.
                seconds = max(
                    sum(recorded[node] for node in group) + extra / count, 0.001
                )
                items[f"{path}#{index}"] = (path, group, seconds)
            split_files.append(path)

        for path, _, seconds in items.values():
            if seconds > capacity:
                raise ValueError(f"{path} exceeds the {job_budget}s shard budget")
        if not items:
            continue
        costs = {key: item[2] for key, item in items.items()}
        count = math.ceil(sum(costs.values()) / capacity)
        limit = 0
        if max_shards > 0:
            # Serial groups planned first keep their slots.
            limit = max(1, max_shards - len(shards))
            count = min(count, limit)
        while True:
            groups = _lpt(list(costs.items()), count)
            loads = [sum(costs[key] for key in group) for group in groups]
            if max(loads) <= capacity or (limit and count >= limit):
                break
            count += 1

        for keys, seconds in zip(groups, loads, strict=True):
            paths = sorted({items[key][0] for key in keys})
            owned: dict[str, list[list[str]]] = {}
            for key in keys:
                path, node_slice, _ = items[key]
                if node_slice is not None:
                    owned.setdefault(path, []).append(node_slice)
            shards.append(
                {
                    "files": paths,
                    "nodes": owned,
                    "seconds": round(seconds, 3),
                    "serial": serial,
                    "go": any(needs_go(root / path) for path in paths),
                    "hosted_seconds": round(overhead + seconds / rate, 2),
                }
            )
    # Run the compatibility test on a shard with enough room for both versions.
    compatibility = min(shards, key=lambda shard: shard["hosted_seconds"])
    compatibility["hosted_seconds"] += SQLALCHEMY_CHECK
    return {
        "shards": shards,
        "split_files": split_files,
        "compatibility_group": shards.index(compatibility) + 1,
    }


def cap_files(
    order: list[str],
    durations: dict[str, float],
    root: Path,
    shards: int = MAX_PR_SHARDS,
) -> tuple[list[str], list[str]]:
    """Keep the highest-priority files that fit in ``shards`` budgeted shards.

    Serial files run without xdist, so they cost ``WORKER_RATE`` times their
    serial seconds.

    Args:
        order: Test files, most important first.
        durations: Recorded node or file durations in seconds.
        root: Repository root.
        shards: Shard cap.

    Returns:
        The kept files and the deferred ones, both sorted.
    """
    weights, _ = file_weights(order, durations, root)
    capacity = (JOB_BUDGET - HOSTED_OVERHEAD - SQLALCHEMY_CHECK) * WORKER_RATE
    budget = CAP_FILL * shards * capacity
    spent = 0.0
    kept: list[str] = []
    deferred: list[str] = []
    for test in order:
        price = weights[test] * (WORKER_RATE if test in SERIAL_FILES else 1.0)
        if spent + price <= budget:
            kept.append(test)
            spent += price
        else:
            deferred.append(test)
    return sorted(kept), sorted(deferred)


def command_plan(args: argparse.Namespace, root: Path) -> int:
    """Write a plan, print predicted seconds, and enforce the balance ratio."""
    files = discover_files(root)
    selection = getattr(args, "selection", None)
    cap = 0
    order: list[str] = []
    if selection is not None:
        receipt = json.loads(selection.read_text())
        chosen = set(receipt.get("shard_tests") or receipt["candidate_tests"])
        files = [path for path in files if path in chosen]
        if not files:
            print("::error::the selection receipt names no collectable test file")
            return 2
        cap = int(receipt.get("shard_cap") or 0)
        present = set(files)
        order = [t for t in receipt.get("shard_order") or [] if t in present]
        order += [t for t in files if t not in set(order)]
    durations = _load_durations(args.durations)
    if getattr(args, "budget", False):
        deferred: list[str] = []
        if cap:
            files, deferred = cap_files(order, durations, root, cap)
        # Only a pull request push carries a cap; it keeps its short shards.
        whole_suite = selection is not None and not cap
        job_budget = FULL_JOB_BUDGET if whole_suite else JOB_BUDGET
        planned = budget_plan(files, durations, root, cap, job_budget)
        planned["deferred"] = deferred
        args.out.write_text(json.dumps(planned, indent=1) + "\n")
        count = len(planned["shards"])
        lines = [f"Predicted job seconds ({job_budget}s budget):"]
        if deferred:
            lines.insert(
                0,
                f"{len(deferred)} selected test files deferred past the {cap}-shard"
                " cap; main and the nightly run cover them.",
            )
        for group, shard in enumerate(planned["shards"], 1):
            lines.append(f"- shard {group}: {shard['hosted_seconds']:.1f}s")
        print("\n".join(lines))
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a", encoding="utf-8") as handle:
                handle.write("\n".join(lines) + "\n")
        if output := os.environ.get("GITHUB_OUTPUT"):
            groups = list(range(1, count + 1))
            with open(output, "a", encoding="utf-8") as handle:
                handle.write(f"count={count}\ngroups={json.dumps(groups)}\n")
                handle.write(f"compatibility_group={planned['compatibility_group']}\n")
        return 0
    serial = sorted(SERIAL_FILES.intersection(files))
    regular = [path for path in files if path not in SERIAL_FILES]
    plan: dict = {"shards": [], "split_files": []}
    lines = [f"Predicted serial seconds per shard (durations: {args.durations}):"]
    ratio = 1.0
    if regular:
        plan = plan_shards(regular, durations, args.shards, root)
        peak, mean = spread(plan)
        ratio = peak / mean
        for index, shard in enumerate(plan["shards"], start=1):
            lines.append(
                f"- shard {index}: {shard['seconds']:.1f}s, {len(shard['files'])} files,"
                f" {len(shard['deselect'])} deselected nodes"
            )
        lines.append(
            f"- max {peak:.1f}s / mean {mean:.1f}s = {ratio:.3f}"
            f" (limit {args.max_ratio}); split files: {len(plan['split_files'])}"
        )
    if serial:
        weights, _ = file_weights(serial, durations, root)
        plan["shards"].append(
            {
                "files": serial,
                "deselect": [],
                "seconds": round(sum(weights.values()), 3),
                "serial": True,
            }
        )
        lines.append(
            f"- group {len(plan['shards'])} runs serially: {', '.join(serial)}"
        )
    plan["durations"] = str(args.durations)
    plan["predicted_max_over_mean"] = round(ratio, 4)
    args.out.write_text(json.dumps(plan, indent=1) + "\n")
    print("\n".join(lines))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    if ratio > args.max_ratio:
        print(f"::error::predicted shard imbalance {ratio:.3f} > {args.max_ratio}")
        return 1
    return 0


def command_shard_needs(args: argparse.Namespace) -> int:
    """Write the toolchain needs of one planned shard to ``GITHUB_OUTPUT``.

    A plan without the ``go`` flag (an older planner) needs Go everywhere.
    """
    plan = json.loads(args.plan.read_text())
    if not 1 <= args.group <= len(plan["shards"]):
        raise ValueError("group must be between one and the planned shard count")
    shard = plan["shards"][args.group - 1]
    go = shard.get("go", True)
    files = shard.get("files", [])
    nats = "backend/tests/sync/test_jetstream_rollout.py" in files
    subscription_cli = "backend/tests/services/test_subscription_handback.py" in files
    line = f"go={'true' if go else 'false'}\n"
    line += f"nats={'true' if nats else 'false'}\n"
    line += f"subscription_cli={'true' if subscription_cli else 'false'}\n"
    print(line, end="")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(line)
    return 0


def available_cpus() -> int:
    """Return the CPUs this process may run on (affinity, not the host total)."""
    affinity = getattr(os, "sched_getaffinity", None)
    if affinity is not None:
        return max(len(affinity(0)), 1)
    return os.cpu_count() or 1


def command_run(args: argparse.Namespace, root: Path) -> int:
    """Run one planned shard, retaining pytest's exit status."""
    plan = json.loads(args.plan.read_text())
    if not 1 <= args.group <= len(plan["shards"]):
        raise ValueError("group must be between one and the planned shard count")
    shard = plan["shards"][args.group - 1]
    options = args.pytest_args
    if options[:1] == ["--"]:
        options = options[1:]
    env = dict(os.environ)
    if shard.get("serial"):
        workers = 1
    elif args.workers == "auto":
        workers = available_cpus()
    else:
        workers = int(args.workers)
    if workers > 1:
        from ci_postgres import clone_worker_databases

        clone_worker_databases(workers)
        env["PRELOOP_CI_WORKER_DATABASES"] = "1"
        options = ["-n", str(workers), "--dist", "worksteal", *options]
    print(
        f"Shard {args.group}/{len(plan['shards'])}: {len(shard['files'])} files,"
        f" {workers} workers,"
        f" predicted {shard['seconds']:.0f}s serial",
        flush=True,
    )
    if shard.get("nodes"):
        env["PRELOOP_CI_PARTITION"] = json.dumps(
            {"plan": str(args.plan.resolve()), "group": args.group}
        )
        env["PYTHONPATH"] = os.pathsep.join(
            [str(Path(__file__).resolve().parent), env.get("PYTHONPATH", "")]
        )
        options = ["-p", "ci_backend_partition", *options]
    deselect = [
        arg for node in shard.get("deselect", []) for arg in ("--deselect", node)
    ]
    return subprocess.run(
        [sys.executable, "-m", "pytest", *shard["files"], *deselect, *options],
        cwd=root,
        env=env,
    ).returncode


def main() -> int:
    """Dispatch ``plan`` or ``run``."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    planner = sub.add_parser("plan", help="write a balanced shard plan")
    size = planner.add_mutually_exclusive_group(required=True)
    size.add_argument("--shards", type=int)
    size.add_argument(
        "--budget", action="store_true", help=f"size jobs to {JOB_BUDGET} seconds"
    )
    planner.add_argument("--durations", type=Path, required=True)
    planner.add_argument("--out", type=Path, required=True)
    planner.add_argument("--max-ratio", type=float, default=DEFAULT_MAX_RATIO)
    planner.add_argument(
        "--selection",
        type=Path,
        help="ci-selection.json receipt; plan only its candidate_tests",
    )
    needs = sub.add_parser(
        "shard-needs", help="print GITHUB_OUTPUT lines for one planned shard"
    )
    needs.add_argument("--plan", type=Path, required=True)
    needs.add_argument("--group", type=int, required=True)
    runner = sub.add_parser("run", help="run one planned shard")
    runner.add_argument("--plan", type=Path, required=True)
    runner.add_argument("--group", type=int, required=True)
    runner.add_argument("--workers", default="1", help="worker count or 'auto'")
    runner.add_argument("pytest_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if args.command == "plan":
        return command_plan(args, root)
    if args.command == "shard-needs":
        return command_shard_needs(args)
    return command_run(args, root)


if __name__ == "__main__":
    raise SystemExit(main())
