"""Trusted CI control operations; never import or execute candidate code."""

from __future__ import annotations

import argparse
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


def failing_tests(log: str) -> list[str]:
    """Extract test identifiers, never copy arbitrary job output into issues."""
    found: set[str] = set()
    for line in log.splitlines():
        match = re.search(r"(?:FAILED\s+|--- FAIL:\s+)([A-Za-z0-9_./:\[\]-]+)", line)
        if not match:
            match = re.search(r"([A-Za-z0-9_./-]+\.spec\.[jt]sx?:\d+(?::\d+)?)", line)
        if match:
            found.add(match[1][:250])
    return sorted(found)[:100]


def nightly_issue(
    job: dict[str, Any],
    run: dict[str, Any],
    baseline: str,
    tests: list[str],
    existing: dict[str, Any] | None,
) -> dict[str, str]:
    """Build a stable per-job issue while retaining the first failure range."""
    title = f"Nightly CI: {job['name']}"
    marker = f"<!-- nightly-job:{job['name']} -->"
    first = re.search(
        r"<!-- first-range:([^>]+) -->", (existing or {}).get("body") or ""
    )
    commit_range = first[1] if first else f"{baseline or 'unknown'}...{run['head_sha']}"
    failures = "\n".join(f"- `{name}`" for name in tests)
    if not failures:
        failures = "No test identifier was emitted; failing steps:\n" + "\n".join(
            f"- {step['name']}"
            for step in job.get("steps", [])
            if step.get("conclusion") in {"failure", "timed_out", "cancelled"}
        )
    body = (
        f"{marker}\n<!-- first-range:{commit_range} -->\n"
        f"First failing commit range: `{commit_range}`\n\n"
        f"Failing tests:\n{failures}\n\n"
        f"Latest failing run: {run['html_url']}\n"
        f"Job: {job['html_url']}\n"
    )
    return {"title": title, "body": body}


def follow_up_nightly(api: GitHub, run_id: int) -> str:
    """Open/update exactly one issue per failed job from a nightly main run.

    The scheduler dispatches CI with ``tier=nightly``;
    a scheduled run from before that move counts too.
    """
    run = api.request(f"actions/runs/{run_id}")
    if (
        run["path"] != ".github/workflows/ci.yml"
        or run["event"] not in {"schedule", "workflow_dispatch"}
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
    failed = [
        j for j in jobs if j["conclusion"] in {"failure", "timed_out", "cancelled"}
    ]
    if not failed:
        return "nightly has no failing jobs"
    issues = [i for i in api.pages("issues?state=all") if "pull_request" not in i]
    previous = api.pages(
        "actions/workflows/ci.yml/runs?branch=main&status=success", "workflow_runs"
    )
    prior = [
        r
        for r in previous
        if r["created_at"] < run["created_at"]
        and r["event"] in {"push", "schedule", "workflow_dispatch"}
    ]
    prior = sorted(prior, key=lambda r: r["created_at"], reverse=True)[:30]
    previous_jobs: dict[int, list[dict[str, Any]]] = {}
    label = os.environ.get("CI_NIGHTLY_ISSUE_LABEL", "").strip()
    # The founder owns flow activation. No hard-coded flow-triggering labels;
    # an explicit repository variable is the sole opt-in for automatic routing.
    for job in failed:
        marker = f"<!-- nightly-job:{job['name']} -->"
        matching = [i for i in issues if marker in (i.get("body") or "")]
        if len(matching) > 1:
            raise RuntimeError("Duplicate nightly issue markers require reconciliation")
        existing = matching[0] if matching else None
        baseline = ""
        if not existing:
            # A green overall run is not proof this particular job existed or
            # ran. Search recent successful runs for that exact job's success.
            for previous_run in prior:
                previous_id = previous_run["id"]
                if previous_id not in previous_jobs:
                    previous_jobs[previous_id] = api.pages(
                        f"actions/runs/{previous_id}/jobs", "jobs"
                    )
                if any(
                    j["name"] == job["name"] and j["conclusion"] == "success"
                    for j in previous_jobs[previous_id]
                ):
                    baseline = previous_run["head_sha"]
                    break
        result = subprocess.run(
            ["gh", "api", f"repos/{api.repository}/actions/jobs/{job['id']}/logs"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=45,
            check=False,
        )
        tests = failing_tests(result.stdout) if result.returncode == 0 else []
        data: dict[str, Any] = nightly_issue(job, run, baseline, tests, existing)
        if existing:
            data["state"] = "open"
            api.request(f"issues/{existing['number']}", data, method="PATCH")
            number = existing["number"]
        else:
            created = api.request("issues", data, method="POST")
            number = created["number"]
            issues.append(created)
        if label:
            api.request(f"issues/{number}/labels", {"labels": [label]}, method="POST")
    return f"followed up {len(failed)} failing jobs"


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
