"""``default_branch_ci``: is the head of a branch failing (or passing)?

With ``required_only`` the checks branch protection requires are the ones
that count; a branch without required checks, or a credential that cannot
read branch protection, counts every check. One item per repository in the
requested state.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Dict, List
from uuid import UUID

from preloop.models.crud.default_branch_ci import Observation

from preloop.models.schemas.flow_precheck import DefaultBranchCiCheck
from preloop.services.flow_precheck import CheckContext, CheckResult
from preloop.services.flow_precheck_checks.common import plural, result
from preloop.services.flow_precheck_reader import (
    CAUSE_BAD_RESPONSE,
    BranchCheckState,
    PrecheckError,
    PrecheckTrackerReader,
)
from preloop.utils.pr_metadata import (
    DEFAULT_BRANCH_FIX_TITLE_PREFIX,
    ci_health_branch_prefix,
)

#: Failing checks listed per repository item.
MAX_FAILING_LISTED = 20


def branch_state(state: BranchCheckState) -> str:
    """``failing``, ``pending``, ``passing`` or ``none`` for a branch head."""
    checks = list(state.checks)
    if state.required:
        wanted = {name.casefold() for name in state.required}
        checks = [c for c in checks if c.name.casefold() in wanted]
    if not checks:
        return "none"
    if any(c.state == "failure" for c in checks):
        return "failing"
    if any(c.state == "pending" for c in checks) or (
        state.required and wanted.difference(c.name.casefold() for c in checks)
    ):
        return "pending"
    return "passing"


async def _open_own_fix(
    reader: PrecheckTrackerReader, repository: str, branch: str, ctx: CheckContext
) -> dict[str, Any] | None:
    """Find a fix from this flow, including a published fix predating the prefix."""
    candidates = await reader.list_open_fix_candidates(repository, base=branch)
    prefix = ci_health_branch_prefix(ctx.flow_id)
    ordered = sorted(candidates.items, key=lambda item: item.number)
    legacy_candidates = {}
    for candidate in ordered:
        suffix = candidate.head_branch.removeprefix(prefix)
        titled = candidate.title.startswith(DEFAULT_BRANCH_FIX_TITLE_PREFIX)
        if candidate.head_branch.startswith(prefix) and (
            re.fullmatch(r"red-[a-f0-9]{8}", suffix)
            or (titled and re.fullmatch(r"[a-f0-9]{8}", suffix))
        ):
            return {
                "repository": repository,
                "number": candidate.number,
                "url": candidate.url,
            }
        legacy_candidates[candidate.url] = titled
    if legacy_candidates and ctx.legacy_fixes is not None:
        legacy_urls = await ctx.legacy_fixes(legacy_candidates)
        for candidate in ordered:
            if candidate.url in legacy_urls:
                return {
                    "repository": repository,
                    "number": candidate.number,
                    "url": candidate.url,
                }
    if candidates.truncated:
        raise PrecheckError(
            CAUSE_BAD_RESPONSE, "could not check all open default-branch fixes"
        )
    return None


async def evaluate_default_branch_ci(
    check: DefaultBranchCiCheck, ctx: CheckContext
) -> CheckResult:
    """Evaluate one ``default_branch_ci`` check."""
    found: List[Dict[str, Any]] = []
    described: List[str] = []
    blocked_by = None
    for repo in ctx.repositories:
        tracker_id = getattr(repo.tracker, "id", None)
        track = (
            check.required_only and not check.branch and isinstance(tracker_id, UUID)
        )
        try:
            reader = await ctx.readers(repo)
            state = await reader.default_branch_check_state(
                repo.slug, branch=check.branch, required_only=check.required_only
            )
        except (PrecheckError, asyncio.CancelledError):
            if track:
                ctx.branch_observations.append(
                    Observation(tracker_id, repo.slug, "", None, "unknown", ctx.now)
                )
            raise
        current = branch_state(state)
        if track:
            ctx.branch_observations.append(
                Observation(
                    tracker_id,
                    repo.slug,
                    state.branch,
                    state.head_sha,
                    current if state.head_sha else "unknown",
                    ctx.now,
                )
            )
        described.append(f"{state.branch} is {_word(current)} on {repo.slug}")
        if current != check.state:
            continue
        if check.skip_if_own_fix_open:
            blocked_by = await _open_own_fix(reader, repo.slug, state.branch, ctx)
            if blocked_by:
                break
        wanted = {n.casefold() for n in state.required} if state.required else None
        failing = [
            {"name": c.name, "url": c.url}
            for c in state.checks
            if c.state == "failure" and (wanted is None or c.name.casefold() in wanted)
        ]
        found.append(
            {
                "repository": repo.slug,
                "branch": state.branch,
                "head_sha": state.head_sha,
                "state": current,
                "failing_checks": failing[:MAX_FAILING_LISTED],
            }
        )
    if len(ctx.repositories) == 1:
        summary = described[0] if described else "No branch state"
    else:
        summary = (
            f"{plural(len(found), 'repository', 'repositories')} "
            f"{'is' if len(found) == 1 else 'are'} {_word(check.state)}"
        )
    answer = result(
        found=found,
        min_count=check.min_count,
        max_items=check.max_items,
        more_upstream=False,
        summary=summary,
    )
    answer.blocked_by = blocked_by
    return answer


def _word(state: str) -> str:
    return {
        "failing": "red",
        "passing": "green",
        "pending": "pending",
        "none": "without checks",
    }.get(state, state)
