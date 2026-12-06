"""Allocate one batch of CI jobs from a shared, read-only capacity snapshot."""

import json
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen

HOSTED = "ubuntu-24.04"
COMMON = "preloop-ci"
POOLS = tuple(f"{COMMON}-pool-{pool}" for pool in ("aws", "dip", "local", "asg"))
PRIVATE = ["self-hosted", COMMON]
HOSTED_MAX = 20
MAX_RUNS = 16
WAITING = {"queued", "waiting", "pending", "requested"}


def routes(
    batch: dict[str, int],
    hosted_free: int,
    idle: Counter[str],
    *,
    private: bool,
) -> dict[str, list[str | list[str]]]:
    """Assign each job in order, spending observed capacity once per batch."""
    idle = idle.copy()
    result: dict[str, list[str | list[str]]] = {}
    for name, count in batch.items():
        result[name] = []
        for _ in range(count):
            if hosted_free > 0 or not private:
                picked: str | list[str] = HOSTED
                hosted_free -= 1
            else:
                pool = next((pool for pool in POOLS if idle[pool] > 0), None)
                picked = [*PRIVATE, pool] if pool else PRIVATE
                if pool:
                    idle[pool] -= 1
            result[name].append(picked)
    return result


def get(path: str, token: str) -> dict:
    """Read a single GitHub API page using the supplied credential."""
    base = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    repo = os.environ["GITHUB_REPOSITORY"]
    request = Request(
        f"{base}/repos/{repo}/actions/{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        },
    )
    with urlopen(request, timeout=8) as response:
        return json.load(response)


def queue_estimate(token: str) -> tuple[int, Counter[str], bool]:
    """Estimate active hosted load and private queues from bounded REST reads."""

    def scan_run(run_id: int) -> dict:
        return get(f"runs/{run_id}/jobs?per_page=100&filter=latest", token)

    ids: set[int] = set()
    truncated = False
    for status in ("in_progress", "queued"):
        page = get(f"runs?status={status}&per_page={MAX_RUNS}", token)
        ids.update(run["id"] for run in page["workflow_runs"])
        truncated |= page["total_count"] > len(page["workflow_runs"])
    hosted = 0
    waiting: Counter[str] = Counter()
    with ThreadPoolExecutor(max_workers=8) as executor:
        for page in executor.map(scan_run, sorted(ids, reverse=True)[:MAX_RUNS]):
            jobs = page["jobs"]
            truncated |= page["total_count"] > len(jobs)
            for job in jobs:
                labels = job["labels"]
                status = job["status"]
                if (
                    status in WAITING | {"in_progress"}
                    and labels
                    and all(
                        label.startswith(("ubuntu-", "windows-", "macos-"))
                        for label in labels
                    )
                ):
                    hosted += 1
                if status in WAITING and COMMON in labels:
                    pool = next((pool for pool in POOLS if pool in labels), COMMON)
                    waiting[pool] += 1
    return hosted, waiting, truncated or len(ids) > MAX_RUNS


def idle_capacity(runners: list[dict], waiting: Counter[str]) -> Counter[str]:
    """Count eligible idle slots after accounting for existing private queues."""
    idle: Counter[str] = Counter()
    for runner in runners:
        labels = {label["name"].lower() for label in runner["labels"]}
        pools = labels.intersection(POOLS)
        if (
            runner["status"] == "online"
            and runner["busy"] is False
            and set(PRIVATE) <= labels
            and "gce-tests-only" not in labels
            and len(pools) == 1
        ):
            idle[pools.pop()] += 1
    generic = waiting[COMMON]
    for pool in POOLS:
        idle[pool] = max(0, idle[pool] - waiting[pool])
        used = min(idle[pool], generic)
        idle[pool] -= used
        generic -= used
    return idle


def main() -> None:
    """Write JSON runner arrays for the next workflow batch."""
    batch: dict[str, int] = json.loads(os.environ["CI_BATCH"])
    limit = os.environ.get("CI_HOSTED_MAX", "")
    cap = int(limit) if limit.isascii() and limit.isdecimal() and len(limit) <= 4 else 0
    cap = cap or HOSTED_MAX
    inventory_token = os.environ.get("RUNNER_READ_TOKEN")
    private = False
    free = cap
    idle: Counter[str] = Counter()
    if (
        any(batch.values())
        and os.environ.get("TRUSTED_SOURCE") == "true"
        and inventory_token
    ):
        try:
            inventory = get("runners?per_page=100", inventory_token)
            runners = inventory["runners"]
            hosted, waiting, truncated = queue_estimate(os.environ["GH_TOKEN"])
            private = True
            free = 0 if truncated else max(0, cap - hosted)
            idle = idle_capacity(runners, waiting)
            print(f"Hosted demand: {hosted}/{cap}. Partial sample: {truncated}.")
            print(f"Observed idle private capacity: {dict(idle)}.")
        except (OSError, ValueError, KeyError, TypeError):
            private = False
            print("::warning::Runner capacity snapshot unavailable; using hosted.")
    selected = routes(batch, free, idle, private=private)
    overflow = any(route == PRIVATE for group in selected.values() for route in group)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"routes={json.dumps(selected, separators=(',', ':'))}\n")
        output.write(f"overflow={str(overflow).lower()}\n")
        private_backend = any(route != HOSTED for route in selected.get("backend", []))
        output.write(f"private_backend={str(private_backend).lower()}\n")
    print(f"CI routes: {json.dumps(selected)}")
    if overflow:
        print("::notice::Generic private queue requested; eligible for ASG scale-out.")


if __name__ == "__main__":
    main()
