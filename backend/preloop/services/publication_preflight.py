"""Tell an agent, before it starts, which changes its run cannot publish.

GitHub refuses a push that creates or updates a file under
``.github/workflows/`` unless the credential may write workflows: a GitHub App
installation needs the ``workflows: write`` permission. Without it the
agent's work is committed and then refused at publication. Checking the
stored installation permissions at run start lets the prompt say so, so the
agent leaves workflow files alone instead of losing the rest of its change.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable, Optional

from sqlalchemy.orm import Session

from preloop.models.crud import crud_tracker

logger = logging.getLogger(__name__)

WORKFLOW_RESTRICTION_PROMPT = (
    "IMPORTANT: Preloop cannot publish changes to GitHub Actions workflow "
    "files for {repositories}: the GitHub App installation for this "
    "repository does not have the 'workflows: write' permission, so GitHub "
    "refuses any push that creates, edits or deletes a file under "
    ".github/workflows/. Do not change files under .github/workflows/. If "
    "the fix needs a workflow change, make the rest of the change, and "
    "describe the workflow edit in your summary or pull request body "
    "instead of committing it."
)


def installation_lacks_workflows_write(tracker: Any) -> bool:
    """Whether a tracker's GitHub App installation cannot push workflows.

    Args:
        tracker: A ``Tracker`` row.

    Returns:
        True only for a GitHub tracker whose App installation records its
        permissions and does not grant ``workflows: write``. A tracker with
        no installation (a stored token) or with unknown permissions is
        not reported: its scope cannot be read here.
    """
    if str(getattr(tracker, "tracker_type", "") or "").lower() != "github":
        return False
    installation = getattr(tracker, "oauth_installation", None)
    if installation is None or getattr(installation, "provider", None) != "github":
        return False
    permissions = getattr(installation, "permissions", None)
    if not isinstance(permissions, dict) or not permissions:
        return False
    return permissions.get("workflows") != "write"


def workflow_restricted_trackers(db: Session, tracker_ids: Iterable[Any]) -> list[Any]:
    """Return the trackers among ``tracker_ids`` that cannot push workflows.

    Args:
        db: Database session.
        tracker_ids: Tracker ids the run publishes through.

    Returns:
        The matching ``Tracker`` rows, in input order, without duplicates.
    """
    restricted: list[Any] = []
    seen: set[str] = set()
    for tracker_id in tracker_ids:
        key = str(tracker_id)
        if not tracker_id or key in seen:
            continue
        seen.add(key)
        tracker = crud_tracker.get(db, id=tracker_id)
        if tracker is not None and installation_lacks_workflows_write(tracker):
            restricted.append(tracker)
    return restricted


def workflow_restriction_prompt(
    db: Session,
    git_clone_config: Optional[dict[str, Any]],
    trigger_tracker_id: Optional[Any] = None,
) -> str:
    """Return the prompt paragraph for repositories that cannot take workflows.

    Args:
        db: Database session.
        git_clone_config: The clone config the run uses.
        trigger_tracker_id: The trigger's tracker, used for repositories
            declared without one.

    Returns:
        ``"\\n\\n"`` plus the instruction, or ``""`` when the run clones
        nothing or every publishing credential can push workflow files.
    """
    if not isinstance(git_clone_config, dict) or not git_clone_config.get(
        "enabled", True
    ):
        return ""
    repositories = [
        repo
        for repo in git_clone_config.get("repositories") or []
        if isinstance(repo, dict)
    ]
    restricted_names: list[str] = []
    if repositories:
        by_tracker: dict[str, list[str]] = {}
        for repo in repositories:
            tracker_id = repo.get("tracker_id") or trigger_tracker_id
            if tracker_id:
                name = str(
                    repo.get("repository_url")
                    or repo.get("clone_path")
                    or "the repository"
                )
                by_tracker.setdefault(str(tracker_id), []).append(name)
        for tracker in workflow_restricted_trackers(db, by_tracker):
            restricted_names.extend(by_tracker.get(str(tracker.id), []))
    elif trigger_tracker_id and workflow_restricted_trackers(db, [trigger_tracker_id]):
        restricted_names.append("the repository")
    if not restricted_names:
        return ""
    return "\n\n" + WORKFLOW_RESTRICTION_PROMPT.format(
        repositories=", ".join(restricted_names)
    )
