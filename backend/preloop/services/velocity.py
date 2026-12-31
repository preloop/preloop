"""Deterministic weekly Linear and forge measurements."""

import asyncio
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from statistics import median
from typing import Any, Literal

import httpx
from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import velocity
from preloop.models.db.session import release_transaction
from preloop.services.ci_health.aggregate import aggregate_runs, flaky_jobs, percentile
from preloop.services.ci_health.models import CiRun
from preloop.services.ci_health.providers import parse_time
from preloop.services.ci_health.transport import (
    Budget,
    BudgetExhaustedError,
    ProviderError,
)
from preloop.services.flow_pr_binding import normalize_pr_url
from preloop.sync.exceptions import TrackerError

Section = Literal["all", "activity", "ci"]
Grouping = Literal["codebase", "team", "repository", "person"]
Row = dict[str, Any]
WEEK = timedelta(days=7)
KEY = r"(?<![A-Z0-9])([A-Z][A-Z0-9]*-[1-9][0-9]*)(?![A-Z0-9])"
MENTION = re.compile(KEY, re.I | re.ASCII)
CLOSING = re.compile(
    r"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)\s*:?\s+" + KEY, re.I | re.ASCII
)


def _date(value: Any) -> datetime | None:
    """Only compare known, timezone-aware instants."""
    stamp = parse_time(value)
    return stamp if stamp and stamp.tzinfo else None


async def read_pulls(
    client: Any, repo: str, start: datetime, end: datetime
) -> tuple[list[Row], bool]:
    """Page newest updates first. Report a capped listing as incomplete."""
    seen: dict[str, Row] = {}
    for page in range(1, 11):
        if client.tracker_type == "github":
            batch = await client.list_pull_requests(
                state="closed", limit=100, page=page
            )
        else:
            batch = await client.list_merge_requests(
                state="merged", limit=100, page=page
            )
        for row in batch["items"]:
            updated = _date(row.get("updated_at"))
            if updated and updated < start:
                return list(seen.values()), False
            merged = _date(row.get("merged_at"))
            url = normalize_pr_url(row.get("url"))
            if merged and start <= merged < end and url:
                seen[url] = dict(row, url=url, repo=repo)
        if not batch["has_more"]:
            return list(seen.values()), False
    return list(seen.values()), True


def _links(issues: list[Row], pulls: list[Row]) -> dict[str, str]:
    """Accept only a single issue across all explicit, in-scope signals."""
    keys: dict[str, set[str]] = defaultdict(set)
    attached: dict[str, set[str]] = defaultdict(set)
    for issue in issues:
        keys[issue["key"].upper()].add(issue["id"])
        for item in issue.get("attachments") or []:
            if url := normalize_pr_url(item.get("url")):
                attached[url].add(issue["id"])
    links = {}
    for pr in pulls:
        url = pr["url"]
        candidates = attached[url].copy()
        tokens = MENTION.findall(
            (pr.get("source_branch") or "") + " " + (pr.get("title") or "")
        )
        tokens += CLOSING.findall(pr.get("description") or "")
        for key in tokens:
            candidates.update(keys[key.upper()])
        if len(candidates) == 1:
            links[url] = candidates.pop()
    return links


