"""Trusted CI control operations; never import or execute candidate code."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile


DOWNLOAD_TIMEOUT = 45.0


class GitHub:
    """Use bounded authenticated requests without exposing credentials."""

    def __init__(self, repository: str) -> None:
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
            raise ValueError("Invalid repository")
        self.repository = repository

    def request(
        self, path: str, data: dict[str, Any] | None = None, *, method: str = "GET"
    ) -> Any:
        """Read or mutate a repository resource using structured input."""
        if path == "graphql" or shutil.which("gh") is None:
            return self._http(path, data, method)
        args = ["gh", "api", f"repos/{self.repository}/{path}", "--method", method]
        if data is not None:
            args += ["--input", "-"]
        result = subprocess.run(
            args,
            input=json.dumps(data) if data is not None else None,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        if result.returncode:
            status = re.search(r"HTTP (\d{3})", result.stderr)
            code = status.group(1) if status else f"exit {result.returncode}"
            if code in {"502", "503", "504"}:
                raise RuntimeError(
                    f"GitHub API unavailable: {method} {path} returned HTTP {code}"
                )
            raise RuntimeError(f"GitHub {method} {path} failed ({code})")
        return json.loads(result.stdout) if result.stdout.strip() else None

    def _http(self, path: str, data: dict[str, Any] | None, method: str) -> Any:
        """Make the same request over HTTPS on a runner without the gh CLI.

        Args:
            path: Path below ``repos/<repository>/``.
            data: JSON body, if any.
            method: HTTP method.

        Returns:
            The decoded JSON response, or None for an empty body.

        Raises:
            RuntimeError: The request failed; the message carries the status.
        """
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN", "")
        base = os.environ.get("GITHUB_API_URL", "https://api.github.com")
        request = urllib.request.Request(
            os.environ.get("GITHUB_GRAPHQL_URL", f"{base}/graphql")
            if path == "graphql"
            else f"{base}/repos/{self.repository}/{path}",
            data=json.dumps(data).encode() if data is not None else None,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                body = response.read().decode()
        except urllib.error.HTTPError as exc:
            if exc.code in {502, 503, 504}:
                raise RuntimeError(
                    f"GitHub API unavailable: {method} {path} returned HTTP {exc.code}"
                ) from exc
            raise RuntimeError(f"GitHub {method} {path} failed ({exc.code})") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise RuntimeError(f"GitHub {method} {path} failed ({exc})") from exc
        return json.loads(body) if body.strip() else None

    def pages(self, path: str, key: str = "") -> list[dict[str, Any]]:
        """Read every page, failing closed at the explicit bound."""
        rows: list[dict[str, Any]] = []
        join = "&" if "?" in path else "?"
        for page in range(1, 101):
            response = self.request(f"{path}{join}per_page=100&page={page}")
            batch = response[key] if key else response
            rows.extend(batch)
            if len(batch) < 100:
                return rows
        raise RuntimeError("Pagination bound exceeded")


def approved_head(pr: dict[str, Any], reviews: list[dict[str, Any]]) -> bool:
    """Require a current-head approval and no outstanding change request."""
    latest: dict[str, dict[str, Any]] = {}
    for review in sorted(reviews, key=lambda r: r["id"]):
        if review["state"] in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            latest[review["user"]["login"]] = review
    return not any(r["state"] == "CHANGES_REQUESTED" for r in latest.values()) and any(
        r["state"] == "APPROVED"
        and r["commit_id"] == pr["head"]["sha"]
        and r["user"]["login"] != pr["user"]["login"]
        for r in latest.values()
    )


def read_selection(api: GitHub, run_id: int) -> dict[str, Any] | None:
    """Read bounded JSON evidence; never extract or execute artifact content."""
    artifacts = api.pages(f"actions/runs/{run_id}/artifacts", "artifacts")
    matches = [a for a in artifacts if a["name"] == "ci-selection" and not a["expired"]]
    if len(matches) != 1:
        return None
    limit = 4 * 1024 * 1024
    # Stream with a hard bound: the artifact comes from the candidate's own
    # job, so never buffer more than the limit before rejecting it.
    with subprocess.Popen(
        [
            "gh",
            "api",
            f"repos/{api.repository}/actions/artifacts/{matches[0]['id']}/zip",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as proc:
        assert proc.stdout is not None
        # The wall-clock bound covers the read itself: a stalled download is
        # killed mid-read, which ends the read with a short or empty payload.
        timer = threading.Timer(DOWNLOAD_TIMEOUT, proc.kill)
        timer.start()
        try:
            payload = proc.stdout.read(limit + 1)
        finally:
            timer.cancel()
        if len(payload) > limit:
            proc.kill()
            return None
        try:
            code = proc.wait(timeout=DOWNLOAD_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            return None
    if code:
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            entry = archive.getinfo("ci-selection.json")
            if entry.file_size > 2 * 1024 * 1024:
                return None
            with archive.open(entry) as handle:
                raw = handle.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            return None
        selection = json.loads(raw)
    except (zipfile.BadZipFile, KeyError, ValueError):
        # Malformed evidence fails closed: no rerun is requested.
        return None
    return selection if isinstance(selection, dict) else None


def opt_in_problem(api: GitHub, number: int) -> str:
    """Check the latest label event and the actor's current repository access."""
    events = [
        e
        for e in api.pages(f"issues/{number}/events")
        if e["event"] in {"labeled", "unlabeled"}
        and e["label"]["name"].lower() == "ci:automerge"
    ]
    latest = max(events, key=lambda event: event["id"], default={})
    actor = (latest.get("actor") or {}).get("login")
    if latest.get("event") != "labeled" or not actor:
        return "missing active opt-in event"
    permission = api.request(
        f"collaborators/{urllib.parse.quote(actor, safe='')}/permission"
    )
    if permission.get("permission") not in {"write", "maintain", "admin"}:
        return "opt-in requires repository write access"
    return ""


