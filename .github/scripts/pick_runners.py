"""Allocate one batch of CI jobs from a shared, read-only capacity snapshot."""

import json
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen

HOSTED = "ubuntu-24.04"
COMMON = "preloop-ci"
PRIVATE = ["self-hosted", COMMON]
LOCAL_POOLS = ("preloop-ci-pool-dip", "preloop-ci-pool-local")
HOSTED_MAX = 20
MAX_RUNS = 16
ACTIVE = {"queued", "waiting", "pending", "requested", "in_progress"}


def routes(
    batch: dict[str, int],
    hosted_free: int,
    *,
    private: bool,
    local_free: dict[str, int] | None = None,
) -> dict[str, list[str | list[str]]]:
    """Spend hosted and fixed slots once per batch, then use the shared queue."""
    local_free = local_free or {}
    local_slots = iter(
        [*PRIVATE, label]
        for label in LOCAL_POOLS
        for _ in range(local_free.get(label, 0))
    )
    result: dict[str, list[str | list[str]]] = {}
    for name, count in batch.items():
        result[name] = []
        for _ in range(count):
            picked: str | list[str]
            if hosted_free > 0 or not private:
                picked = HOSTED
            else:
                picked = next(local_slots, PRIVATE)
            result[name].append(picked)
            hosted_free -= 1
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
    """Estimate active hosted load from bounded REST reads."""

    def scan_run(run_id: int) -> dict | None:
        try:
            return get(f"runs/{run_id}/jobs?per_page=100&filter=latest", token)
        except (OSError, ValueError):
            return None

    ids: set[int] = set()
    truncated = False
    for status in ("in_progress", "queued"):
        page = get(f"runs?status={status}&per_page={MAX_RUNS}", token)
        ids.update(run["id"] for run in page["workflow_runs"])
        truncated |= page["total_count"] > len(page["workflow_runs"])
    hosted = 0
    local_queued: Counter[str] = Counter()
    with ThreadPoolExecutor(max_workers=8) as executor:
        for page in executor.map(scan_run, sorted(ids, reverse=True)[:MAX_RUNS]):
            if page is None:
                truncated = True
                continue
            jobs = page["jobs"]
            truncated |= page["total_count"] > len(jobs)
            for job in jobs:
                labels = job["labels"]
                status = job["status"]
                if (
                    status in ACTIVE
                    and labels
                    and all(
                        label.startswith(("ubuntu-", "windows-", "macos-"))
                        for label in labels
                    )
                ):
                    hosted += 1
                if status in ACTIVE - {"in_progress"} and COMMON in labels:
                    local_queued.update(pool for pool in LOCAL_POOLS if pool in labels)
    return hosted, local_queued, truncated or len(ids) > MAX_RUNS


def idle_local(token: str, queued: Counter[str]) -> dict[str, int]:
    """Count eligible online, idle runners, then deduct visible local demand."""
    seen: set[int] = set()
    idle: Counter[str] = Counter()
    for page in range(1, 11):
        data = get(f"runners?per_page=100&page={page}", token)
        runners = data["runners"]
        for runner in runners:
            if runner["id"] in seen:
                continue
            seen.add(runner["id"])
            labels = {label["name"] for label in runner["labels"]}
            if (
                not set(PRIVATE) <= labels
                or runner["status"] != "online"
                or runner["busy"]
            ):
                continue
            # Each eligible runner contributes one slot, even if it carries
            # both fixed pool labels.
            pool = next((name for name in LOCAL_POOLS if name in labels), None)
            if pool:
                idle[pool] += 1
        if len(runners) < 100:
            if data["total_count"] > len(seen):
                raise ValueError("Incomplete runner snapshot")
            return dict(idle - queued)
    raise ValueError("Incomplete runner snapshot")


def main() -> None:
    """Write JSON runner arrays for the next workflow batch."""
    batch: dict[str, int] = json.loads(os.environ["CI_BATCH"])
    limit = os.environ.get("CI_HOSTED_MAX", "")
    cap = int(limit) if limit.isascii() and limit.isdecimal() and len(limit) <= 4 else 0
    cap = cap or HOSTED_MAX
    trusted = os.environ.get("TRUSTED_SOURCE") == "true"
    private = False
    free = cap
    queued: Counter[str] = Counter()
    local_free: dict[str, int] = {}
    if trusted and any(batch.values()):
        try:
            hosted, queued, truncated = queue_estimate(os.environ["GH_TOKEN"])
            private = True
            free = max(0, cap - hosted)
            print(f"Hosted demand: {hosted}/{cap}. Partial sample: {truncated}.")
        except (OSError, ValueError, KeyError, TypeError):
            print(
                "::warning::Hosted demand unavailable; using the configured allowance."
            )
    if trusted and free < sum(batch.values()):
        try:
            token = os.environ.get("CI_RUNNER_READ_TOKEN") or os.environ["GH_TOKEN"]
            local_free = idle_local(token, queued)
            private = True
            print(f"Available fixed runner slots: {local_free}")
        except (OSError, ValueError, KeyError, TypeError):
            fallback = "the shared queue" if private else "hosted runners"
            print(f"::warning::Runner inventory unavailable; overflow uses {fallback}.")
    selected = routes(batch, free, private=private, local_free=local_free)
    overflow = any(route == PRIVATE for group in selected.values() for route in group)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"routes={json.dumps(selected, separators=(',', ':'))}\n")
        output.write(f"overflow={str(overflow).lower()}\n")
        private_backend = any(route != HOSTED for route in selected.get("backend", []))
        output.write(f"private_backend={str(private_backend).lower()}\n")
    print(f"CI routes: {json.dumps(selected)}")
    if overflow:
        print(
            "::notice::Generic private queue requested; available to the shared autoscaler."
        )


if __name__ == "__main__":
    main()