def _week(
    issues: dict[str, Row],
    pulls: list[Row],
    links: dict[str, str],
    runs: list[tuple[str, CiRun]],
    end: datetime,
) -> Row:
    """Use half-open windows and merge cohorts, retaining per-measure evidence."""
    start = end - WEEK

    def inside(t: datetime | None) -> bool:
        return bool(t and start <= t < end)

    week: Row = {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "opened": [],
        "closed": [],
        "open": [],
        "merged": [],
        "unlinked": [],
        "times": {},
    }
    for issue_id, issue in issues.items():
        created = _date(issue.get("createdAt"))
        completed = _date(issue.get("completedAt"))
        canceled = _date(issue.get("canceledAt"))
        if inside(created):
            week["opened"].append(issue_id)
        if inside(completed):
            week["closed"].append(issue_id)
        if (
            created
            and created < end
            and not (completed and completed < end or canceled and canceled < end)
        ):
            week["open"].append(issue_id)
    samples: dict[str, list[Row]] = {
        k: [] for k in ("total", "start", "development", "review")
    }
    for pr in pulls:
        merged = _date(pr.get("merged_at"))
        if not inside(merged):
            continue
        url = pr["url"]
        uid = links.get(url)
        week["merged"].append({"url": url, "issue": uid})
        if not uid:
            week["unlinked"].append(url)
            continue
        issue = issues[uid]
        created = _date(issue.get("createdAt"))
        started = _date(issue.get("startedAt"))
        opened = _date(pr.get("created_at"))
        for key, a, b in (
            ("total", created, merged),
            ("start", created, started),
            ("development", started, opened),
            ("review", opened, merged),
        ):
            if a and b and a <= b:
                samples[key].append(
                    {"issue": uid, "url": url, "hours": (b - a).total_seconds() / 3600}
                )
    for key, rows in samples.items():
        hours = [r["hours"] for r in rows]
        week["times"][key] = {
            "n": len(rows),
            "median": round(median(hours), 2) if len(rows) >= 2 else None,
            "p90": percentile(hours, 90) if len(rows) >= 2 else None,
            "rows": rows,
        }
    scoped = [(repo, r) for repo, r in runs if inside(r.created_at)]
    if scoped:
        active = [r for _, r in scoped]
        totals = aggregate_runs(active)["totals"]
        by_repo: dict[str, list[CiRun]] = defaultdict(list)
        for repo, run in scoped:
            by_repo[repo].append(run)
        totals["flaky"] = [
            f"{repo} · {workflow} · {name}"
            for repo, group in by_repo.items()
            for workflow, name in flaky_jobs(group)
        ]
        totals["rows"] = [
            {"url": r.url, "label": f"{repo} · {r.workflow} · {r.conclusion}"}
            for repo, r in scoped
        ]
        totals["covered"] = sum(r.jobs_complete for r in active)
        totals["queue_n"] = sum(
            j.queue_seconds is not None for r in active for j in r.jobs
        )
        totals["wall_n"] = sum(
            r.completed and any(j.completed_at for j in r.jobs) for r in active
        )
        totals["decided"] = sum(r.conclusion in {"success", "failure"} for r in active)
        for metric, count in [
            ("queue", totals["queue_n"]),
            ("run_wall", totals["wall_n"]),
        ]:
            if count < 2:
                for pct in (50, 95):
                    totals[f"{metric}_p{pct}_s"] = None
        week["ci"] = totals
    return week


def build_report(
    issues: list[Row],
    pulls: list[Row],
    runs: dict[str, list[CiRun]],
    end: datetime,
    group: Grouping,
    *,
    linked_only: bool = False,
) -> list[Row]:
    """Compare two complete weeks without attributing repository CI to people."""
    # Resolve before restricting volumes. Dropping one candidate must never
    # turn a conflicting reference into a unique match.
    links = _links(issues, pulls)
    if linked_only:
        linked_ids = set(links.values())
        issues = [issue for issue in issues if issue["id"] in linked_ids]
    members: dict[str, dict[str, Row]] = defaultdict(dict)
    changes: dict[str, list[Row]] = defaultdict(list)
    pipelines: dict[str, list[tuple[str, CiRun]]] = defaultdict(list)
    labels: dict[str, str] = {}
    all_issues = {i["id"]: i for i in issues}
    groups: dict[str, str] = {}
    if group == "codebase":
        labels["all"] = "Whole codebase"
    if group != "repository":
        for uid, issue in all_issues.items():
            field = issue.get("team" if group == "team" else "assignee") or {}
            key = "all" if group == "codebase" else field.get("id", "unassigned")
            groups[uid] = key
            if group != "codebase":
                labels[key] = field.get("name") or "Unassigned"
            members[key][uid] = issue
    for pr in pulls:
        uid = links.get(pr["url"])
        if group == "repository":
            key = pr["repo"]
            labels[key] = key
            if uid:
                members[key][uid] = all_issues[uid]
        else:
            key = groups.get(uid or "", "all" if group == "codebase" else "unlinked")
            if key == "unlinked":
                labels[key] = "Unlinked pull requests"
        changes[key].append(pr)
    if group in {"repository", "codebase"}:
        for repo, records in runs.items():
            key = repo if group == "repository" else "all"
            if group == "repository":
                labels[key] = repo
            pipelines[key].extend((repo, r) for r in records)
    return [
        {
            "name": labels[k],
            "issues": {
                uid: {"key": i["key"], "url": i["url"]} for uid, i in members[k].items()
            },
            "weeks": [
                _week(members[k], changes[k], links, pipelines[k], stop)
                for stop in (end, end - WEEK)
            ],
        }
        for k in sorted(labels, key=labels.__getitem__)
    ]