def eligible_opt_in(api: GitHub, pr: dict[str, Any]) -> bool:
    """Share branch, trust and hold requirements across both control paths."""
    labels = {item["name"].lower() for item in pr.get("labels", [])}
    return (
        "ci:automerge" in labels
        and pr["state"] == "open"
        and not pr["draft"]
        and pr["base"]["ref"] == "main"
        and (pr["head"]["repo"] or {}).get("full_name") == api.repository
        and not any(
            re.search(r"hold|do[ _/-]*n(?:o|')?t[ _/-]*merge", label)
            for label in labels
        )
    )


def approve_full(
    api: GitHub, number: int, *, merge: bool = False, expected_head: str | None = None
) -> str:
    """Run the full backend suite for approved dependency and CI changes.

    Other PRs merge on their selected tests. Main and nightly runs cover the
    rest of the suite.
    """
    pr = api.request(f"pulls/{number}")
    if expected_head and pr["head"]["sha"] != expected_head:
        return "head changed during evaluation"
    if pr["state"] != "open" or not pr.get("merge_commit_sha"):
        return "PR is closed or its merge candidate is unavailable"
    if (
        not merge
        and os.environ.get("CI_AUTOMERGE") == "1"
        and eligible_opt_in(api, pr)
        and not opt_in_problem(api, number)
    ):
        return "opted in to merge using existing PR checks"
    if not approved_head(pr, api.pages(f"pulls/{number}/reviews")):
        return "no approval on the current head"
    head, base = pr["head"]["sha"], pr["base"]["sha"]
    runs = api.pages(
        f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={head}",
        "workflow_runs",
    )
    eligible = [
        r
        for r in runs
        if r["head_sha"] == head
        and r["head_repository"]["id"] == pr["head"]["repo"]["id"]
        and r["head_branch"] == pr["head"]["ref"]
        and (
            not r["pull_requests"]
            or any(p["number"] == number for p in r["pull_requests"])
        )
    ]
    if not eligible:
        return "no CI run for this head"
    run = max(eligible, key=lambda r: r["id"])
    if run["status"] != "completed":
        return "waiting for the current PR run"
    if run["conclusion"] != "success":
        return "current CI is not green"
    jobs = api.pages(f"actions/runs/{run['id']}/jobs", "jobs")
    if not any(j["name"] == "CI Fast" and j["conclusion"] == "success" for j in jobs):
        return "fast tier is not green"
    if not any(j["name"] == "CI" and j["conclusion"] == "success" for j in jobs):
        return "current CI is not green"
    # GitHub verifies current mergeability. A newer main does not invalidate
    # successful PR CI for this exact head or trigger additional test runs.
    if merge:
        return merge_if_ready(api, number, head)
    selection = read_selection(api, run["id"])
    if (
        not selection
        or selection.get("head_sha") != head
        or selection.get("base_sha") != base
    ):
        return "no receipt for the current head/base; a fresh PR event or merge queue is required"
    tested = selection.get("tested_sha")
    if not isinstance(tested, str) or not re.fullmatch(r"[0-9a-f]{40}", tested):
        return "invalid tested commit"
    commit = api.request(f"git/commits/{tested}")
    if [p["sha"] for p in commit["parents"]] != [base, head]:
        return "tested candidate does not contain the current head and real base"
    if selection.get("backend_full") is True:
        return "this head/base already passed the full backend suite"
    # A receipt written before this field existed keeps the full validation.
    if selection.get("approval_full", True) is False:
        return "the selected tests are enough; add ci:full to run every test"
    # A failed job retry also increments run_attempt. Approval can only have
    # requested a planner rerun after a green attempt. Stop on any earlier
    # success or uncertain history, including a failed full run after a green.
    for attempt in range(run["run_attempt"] - 1, 0, -1):
        previous = api.request(f"actions/runs/{run['id']}/attempts/{attempt}")
        if (
            not previous
            or previous.get("run_attempt") != attempt
            or previous.get("status") != "completed"
            or previous.get("conclusion") != "failure"
        ):
            return "a prior attempt succeeded or its failure is unconfirmed"
    # Every job already passed on this exact commit; only the backend suite
    # ran a subset. Re-run only the shard planner, which re-runs its
    # dependants (the shards and the aggregate) with the whole inventory.
    planners = [j for j in jobs if j["name"] == "Plan backend shards"]
    if not planners or all(j.get("conclusion") == "skipped" for j in planners):
        return "no backend tests are selected for this change; nothing to re-run"
    if len(planners) != 1 or planners[0].get("conclusion") != "success":
        return "the backend shard plan is not green"
    fresh = api.request(f"pulls/{number}")
    if (
        fresh["state"] != "open"
        or fresh["head"]["sha"] != head
        or fresh["base"]["sha"] != base
        or not approved_head(fresh, api.pages(f"pulls/{number}/reviews"))
    ):
        return "candidate changed before full rerun"
    if (
        os.environ.get("CI_AUTOMERGE") == "1"
        and eligible_opt_in(api, fresh)
        and not opt_in_problem(api, number)
    ):
        return "opted in before full validation"
    latest = api.request(f"actions/runs/{run['id']}")
    if (
        latest["run_attempt"] != run["run_attempt"]
        or latest["status"] != "completed"
        or latest["conclusion"] != "success"
    ):
        return "CI changed before full validation"
    # Reruns retain the PR ref, read-only fork token and PR-scoped caches.
    # Never dispatch default-branch code that checks out an arbitrary PR SHA.
    api.request(f"actions/jobs/{planners[0]['id']}/rerun", {}, method="POST")
    return "requested the full backend suite on the approved PR merge candidate"


