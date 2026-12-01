"""Read finding checkbox transitions from the code host before a review runs."""

import asyncio
import hashlib
import json
import logging
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Literal, TypedDict
from uuid import UUID

from preloop.models.crud import crud_project, crud_user
from preloop.schemas.ci_execution import CiReviewBinding, EventReviewBinding
from preloop.services.review_publication import (
    normalize_repository,
    trigger_pull_request,
)
from preloop.sync.exceptions import TrackerError
from preloop.sync.trackers.github import GitHubTracker

logger = logging.getLogger(__name__)

SUMMARY_MARKER = "<!-- preloop-review:flow-id:pr-reviewer -->"
PROMPT_FIELD = "review_finding_dismissals"
FINDING_MARKER = re.compile(r"\s*<!-- preloop-review:finding:([a-z0-9-]{1,64}) -->\s*$")
CHECKBOX = re.compile(r"^- \[([ xX])\] (.+)$")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
HISTORY_TIMEOUT = 15.0

EditorAccount = Literal["person_with_write", "reviewer", "other", "unknown"]


class FindingDismissal(TypedDict):
    """The provider evidence for a currently checked finding."""

    finding_id: str
    finding: str
    ticked_by: str | None
    ticked_at: str | None
    account: EditorAccount
    dismissed: bool


class ReviewDismissals(TypedDict):
    """Prepared evidence and whether legacy interpretation is available."""

    history: Literal["verified", "unavailable", "unsupported"]
    summary_comment_id: str | None
    findings: list[FindingDismissal]


@dataclass(frozen=True)
class Checkbox:
    """One finding in a single revision of the summary."""

    marker: str | None
    checked: bool


def _finding_checkboxes(body: str) -> dict[str, Checkbox]:
    """Read open and dismissed findings, leaving other checklists out."""
    checkboxes: dict[str, Checkbox] = {}
    duplicates: set[str] = set()
    in_findings = False
    fence = None
    for line in body.splitlines():
        fence_match = FENCE.match(line)
        if fence_match:
            token = fence_match[1]
            if fence is None:
                fence = token
            elif token.startswith(fence):
                fence = None
            continue
        if fence:
            continue
        if line.startswith(("# ", "## ", "### ")):
            heading = line.removeprefix("### ").strip()
            in_findings = heading.endswith("Issues Found") or heading.startswith(
                "Dismissed by "
            )
            continue
        match = CHECKBOX.fullmatch(line) if in_findings else None
        if not match:
            continue
        marker = FINDING_MARKER.search(match[2])
        text = FINDING_MARKER.sub("", match[2]).strip()
        if text in checkboxes:
            duplicates.add(text)
        checkboxes[text] = Checkbox(marker[1] if marker else None, match[1] != " ")
    markers = Counter(box.marker for box in checkboxes.values() if box.marker)
    return {
        text: box
        for text, box in checkboxes.items()
        if text not in duplicates and (box.marker is None or markers[box.marker] <= 1)
    }


def _tick_edit(
    snapshots: list[tuple[dict[str, Checkbox], dict[str, Any]] | None],
    text: str,
    marker: str | None,
    created_at: str | None,
    reviewer_id: str | None,
) -> dict[str, Any]:
    """Find the edit that set a tick, stopping at any gap in its history."""
    last_checked: dict[str, Any] = {}
    for snapshot in snapshots:
        if snapshot is None:
            return {}
        checkboxes, edit = snapshot
        box = checkboxes.get(text)
        if marker and (box is None or box.marker != marker):
            text, box = next(
                (item for item in checkboxes.items() if item[1].marker == marker),
                (text, box),
            )
        if box is None or (box.marker and marker and box.marker != marker):
            return {}
        if not box.checked:
            return last_checked
        # An older body without the ID may precede a legacy finding's first
        # rewrite. Its original text is still required to match exactly.
        marker = box.marker or marker
        last_checked = edit
    if (
        reviewer_id
        and last_checked.get("editedAt") == created_at
        and (last_checked.get("editor") or {}).get("id") == reviewer_id
    ):
        return last_checked
    return {}


