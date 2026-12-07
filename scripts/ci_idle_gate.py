#!/usr/bin/env python3
"""Decide whether the nightly full CI run may start now.

``nightly-idle.yml`` runs this every 30 minutes between 00:00 and 06:30 UTC.
The nightly run (``ci.yml`` with ``tier=nightly``: the whole backend suite,
240 s fuzzing, the CLI vulnerability scan, cross-OS parity, Windows CLI and
security tests, the Claude SDK end-to-end and full CodeQL/gitleaks/zizmor) starts only when the CI fleet is
idle, so it never queues pull request work behind it:

1. No other workflow run in the repository is queued or in progress (this
   gate's own workflow and the control workflows do not count).
2. No self-hosted ``preloop-ci`` runner in the organisation is busy (covers
   other repositories sharing the pool). Without a runner-read token this
   check is skipped with a warning.
3. No nightly run was dispatched today (UTC) and none already passed for the
   current ``main`` commit.
4. Deadline: at the last slot of the window the run starts even if the fleet
   is busy, so a busy night cannot starve it.

Writes ``run=true|false`` and ``reason=...`` to ``GITHUB_OUTPUT``.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import sys
from typing import Any, Callable
from urllib.parse import urlencode
from urllib.request import Request, urlopen

# Workflows whose runs never make the fleet busy.
CONTROL_WORKFLOWS = {
    ".github/workflows/nightly-idle.yml",
    ".github/workflows/ci-follow-up.yml",
    ".github/workflows/cancel-closed-pr-runs.yml",
    ".github/workflows/ci-full-label.yml",
    ".github/workflows/preloop-ci-route-request.yml",
}
RUNNER_LABEL = "preloop-ci"
NIGHTLY_ACTOR = "github-actions[bot]"
# The last cron slot is 06:30 UTC; from then on the run starts regardless.
DEADLINE = (6, 30)

Fetch = Callable[[str], dict[str, Any]]


def github(token: str) -> Fetch:
    """Return a bounded JSON GET for api.github.com paths."""

    def fetch(path: str) -> dict[str, Any]:
        request = Request(
            f"https://api.github.com/{path}",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urlopen(request, timeout=15) as response:
            data = json.load(response)
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        return data

    return fetch


def active_runs(fetch: Fetch, repo: str) -> list[dict[str, Any]]:
    """Return queued or running workflow runs other than control workflows."""
    active: list[dict[str, Any]] = []
    for status in ("queued", "in_progress", "waiting", "pending", "requested"):
        query = urlencode({"status": status, "per_page": 100})
        runs = fetch(f"repos/{repo}/actions/runs?{query}").get("workflow_runs", [])
        active += [r for r in runs if r.get("path") not in CONTROL_WORKFLOWS]
    return active


def busy_runners(fetch: Fetch, org: str) -> int:
    """Count busy self-hosted runners that carry the shared CI label."""
    busy = 0
    page = 1
    while True:
        query = urlencode({"per_page": 100, "page": page})
        data = fetch(f"orgs/{org}/actions/runners?{query}")
        runners = data.get("runners", [])
        for runner in runners:
            labels = {label.get("name") for label in runner.get("labels", [])}
            if runner.get("busy") and RUNNER_LABEL in labels:
                busy += 1
        if len(runners) < 100:
            return busy
        page += 1


def nightly_runs(fetch: Fetch, repo: str) -> list[dict[str, Any]]:
    """Return recent ci.yml runs dispatched on main by this gate."""
    query = urlencode({"event": "workflow_dispatch", "branch": "main", "per_page": 30})
    runs = fetch(f"repos/{repo}/actions/workflows/ci.yml/runs?{query}").get(
        "workflow_runs", []
    )
    return [
        r
        for r in runs
        if (r.get("triggering_actor") or r.get("actor") or {}).get("login")
        == NIGHTLY_ACTOR
    ]


def decide(
    fetch: Fetch,
    repo: str,
    main_sha: str,
    now: datetime,
    *,
    runner_fetch: Fetch | None = None,
    force: bool = False,
) -> tuple[bool, str]:
    """Return whether to dispatch the nightly run, and why.

    Args:
        fetch: Repository-scoped API reader (workflow token).
        repo: ``owner/name``.
        main_sha: Current ``main`` commit.
        now: Current UTC time.
        runner_fetch: Organisation runner reader, or ``None`` when no token
            can read runners.
        force: A manual dispatch skips the idle and deadline checks but not
            the dedupe.

    Returns:
        ``(run, reason)``.
    """
    today = now.strftime("%Y-%m-%d")
    for run in nightly_runs(fetch, repo):
        if str(run.get("created_at", "")).startswith(today):
            return False, f"nightly already dispatched today: {run.get('html_url')}"
        if run.get("head_sha") == main_sha and run.get("conclusion") == "success":
            return False, f"nightly already passed for {main_sha}"
    if force:
        return True, "manual dispatch"
    if (now.hour, now.minute) >= DEADLINE:
        return True, "deadline reached; running even if the fleet is busy"
    active = active_runs(fetch, repo)
    if active:
        names = sorted({str(r.get("name")) for r in active})
        return False, f"{len(active)} workflow runs active ({', '.join(names)})"
    if runner_fetch is None:
        print("::warning::No runner-read token; skipping the self-hosted pool check.")
    else:
        busy = busy_runners(runner_fetch, repo.split("/", 1)[0])
        if busy:
            return False, f"{busy} self-hosted {RUNNER_LABEL} runners busy"
    return True, "fleet idle"


def main() -> int:
    """Write the decision to ``GITHUB_OUTPUT``."""
    repo = os.environ["GITHUB_REPOSITORY"]
    runner_token = os.environ.get("CI_RUNNER_READ_TOKEN", "")
    try:
        run, reason = decide(
            github(os.environ["GH_TOKEN"]),
            repo,
            os.environ["MAIN_SHA"],
            datetime.now(timezone.utc),
            runner_fetch=github(runner_token) if runner_token else None,
            force=os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch",
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # Never start heavy work on a guess; the next slot asks again.
        run, reason = False, f"idle check unavailable: {type(exc).__name__}"
    print(f"run={str(run).lower()}: {reason}")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"run={str(run).lower()}\nreason={reason}\n")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"Nightly gate: **{'run' if run else 'wait'}** ({reason})\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