def merge_if_ready(api: GitHub, number: int, head: str) -> str:
    """Recheck the opt-in, reviews, threads and status rollup before merging."""
    owner, repo = api.repository.split("/")
    query = """
    query($owner:String!, $repo:String!, $number:Int!, $cursor:String) {
      repository(owner:$owner, name:$repo) {
        pullRequest(number:$number) {
          reviewDecision
          reviewThreads(first:100, after:$cursor) { nodes { isResolved } pageInfo { hasNextPage endCursor } }
          commits(last:1) { nodes { commit { oid statusCheckRollup { state } } } }
        }
      }
    }"""
    cursor = None
    for _ in range(10):
        data = api.request(
            "graphql",
            {
                "query": query,
                "variables": {
                    "owner": owner,
                    "repo": repo,
                    "number": number,
                    "cursor": cursor,
                },
            },
            method="POST",
        )
        if data.get("errors"):
            raise RuntimeError("GitHub could not verify review threads")
        detail = data["data"]["repository"]["pullRequest"]
        threads = detail["reviewThreads"]
        commit = detail["commits"]["nodes"][0]["commit"]
        if detail["reviewDecision"] != "APPROVED" or commit["oid"] != head:
            return "waiting for approval on the current head"
        if any(not t["isResolved"] for t in threads["nodes"]):
            return "waiting for unresolved review threads"
        if (commit["statusCheckRollup"] or {}).get("state") != "SUCCESS":
            return "waiting for all checks to pass"
        if not threads["pageInfo"]["hasNextPage"]:
            break
        cursor = threads["pageInfo"]["endCursor"]
        if not cursor:
            raise RuntimeError("Missing review thread cursor")
    else:
        return "over 1000 review threads; manual merge required"

    problem = opt_in_problem(api, number)
    if problem:
        return problem
    pr = api.request(f"pulls/{number}")
    if (
        not eligible_opt_in(api, pr)
        or pr["head"]["sha"] != head
        or pr["mergeable_state"] != "clean"
        or not approved_head(pr, api.pages(f"pulls/{number}/reviews"))
    ):
        return "not eligible for automatic merge. Check draft, hold labels, branch rules and conflicts."
    try:
        result = api.request(
            f"pulls/{number}/merge",
            {"sha": head, "merge_method": "merge"},
            method="PUT",
        )
    except RuntimeError as exc:
        if str(exc).endswith(("(403)", "(405)", "(409)")):
            return "GitHub refused the merge. Check branch rules, App permissions and the PR head."
        raise
    if not result.get("merged"):
        raise RuntimeError("GitHub declined the merge")
    return "merged approved commit " + head