async def github_review_dismissals(
    client: GitHubTracker, repository: str, pr_number: int
) -> ReviewDismissals:
    """Calculate dismissal facts from a repository-bound GitHub client.

    Args:
        client: Tracker configured for the triggering repository.
        repository: Normalized repository name from the trigger or CI binding.
        pr_number: Number of the pull request under review.

    Returns:
        The canonical summary ID and evidence for each checked finding.

    Raises:
        TrackerError: GitHub did not provide the summary or edit history.
    """
    result: ReviewDismissals = {
        "history": "unavailable",
        "summary_comment_id": None,
        "findings": [],
    }
    details = client.connection_details
    configured = normalize_repository(f"{details.get('owner')}/{details.get('repo')}")
    if repository != configured:
        return result
    result["history"] = "verified"
    summary_history = await client.get_review_summary_history(pr_number, SUMMARY_MARKER)
    if summary_history is None:
        return result
    summary, edits = summary_history
    result["summary_comment_id"] = str(summary["id"])
    findings = _finding_checkboxes(summary["body"])
    snapshots = [
        (_finding_checkboxes(edit["diff"]), edit)
        if edit and not edit.get("deletedAt") and isinstance(edit.get("diff"), str)
        else None
        for edit in edits
    ]
    if not edits or not edits[0] or edits[0].get("diff") != summary["body"]:
        snapshots = []
    reviewer_id = (summary.get("user") or {}).get("node_id")
    permissions: dict[str, bool] = {}
    for text, box in findings.items():
        if not box.checked:
            continue
        edit = _tick_edit(
            snapshots, text, box.marker, summary.get("created_at"), reviewer_id
        )
        actor = edit.get("editor") or {}
        login, actor_id = actor.get("login"), actor.get("id")
        account: EditorAccount = "unknown"
        if login and actor_id:
            if actor_id == reviewer_id:
                account = "reviewer"
            elif actor.get("__typename") == "User":
                if actor_id not in permissions:
                    try:
                        permissions[
                            actor_id
                        ] = await client.collaborator_has_write_access(login, actor_id)
                    except TrackerError:
                        logger.info("Could not verify a review summary editor's access")
                if actor_id in permissions:
                    account = "person_with_write" if permissions[actor_id] else "other"
            else:
                account = "other"
        result["findings"].append(
            {
                "finding_id": box.marker
                or "legacy-" + hashlib.sha256(text.encode()).hexdigest()[:24],
                "finding": text,
                "ticked_by": login,
                "ticked_at": edit.get("editedAt"),
                "account": account,
                "dismissed": account == "person_with_write",
            }
        )
    return result


async def prepare_review_dismissals(
    *,
    account_id: UUID | str,
    project_id: UUID | str | None,
    trigger: dict[str, Any],
    binding: CiReviewBinding | EventReviewBinding | None,
) -> str:
    """Return JSON evidence from the execution's scoped review tracker.

    Args:
        account_id: Account that owns the flow.
        project_id: Trigger project, with no first-project fallback.
        trigger: The execution's stored event details.
        binding: Server-owned target for restricted reviews, when present.

    Returns:
        Provider capability, canonical summary ID and tick evidence as JSON.
    """
    from preloop.api.common import get_tracker_client
    from preloop.models.db.session import get_session_factory

    result: ReviewDismissals = {
        "history": "unavailable",
        "summary_comment_id": None,
        "findings": [],
    }
    repository, number = trigger_pull_request(trigger)
    if binding is not None:
        if str(binding.account_id) != str(account_id):
            return json.dumps(result)
        project_id = binding.project_id
        repository = normalize_repository(binding.repository_slug)
        number = str(binding.pr_number)
    if not project_id or not repository or not number:
        return json.dumps(result)

    try:
        async with asyncio.timeout(HISTORY_TIMEOUT):
            with get_session_factory()() as db:
                project = crud_project.get(
                    db, id=project_id, account_id=str(account_id)
                )
                organization = project.organization if project is not None else None
                tracker = organization.tracker if organization is not None else None
                if tracker is None or (binding and tracker.id != binding.tracker_id):
                    return json.dumps(result)
                if tracker.tracker_type in {
                    "gitlab",
                    "bitbucket",
                    "bitbucket_dc",
                    "azure_devops",
                }:
                    result["history"] = "unsupported"
                    return json.dumps(result)
                users = crud_user.get_by_account(
                    db, account_id=str(account_id), limit=1
                )
                if tracker.tracker_type != "github" or not users:
                    return json.dumps(result)
                client = await get_tracker_client(
                    organization_id=organization.id,
                    project_id=project.id,
                    db=db,
                    current_user=users[0],
                    request_timeout=5.0,
                )
            if isinstance(client, GitHubTracker):
                result = await github_review_dismissals(client, repository, int(number))
    except Exception as exc:
        # Preparation is optional. Do not copy upstream bodies or errors into
        # the prompt, and do not infer a human edit after a failed lookup.
        logger.info("Review dismissal evidence unavailable: %s", type(exc).__name__)
    return json.dumps(result)