async def collect(
    db: Session,
    user: models.User,
    end: datetime,
    group: Grouping,
    repository: str | None = None,
    *,
    section: Section = "all",
) -> Row:
    """Read selected projects and use the CI health adapters without fetching logs."""
    from preloop.api.common import get_tracker_client
    from preloop.services.ci_health.tool import _adapter
    from preloop.services.delivery_schedule import permitted

    account_id = user.account_id
    tickets: dict[str, Row] = {}
    warnings = []
    targets = []
    for project in velocity.projects(db, account_id):
        if not permitted(db, user, "view_projects", project):
            continue
        kind = project.organization.tracker.tracker_type
        if kind == "linear" and section != "ci":
            if not permitted(db, user, "view_issues", project):
                continue
            rows = velocity.issues(db, account_id, project.id, end)
            if len(rows) > velocity.MAX_ISSUES:
                raise HTTPException(
                    422, "Too many issues in one project. Narrow the tracker scope."
                )
            for row in rows:
                if row["key"] and (
                    row["id"] not in tickets
                    or row["updated"] > tickets[row["id"]]["updated"]
                ):
                    tickets[row["id"]] = row
        elif kind in {"github", "gitlab"}:
            repo = project.slug or f"{project.organization.name}/{project.name}"
            if not repository or repo.casefold() == repository.casefold():
                targets.append((repo, project.organization_id, project.id))
    if repository and len(targets) != 1:
        raise HTTPException(404, "Repository unavailable or ambiguous.")
    if not tickets and section != "ci":
        warnings.append(
            "No synced Linear issues in scope. Issue counts are unavailable."
        )
    if not targets:
        warnings.append("No connected GitHub or GitLab repositories in scope.")
    pulls: dict[str, Row] = {}
    runs: dict[str, list[CiRun]] = {}
    since = end - 2 * WEEK
    budget = Budget(max_requests=500)
    loaded = 0
    names = Counter(repo.casefold() for repo, _, _ in targets)
    include_ci = group in {"codebase", "repository"}
    deadline = asyncio.get_running_loop().time() + (45 if section == "ci" else 75)
    for repo, org_id, pid in targets:
        if names[repo.casefold()] > 1:
            warnings.append(f"Skipped ambiguous repository path {repo}.")
            continue
        if asyncio.get_running_loop().time() >= deadline:
            warnings.append(
                "Report time limit reached. Some repositories were skipped."
            )
            if section == "ci":
                count = sum(len(items) for items in runs.values())
                warnings.append(
                    f"CI coverage is partial across repositories. Listed {count} runs."
                )
            break
        runs[repo] = []
        if section == "ci" and not include_ci:
            continue
        if section == "ci" and budget.stopped:
            count = sum(len(items) for items in runs.values())
            warnings.append(
                f"CI coverage is partial. Listed {count} runs before reaching the request limit."
            )
            break
        try:
            client = await get_tracker_client(org_id, pid, db, user, request_timeout=10)
            release_transaction(db)
        except (HTTPException, TrackerError, httpx.HTTPError, TimeoutError, ValueError):
            warnings.append(f"{repo} tracker is unavailable.")
            continue
        if section != "ci":
            try:
                rows, partial = await asyncio.wait_for(
                    read_pulls(client, repo, since, end), 30
                )
                loaded += 1
                pulls.update({r["url"]: r for r in rows})
                if partial:
                    warnings.append(f"{repo} reached the pull request page limit.")
            except (
                HTTPException,
                TrackerError,
                httpx.HTTPError,
                TimeoutError,
                ValueError,
            ):
                warnings.append(f"{repo} pull request collection failed.")
        if not include_ci or section == "activity":
            continue
        adapter = _adapter(client, budget)
        if adapter:
            try:
                scan = await adapter.scan(
                    repo,
                    since,
                    max_runs=500,
                    branches=(),
                    until=end,
                    deadline=min(deadline, asyncio.get_running_loop().time() + 45),
                )
                runs[repo] = [run for run in scan.runs if since <= run.created_at < end]
                if scan.partial:
                    covered = sum(run.jobs_complete for run in runs[repo])
                    warnings.append(
                        f"{repo} CI coverage is partial. Jobs loaded for "
                        f"{covered} of {len(runs[repo])} listed runs."
                    )
            except (BudgetExhaustedError, ProviderError, httpx.HTTPError, TimeoutError):
                warnings.append(f"{repo} CI is unavailable.")
    return {
        "groups": build_report(
            list(tickets.values()),
            list(pulls.values()),
            runs,
            end,
            group,
            linked_only=bool(repository),
        ),
        "warnings": warnings,
        "has_issues": bool(tickets),
        "has_forge": loaded > 0,
        "has_ci": any(runs.values()),
        "ci_available": bool(targets) and include_ci,
    }
