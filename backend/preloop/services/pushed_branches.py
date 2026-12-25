"""Link an interactive session to the pull request of the branch it pushed.

A native ``git push`` seen by the permission hook queues one row with the
repository remote and the branch. The pull request record refresh drains the
queue: it asks the forge which pull request has that source branch and, only
when the forge names one, stores the reference on the recorded tool call. The
cost readers then find it like any other classified call, so they gain no
query of their own.

Bounds: at most ``PUSH_BATCH`` rows and forge reads per tick, one read for all
sessions that pushed the same branch, and no scan over sessions.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_issue_cost, pushed_branch
from preloop.services.fleet_work_refs import PushedRef, parse_reference, work_url
from preloop.services.flow_pr_binding import normalize_pr_url
from preloop.services.pull_request_refresh import (
    RETRY_CEILING,
    RETRY_FLOOR,
    PullRequestRef,
    _parse_time,
    _Readers,
)
from preloop.sync.exceptions import TrackerError
from preloop.sync.trackers.utils import rate_limit_delay

logger = logging.getLogger(__name__)

#: Queued pushes claimed, and so forge reads at most, per tick.
PUSH_BATCH = 10
#: First wait for a branch whose pull request is not open yet. Later waits are
#: half the push's age, so a branch without one is read ever less often.
PUSH_RECHECK = timedelta(minutes=5)
PUSH_RECHECK_CEILING = timedelta(days=1)
#: A branch with no pull request after this long is given up.
PUSH_EXPIRY = timedelta(days=14)
#: Clock difference tolerated between this server and the forge.
CLOCK_SKEW = timedelta(minutes=5)


def record_push(
    db: Session,
    *,
    account_id: uuid.UUID,
    runtime_session_id: uuid.UUID,
    activity_id: uuid.UUID,
    push: PushedRef,
) -> None:
    """Queue one recorded push; a failure is logged and never raised."""
    try:
        pushed_branch.record(
            db,
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            activity_id=activity_id,
            host=push.host,
            repo=push.repo,
            branch=push.branch,
            now=datetime.now(UTC),
        )
    except Exception as error:  # noqa: BLE001 - never fails the decided call
        db.rollback()
        logger.warning("Queueing a pushed branch failed: %s", type(error).__name__)


def branch_query(provider: str, repo: str, branch: str) -> str:
    """API path listing a branch's newest pull requests, open or finished."""
    if provider == "github":
        owner, _, name = repo.partition("/")
        query = urlencode({"head": f"{owner}:{branch}", "state": "all", "per_page": 10})
        return f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}/pulls?{query}"
    if provider == "gitlab":
        query = urlencode({"source_branch": branch, "state": "all", "per_page": 10})
        return f"/projects/{quote(repo, safe='')}/merge_requests?{query}"
    escaped = branch.replace("\\", "\\\\").replace('"', '\\"')
    query = urlencode(
        [
            ("q", f'source.branch.name = "{escaped}"'),
            *(("state", state) for state in ("OPEN", "MERGED", "DECLINED")),
            ("sort", "-created_on"),
            ("pagelen", 10),
        ]
    )
    return f"/repositories/{quote(repo, safe='/')}/pullrequests?{query}"


def _listed(provider: str, body: Any, repo: str, branch: str) -> list[dict[str, Any]]:
    """Pull requests whose source is exactly this repository and branch."""
    rows = body.get("values") if isinstance(body, Mapping) else body
    found = []
    for row in rows if isinstance(rows, list) else []:
        if provider == "github":
            head = row.get("head") or {}
            source, name = (head.get("repo") or {}).get("full_name"), head.get("ref")
            url, state = row.get("html_url"), row.get("state")
            ended = row.get("merged_at") or row.get("closed_at")
        elif provider == "gitlab":
            # The listing names the source project by id: a fork's differs.
            same = row.get("source_project_id") == row.get("target_project_id")
            source, name = repo if same else None, row.get("source_branch")
            url, state = row.get("web_url"), row.get("state")
            ended = row.get("merged_at") or row.get("closed_at")
        else:
            head = row.get("source") or {}
            source = (head.get("repository") or {}).get("full_name")
            name = (head.get("branch") or {}).get("name")
            url = ((row.get("links") or {}).get("html") or {}).get("href")
            state = row.get("state")
            # The listing has no merge time, and any later comment moves
            # updated_on. The opening time cannot be too late, so a finished
            # one counts only when it was opened after the push.
            ended = row.get("closed_on") or row.get("created_on")
        if str(source or "").lower() == repo and name == branch and url:
            found.append(
                {
                    "url": url,
                    "title": row.get("title"),
                    "open": str(state).lower() in {"open", "opened"},
                    "created": str(
                        row.get("created_at") or row.get("created_on") or ""
                    ),
                    "ended": _parse_time(ended),
                }
            )
    return sorted(found, key=lambda row: row["created"], reverse=True)


def choose(listed: list[dict[str, Any]], pushed_at: datetime) -> dict[str, Any] | None:
    """The pull request a push belongs to, or None.

    An open one wins. A finished one counts only when it ended after the
    push, so a reused branch name does not charge the earlier change.
    """
    for row in listed:
        if row["open"]:
            return row
    for row in listed:
        if row["ended"] and row["ended"] >= pushed_at - CLOCK_SKEW:
            return row
    return None