FAILURES = {"failure", "timed_out", "cancelled"}
SHARD = re.compile(r" \((?:(Browser|CSP) )?(\d+)/(\d+)\)$")
RECOVERY_RUNS = 5


def job_family(name: str) -> str:
    """Remove only shard coordinates, retaining the suite and platform."""
    return SHARD.sub(lambda m: f" ({m[1]})" if m[1] else "", name)


def test_results(log: str) -> dict[str, str]:
    """Accept complete case identifiers, never free-form assertion output."""
    results: dict[str, str] = {}
    for line in log.splitlines():
        line = re.sub(r"^\d{4}-\d\d-\d\dT[\d:.]+Z +", "", line).strip()
        match = re.fullmatch(
            r"(FAILED|PASSED|SKIPPED|ERROR|XFAIL|XPASS) "
            r"([\w./-]+\.(?:py|[jt]sx?)::[\w./:\[\]-]+)(?: - .*)?",
            line,
        )
        if match:
            state, case = match.groups()
            if state == "PASSED" and line != f"PASSED {case}":
                continue
        elif go := re.fullmatch(
            r"--- (FAIL|PASS|SKIP): (Test[\w./-]+)(?: \([\d.]+s\))?", line
        ):
            state, case = go.groups()
        else:
            continue
        if state in {"FAIL", "FAILED", "ERROR"} or results.get(case) in {
            None,
            "PASS",
            "PASSED",
        }:
            results[case] = state
    return results


def failing_tests(log: str) -> list[str]:
    """Return unique failing cases from one job."""
    return sorted(
        case
        for case, state in test_results(log).items()
        if state in {"FAIL", "FAILED", "ERROR"}
    )


