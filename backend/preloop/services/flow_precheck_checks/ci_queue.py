"""``ci_queue``: CI is backed up (#2542).

Matches when at least ``max_queued`` workflow runs are queued, or when the
oldest queued run has waited at least ``max_oldest_minutes``. Usable as a
flow check and as an account governor rule. Reads up to three pages of
queued runs per repository, and always the oldest; nothing is ever written.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from preloop.models.schemas.flow_precheck import CiQueueCheck
from preloop.services.flow_precheck import CheckContext, CheckResult, as_utc, iso
from preloop.services.flow_precheck_checks.common import bounded, folded, plural

# The reader always includes the oldest queued run (it reads the last page
# of a long queue). Without a ``workflows`` filter both thresholds are
# therefore exact. With a filter on a queue longer than the pages read
# (``truncated``), both are best-effort: ``max_queued`` counts only the runs
# read, and the oldest *matching* run may sit on a page that was skipped, so
# the measured age is a lower bound. Either can miss a hold, never invent one.


async def evaluate_ci_queue(check: CiQueueCheck, ctx: CheckContext) -> CheckResult:
    """Evaluate one ``ci_queue`` check.

    Args:
        check: The check parameters.
        ctx: Repositories, readers and the clock of this evaluation.

    Returns:
        The result; ``count`` is the number of queued runs, oldest first.
    """
    workflows = folded(check.workflows)
    found: List[Dict[str, Any]] = []
    oldest: Optional[datetime] = None
    more_upstream = False
    # Runs the tracker reports beyond those read; without a workflow filter
    # they count towards max_queued, with one they cannot be attributed.
    unread = 0
    for repo in ctx.repositories:
        reader = await ctx.readers(repo)
        page = await reader.list_queued_ci_runs(repo.slug)
        more_upstream = more_upstream or page.truncated
        if not workflows and page.total is not None:
            unread += max(0, page.total - len(page.items))
        for run in page.items:
            if workflows and run.workflow.casefold() not in workflows:
                continue
            created = as_utc(run.created_at) if run.created_at else None
            if created is not None and (oldest is None or created < oldest):
                oldest = created
            found.append(
                {
                    "repository": run.repository,
                    "id": run.id,
                    "url": run.url,
                    "workflow": run.workflow,
                    "branch": run.branch,
                    "created_at": iso(run.created_at),
                }
            )
    found.sort(key=lambda item: item["created_at"] or "")
    count = len(found) + unread
    oldest_minutes = (
        int((ctx.now - oldest).total_seconds() // 60) if oldest is not None else None
    )
    by_count = check.max_queued is not None and count >= check.max_queued
    by_age = (
        check.max_oldest_minutes is not None
        and oldest_minutes is not None
        and oldest_minutes >= check.max_oldest_minutes
    )
    if count:
        summary = (
            f"{plural(count, 'queued CI run')}, oldest waiting "
            f"{plural(oldest_minutes or 0, 'minute')}"
        )
    else:
        summary = "No queued CI runs"
    items, truncated = bounded(
        found, max_items=check.max_items, more_upstream=more_upstream
    )
    return CheckResult(
        matched=by_count or by_age,
        count=count,
        items=items,
        truncated=truncated,
        summary=summary,
        # A hold names the threshold that tripped: the count first.
        measured=count if by_count or not by_age else oldest_minutes,
        threshold=check.max_queued
        if by_count or not by_age
        else (check.max_oldest_minutes),
    )