def _reference(url: str) -> dict[str, Any] | None:
    """The stored ``work_ref`` of a confirmed pull request."""
    normalized = normalize_pr_url(url)
    ref = parse_reference(normalized, kind="pull_request")
    if not ref or ref["kind"] != "pull_request" or not ref["repo"]:
        return None
    return {
        "via": "push",
        "kind": "pull_request",
        "action": "pushed",
        "ref": ref["ref"],
        "repo": ref["repo"],
        "host": urlsplit(normalized).netloc,
    }


def _retry_at(pushed_at: datetime, now: datetime) -> datetime | None:
    """When to look again, or None once the search expired."""
    age = now - pushed_at
    if age >= PUSH_EXPIRY:
        return None
    return now + min(max(age / 2, PUSH_RECHECK), PUSH_RECHECK_CEILING)


async def match_pushed_branches(
    db: Session, *, now: datetime | None = None, limit: int = PUSH_BATCH
) -> dict[str, int]:
    """Confirm at most ``limit`` queued pushes against their forges.

    Args:
        db: Database session.
        now: Current time; defaults to the wall clock.
        limit: Bound on claimed rows and on forge reads.

    Returns:
        Counts: ``claimed``, ``read``, ``linked``, ``waiting`` and ``expired``.
    """
    now = now or datetime.now(UTC)
    counts = dict.fromkeys(("claimed", "read", "linked", "waiting", "expired"), 0)
    claim = now + PUSH_RECHECK
    rows = pushed_branch.claim_due(db, now=now, until=claim, limit=limit)
    counts["claimed"] = len(rows)
    branches: dict[tuple[uuid.UUID, str, str, str], list[Any]] = defaultdict(list)
    for row in rows:
        branches[row.account_id, row.host, row.repo, row.branch].append(
            (row.id, row.pushed_at, row.activity_id)
        )
    readers = _Readers(db)
    throttled: dict[str, datetime] = {}
    for (account_id, host, repo, branch), pushes in branches.items():
        listed: list[dict[str, Any]] = []
        for provider in ("bitbucket", "github", "gitlab"):
            if host in throttled:
                break
            for tracker in readers.candidates(
                account_id, PullRequestRef(provider, host, "")
            ):
                if counts["read"] >= limit or listed or host in throttled:
                    break
                try:
                    client = await readers.client(tracker)
                    if client is None or not hasattr(client, "conditional_get"):
                        continue
                    counts["read"] += 1
                    response = await client.conditional_get(
                        branch_query(provider, repo, branch), None
                    )
                    listed = _listed(provider, response.body, repo, branch)
                except TrackerError as error:
                    delay = rate_limit_delay(error)
                    if delay is not None:
                        wait = timedelta(seconds=delay)
                        throttled[host] = now + min(
                            max(wait, RETRY_FLOOR), RETRY_CEILING
                        )
                    else:
                        logger.warning(
                            "Pushed branch lookup failed for tracker %s: %s",
                            tracker.id,
                            type(error).__name__,
                        )
        for push_id, pushed_at, activity_id in pushes:
            match = choose(listed, pushed_at)
            work_ref = _reference(match["url"]) if match else None
            until = _retry_at(pushed_at, now)
            if match and work_ref:
                _keep_record(db, account_id, work_ref, match)
                counts["linked"] += 1
            elif until is not None:
                pushed_branch.defer(
                    db,
                    push_id=push_id,
                    claimed=claim,
                    until=throttled.get(host, until),
                )
                counts["waiting"] += 1
                continue
            else:
                counts["expired"] += 1
            pushed_branch.finish(
                db,
                push_id=push_id,
                pushed_at=pushed_at,
                activity_id=activity_id,
                account_id=account_id,
                work_ref=work_ref,
            )
    return counts


def _keep_record(
    db: Session,
    account_id: uuid.UUID,
    work_ref: dict[str, Any],
    match: dict[str, Any],
) -> models.IssueCostPullRequest | None:
    """Keep the pull request record the refresh follows to its merge."""
    key = normalize_pr_url(work_url(work_ref))
    if not key:
        return None
    row = crud_issue_cost.get_or_create_pull_request(
        db, account_id=account_id, pr_key=key
    )
    if not row.title and isinstance(match["title"], str):
        row.title = match["title"][:500]
    return row


def source_branch(payload: Mapping[str, Any]) -> str | None:
    """The source branch a forge pull request webhook names, if any."""
    for item in (
        (payload.get("pull_request") or {}).get("head"),
        payload.get("object_attributes"),
        ((payload.get("pullrequest") or {}).get("source") or {}).get("branch"),
    ):
        if isinstance(item, Mapping):
            name = item.get("ref") or item.get("source_branch") or item.get("name")
            if isinstance(name, str) and name:
                return re.sub(r"^refs/heads/", "", name)
    return None


def accelerate_push(
    db: Session,
    *,
    account_id: uuid.UUID,
    pr_key: str,
    payload: Mapping[str, Any],
    now: datetime,
) -> None:
    """Make pushes waiting for a pull request due when its webhook arrives."""
    branch = source_branch(payload)
    ref = parse_reference(pr_key, kind="pull_request")
    if branch and ref and ref["repo"] and ref["host"]:
        pushed_branch.request(
            db,
            account_id=account_id,
            host=ref["host"],
            repo=ref["repo"],
            branch=branch,
            now=now,
        )
