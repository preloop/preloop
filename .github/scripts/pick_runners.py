"""Allocate one batch of CI jobs from a shared, read-only capacity snapshot."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen

HOSTED = "ubuntu-24.04"
PRIVATE = ["self-hosted", "preloop-ci"]
MAX_RUN_SLOTS = 80
HOSTED_MAX = 20
MAX_RUNS = 16
ACTIVE = {"queued", "waiting", "pending", "requested", "in_progress"}


def private_route(slots: str, run_number: str) -> list[str]:
    """Name the run in its private label so runners can finish it first.

    Registrations offer every slot unless they are told to prefer some runs, so
    the extra label never decides whether a job can run, only where. Consecutive
    runs get different slots. Without a valid slot count the label is left out.
    """
    if not (slots.isascii() and slots.isdecimal() and len(slots) <= 2):
        return PRIVATE
    if not (run_number.isascii() and run_number.isdecimal()):
        return PRIVATE
    if not 1 <= int(slots) <= MAX_RUN_SLOTS:
        return PRIVATE
    return [*PRIVATE, f"ci-slot-{int(run_number) % int(slots):02d}"]


def routes(
    batch: dict[str, int],
    hosted_free: int,
    *,
    private: bool,
    private_labels: list[str] = PRIVATE,
) -> dict[str, list[str | list[str]]]:
    """Use one interchangeable private queue so a lost pool cannot strand jobs."""
    result: dict[str, list[str | list[str]]] = {}
    for name, count in batch.items():
        result[name] = []
        for _ in range(count):
            picked: str | list[str]
            if hosted_free > 0 or not private:
                picked = HOSTED
            else:
                picked = private_labels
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


def queue_estimate(token: str) -> tuple[int, bool]:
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
    return hosted, truncated or len(ids) > MAX_RUNS


def main() -> None:
    """Write JSON runner arrays for the next workflow batch."""
    batch: dict[str, int] = json.loads(os.environ["CI_BATCH"])
    limit = os.environ.get("CI_HOSTED_MAX", "")
    cap = int(limit) if limit.isascii() and limit.isdecimal() and len(limit) <= 4 else 0
    cap = cap or HOSTED_MAX
    trusted = os.environ.get("TRUSTED_SOURCE") == "true"
    private = False
    free = cap
    if trusted and any(batch.values()):
        try:
            hosted, truncated = queue_estimate(os.environ["GH_TOKEN"])
            private = True
            free = max(0, cap - hosted)
            print(f"Hosted demand: {hosted}/{cap}. Partial sample: {truncated}.")
        except (OSError, ValueError, KeyError, TypeError):
            print(
                "::warning::Hosted demand unavailable; using the configured allowance."
            )
    labels = private_route(
        os.environ.get("CI_RUN_SLOTS", ""), os.environ.get("GITHUB_RUN_NUMBER", "")
    )
    selected = routes(batch, free, private=private, private_labels=labels)
    overflow = any(route != HOSTED for group in selected.values() for route in group)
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