def job_log(api: GitHub, job: dict[str, Any]) -> str:
    """Treat unavailable logs as absent evidence."""
    try:
        result = subprocess.run(
            ["gh", "api", f"repos/{api.repository}/actions/jobs/{job['id']}/logs"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=45,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return ""
    return result.stdout if result.returncode == 0 else ""


def failure_keys(job: dict[str, Any], log: str) -> list[str]:
    """A failure belongs to its test, or to the suite and failed step."""
    tests = failing_tests(log)
    if tests:
        return [f"test:{case}" for case in tests]
    family = job_family(job["name"])
    steps = [s["name"] for s in job.get("steps", []) if s["conclusion"] in FAILURES]
    return [f"job:{family}/{step}" for step in steps] or [f"job:{family}"]


def passed_keys(
    api: GitHub, jobs: list[dict[str, Any]], targets: dict[str, str]
) -> set[str]:
    """Require the complete successful matrix and positive case or step evidence."""
    passed: set[str] = set()
    # The selector moves backend files between Fast and the shard plan.
    # Only case identities travel. A job or step still needs its own suite.
    backend = {"Backend Fast", "Backend Tests"}
    families = set(targets.values())
    if families & backend:
        families.update(backend)
    observations: dict[str, list[str]] = {}
    for family in families:
        group = [j for j in jobs if job_family(j["name"]) == family]
        if not group or any(j.get("conclusion") != "success" for j in group):
            continue
        shards = [SHARD.search(j["name"]) for j in group]
        if any(shards) and {(int(m[2]), int(m[3])) for m in shards if m} != {
            (i, len(group)) for i in range(1, len(group) + 1)
        }:
            continue
        cases = set()
        for key, suite in targets.items():
            if key.startswith("test:"):
                if suite == family or {suite, family} <= backend:
                    cases.add(key[5:])
                continue
            if suite != family:
                continue
            if key == f"job:{family}" or (
                key.startswith(f"job:{family}/")
                and all(
                    any(
                        s["name"] == key.removeprefix(f"job:{family}/")
                        and s["conclusion"] == "success"
                        for s in j.get("steps", [])
                    )
                    for j in group
                )
            ):
                passed.add(key)
        if cases:
            # Read each log once for all tracked cases in this suite.
            with ThreadPoolExecutor(max_workers=6) as pool:
                results = list(
                    pool.map(lambda job: test_results(job_log(api, job)), group)
                )
            for case in cases:
                observations.setdefault(case, []).extend(
                    r[case] for r in results if case in r
                )
    for case, states in observations.items():
        if len(states) == 1 and states[0] in {"PASS", "PASSED"}:
            passed.add(f"test:{case}")
    return passed


def run_token(run: dict[str, Any]) -> str:
    """Distinguish attempts without counting reruns as separate passes."""
    return f"{run['id']}.{run['run_attempt']}"


def nightly_issue(
    job: dict[str, Any],
    run: dict[str, Any],
    baseline: str,
    key: str,
    existing: dict[str, Any] | None,
) -> dict[str, str]:
    """Keep the original regression range when a failure recurs."""
    first = re.search(
        r"<!-- first-range:([^>]+) -->", (existing or {}).get("body") or ""
    )
    commit_range = first[1] if first else f"{baseline or 'unknown'}...{run['head_sha']}"
    family = job_family(job["name"])
    return {
        "title": f"Nightly CI: {key.split(':', 1)[1]}"[:250],
        "body": (
            f"<!-- ci-failure:{key} -->\n<!-- ci-suite:{family} -->\n"
            f"<!-- ci-run:{run_token(run)} -->\n<!-- first-range:{commit_range} -->\n"
            f"First failing commit range: `{commit_range}`\n\n"
            f"Latest failing run: {run['html_url']}\n\n"
            "Use `Repairs #<issue number>` in the repair PR body so CI can "
            "verify recovery on main before closing this issue. GitHub closing "
            "keywords close it immediately on merge.\n"
        ),
    }


def merged_repair(api: GitHub, number: int, since: str, before: str) -> bool:
    """Verify an explicit repair reference and its merge into this repository."""
    for event in api.pages(f"issues/{number}/timeline"):
        source = (event.get("source") or {}).get("issue") or {}
        if (
            event["event"] != "cross-referenced"
            or not source.get("pull_request")
            or not source.get("repository_url", "").endswith(f"/repos/{api.repository}")
        ):
            continue
        pr = api.request(f"pulls/{source['number']}")
        if (
            since < (pr.get("merged_at") or "") < before
            and pr["base"]["ref"] == "main"
            and re.search(
                rf"(?i)\brepairs\s+#{number}\b",
                pr.get("body") or "",
            )
        ):
            return True
    return False


def recover(
    api: GitHub,
    issue: dict[str, Any],
    run: dict[str, Any],
    history: list[dict[str, Any]],
) -> None:
    """Extend proof only across adjacent main runs, matching each run attempt."""
    body = issue["body"]
    number = issue["number"]
    previous = re.search(r"<!-- ci-passes:([\d.,]+) -->", body)
    tokens = previous[1].split(",") if previous else []
    streak = [run_token(run)]
    if tokens[:1] == streak:
        return
    for prior, token in zip(history[1:RECOVERY_RUNS], tokens, strict=False):
        if (
            prior.get("conclusion") != "success"
            or run_token(prior) != token
            or prior.get("head_repository", {}).get("full_name") != api.repository
        ):
            break
        streak.append(token)
    reason = f"{RECOVERY_RUNS} consecutive main runs"
    if len(streak) < RECOVERY_RUNS:
        failure = re.search(r"<!-- ci-run:(\d+)\.\d+ -->", body)
        if not failure:
            return
        failed = api.request(f"actions/runs/{failure[1]}")
        if not merged_repair(api, number, failed["created_at"], run["created_at"]):
            proof = f"<!-- ci-passes:{','.join(streak)} -->"
            updated = (
                body.replace(previous[0], proof) if previous else f"{body}\n{proof}"
            )
            if updated != body:
                api.request(f"issues/{number}", {"body": updated}, method="PATCH")
            return
        reason = "a green main run after the linked repair merged"
    api.request(
        f"issues/{number}/comments",
        {
            "body": f"Recovered on {reason}. Verified runs: "
            + ", ".join(r["html_url"] for r in history[: len(streak)])
        },
        method="POST",
    )
    api.request(f"issues/{number}", {"state": "closed"}, method="PATCH")


def follow_up_nightly(api: GitHub, run_id: int) -> str:
    """File only nightly failures. Check existing signatures on main pushes too."""
    run = api.request(f"actions/runs/{run_id}")
    if (
        run["path"] != ".github/workflows/ci.yml"
        or run["event"] not in {"schedule", "workflow_dispatch", "push"}
        or run["head_branch"] != "main"
        or run["status"] != "completed"
        or run["head_repository"]["full_name"] != api.repository
    ):
        return "not a completed trusted nightly"
    if run["event"] == "workflow_dispatch":
        selection = read_selection(api, run_id)
        if not selection or selection.get("tier") != "nightly":
            return "not a completed trusted nightly"
    jobs = api.pages(f"actions/runs/{run_id}/jobs", "jobs")
    if not jobs:
        return "nightly has no failing jobs"
    tracked: dict[str, tuple[str, dict[str, Any]]] = {}
    for issue in api.pages("issues?state=all&creator=github-actions%5Bbot%5D"):
        marker = re.match(
            r"<!-- ci-failure:(.+) -->\n<!-- ci-suite:(.+) -->", issue.get("body") or ""
        )
        if (
            not marker
            or "pull_request" in issue
            or issue.get("user", {}).get("login") != "github-actions[bot]"
        ):
            continue
        if marker[1] in tracked:
            raise RuntimeError("Duplicate CI issue markers require reconciliation")
        tracked[marker[1]] = (marker[2], issue)
    failed = [j for j in jobs if j["conclusion"] in FAILURES]
    failures: dict[str, list[dict[str, Any]]] = {}
    for job in failed:
        if job["name"] == "CI" and len(failed) > 1:
            continue
        for key in failure_keys(job, job_log(api, job)):
            if key in tracked or run["event"] != "push":
                failures.setdefault(key, []).append(job)
    targets = {
        key: suite
        for key, (suite, issue) in tracked.items()
        if issue["state"] == "open"
    }
    if not failures and not targets:
        return "nightly has no failing jobs"
    history = api.request("actions/workflows/ci.yml/runs?branch=main&per_page=10")[
        "workflow_runs"
    ]
    history = [
        r for r in history if r["event"] in {"push", "schedule", "workflow_dispatch"}
    ]
    if (
        not failed
        and run.get("conclusion") == "success"
        and history
        and run_token(history[0]) == run_token(run)
        and history[0].get("conclusion") == "success"
    ):
        for key in passed_keys(api, jobs, targets):
            recover(api, tracked[key][1], run, history)
    new = {
        key: job_family(group[0]["name"])
        for key, group in failures.items()
        if key not in tracked
    }
    baseline: dict[str, str] = {}
    if new:
        prior = next(
            (
                r
                for r in history
                if r["created_at"] < run["created_at"] and r["conclusion"] == "success"
            ),
            None,
        )
        if prior:
            earlier = api.pages(f"actions/runs/{prior['id']}/jobs", "jobs")
            baseline = dict.fromkeys(
                passed_keys(api, earlier, new),
                prior["head_sha"],
            )
    # Only an explicit repository variable may route failures into a flow.
    label = os.environ.get("CI_NIGHTLY_ISSUE_LABEL", "").strip()
    for key, group in failures.items():
        existing = tracked[key][1] if key in tracked else None
        if existing:
            observed = re.findall(
                r"<!-- ci-(?:passes|run):(\d+)\.(\d+)", existing["body"]
            )
            if any(
                (int(i), int(attempt)) >= (run_id, run["run_attempt"])
                for i, attempt in observed
            ):
                continue
        data = nightly_issue(group[0], run, baseline.get(key, ""), key, existing)
        if existing:
            number = existing["number"]
            api.request(f"issues/{number}", dict(data, state="open"), method="PATCH")
        else:
            number = api.request("issues", data, method="POST")["number"]
        details = "\n".join(f"- {job['name']} {job['html_url']}" for job in group)
        api.request(
            f"issues/{number}/comments",
            {"body": f"Failed on {run['html_url']}\n{details}"},
            method="POST",
        )
        if label:
            api.request(f"issues/{number}/labels", {"labels": [label]}, method="POST")
    return f"followed up {len(failures)} failures"


def report_merge(api: GitHub, number: int, head: str, reason: str) -> None:
    """Publish a completed informational check without affecting merge eligibility."""
    message = f"#{number} — {reason}"
    print(message)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as output:
            print(f"- {message}", file=output)
    token = os.environ.get("REPORT_TOKEN")
    if not token:
        return
    # Use the workflow token for checks. The merge App cannot write checks.
    payload = {
        "name": f"Auto-merge #{number}",
        "head_sha": head,
        "status": "completed",
        "conclusion": "neutral",
        "output": {"title": reason, "summary": message},
    }
    result = subprocess.run(
        [
            "gh",
            "api",
            f"repos/{api.repository}/check-runs",
            "--method",
            "POST",
            "--input",
            "-",
        ],
        input=json.dumps(payload),
        env={**os.environ, "GH_TOKEN": token},
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if result.returncode:
        print(f"::warning::Could not publish the auto-merge check for #{number}")


def main() -> None:
    """Run only from a trusted default-branch control workflow."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["approve", "nightly", "merge"])
    args = parser.parse_args()
    api = GitHub(os.environ["GITHUB_REPOSITORY"])
    if args.operation == "merge":
        for issue in api.pages("issues?labels=ci%3Aautomerge&state=open"):
            if "pull_request" in issue:
                number = int(issue["number"])
                head = api.request(f"pulls/{number}")["head"]["sha"]
                result = approve_full(api, number, merge=True, expected_head=head)
                report_merge(api, number, head, result)
                if result.startswith("merged approved commit "):
                    break
        return
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    if args.operation == "nightly":
        print(follow_up_nightly(api, int(event["workflow_run"]["id"])))
        return
    numbers = (
        {event["pull_request"]["number"]}
        if "pull_request" in event
        else {
            pr["number"]
            for pr in event.get("workflow_run", {}).get("pull_requests", [])
        }
    )
    # Some fork workflow_run payloads omit PR associations. Resolve the commit
    # instead; approve_full still rechecks every live head before a mutation.
    head = event.get("pull_request", {}).get("head", {}).get("sha") or event.get(
        "workflow_run", {}
    ).get("head_sha")
    if head:
        numbers.update(
            pr["number"]
            for pr in api.pages(f"commits/{head}/pulls")
            if pr["state"] == "open" and pr["head"]["sha"] == head
        )
    for number in sorted(numbers):
        print(f"PR #{number}: {approve_full(api, number)}")
    print(f"checked_at={datetime.now(timezone.utc).isoformat()}")


if __name__ == "__main__":
    main()
