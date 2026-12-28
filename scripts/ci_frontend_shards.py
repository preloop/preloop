"""Generate the frontend browser matrix from session timings in seconds."""

import argparse
import json
import math
import os
from pathlib import Path
import statistics

from run_backend_shard import _lpt

JOB_BUDGET = 300
WORKERS = 2
SETUP_SECONDS = 45
UNMEASURED_SECONDS = 2.0
MAX_SESSIONS_PER_SHARD = 128
#: The route sweep takes as long as every other CSP spec together, so it has a
#: job of its own.
CSP_SWEEP = "tests/csp/csp-sweep.spec.ts"


def plan(files: list[str], durations: dict[str, float]) -> list[dict]:
    """Include every browser file once, with time reserved for job setup."""
    if not files:
        raise ValueError("Frontend planning requires browser files")
    durations = {file: durations[file] for file in files if file in durations}
    if any(not math.isfinite(value) or value <= 0 for value in durations.values()):
        raise ValueError("Frontend session durations must be positive finite seconds")
    fallback = (
        statistics.median(durations.values()) if durations else UNMEASURED_SECONDS
    )
    weights = {file: durations.get(file, fallback) for file in files}
    largest = max(weights.values())
    if largest + SETUP_SECONDS > JOB_BUDGET:
        raise ValueError("A browser test file exceeds the five-minute job budget")
    # List scheduling on two pages costs at most the average load plus half
    # the longest session. Count all sessions, including new files.
    # Bound how many pages one browser process serves even when historical
    # durations underestimate session startup under shared-runner load.
    minimum = math.ceil(len(files) / MAX_SESSIONS_PER_SHARD)
    for count in range(minimum, min(len(files), 255) + 1):
        groups = _lpt(list(weights.items()), count)
        predictions = []
        for group in groups:
            samples = [weights[file] for file in group]
            peak = max(samples)
            predicted = min(sum(samples), (sum(samples) + peak) / WORKERS)
            predictions.append(predicted + SETUP_SECONDS)
        if (
            max(predictions) <= JOB_BUDGET
            and max(map(len, groups)) <= MAX_SESSIONS_PER_SHARD
        ):
            return [
                {
                    "kind": "browser",
                    "group": index,
                    "name": f"Frontend Tests (Browser {index}/{count})",
                    "files": sorted(group),
                    "seconds": round(predicted, 2),
                }
                for index, (group, predicted) in enumerate(
                    zip(groups, predictions, strict=True), 1
                )
            ]
    raise ValueError("Frontend matrix exceeds GitHub's 256 job limit")


def csp_groups(files: list[str]) -> list[dict]:
    """Split the CSP specs in two jobs, with every spec in exactly one.

    Args:
        files: All CSP spec files, relative to ``frontend``.

    Returns:
        The route sweep alone, then all other specs.

    Raises:
        ValueError: The route sweep or every other spec is missing.
    """
    others = sorted(set(files) - {CSP_SWEEP})
    if CSP_SWEEP not in files or not others:
        raise ValueError("The CSP plan needs the route sweep and the other specs")
    return [
        {
            "kind": "csp",
            "group": index,
            "name": f"Frontend Tests (CSP {index}/2)",
            "files": group,
        }
        for index, group in enumerate(([CSP_SWEEP], others), 1)
    ]


def main() -> None:
    """Write the checks, browser and CSP groups for the workflow matrix."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["plan"])
    parser.add_argument(
        "--durations",
        type=Path,
        default=Path(".github/frontend-browser-durations.json"),
    )
    args = parser.parse_args()
    root = Path("frontend")
    files = sorted(
        path.relative_to(root).as_posix()
        for path in (root / "src").rglob("*")
        if path.name.endswith((".test.ts", ".test.js"))
        and not any(part.startswith(".") for part in path.relative_to(root).parts)
    )
    groups = plan(files, json.loads(args.durations.read_text()))
    for group in groups:
        print(f"{group['name']}: {len(group['files'])} files, {group['seconds']}s")
    groups.insert(0, {"kind": "checks", "name": "Frontend Tests"})
    groups += csp_groups(
        [
            path.relative_to(root).as_posix()
            for path in (root / "tests/csp").rglob("*.spec.ts")
        ]
    )
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a") as handle:
            handle.write(f"groups={json.dumps(groups)}\n")
            handle.write(f"count={len(groups)}\n")


if __name__ == "__main__":
    main()
