"""Explain a refused push or unresolved merge request as a publication failure.

The post-run publication script prints ``PRELOOP_PUBLICATION_FAILED
reason=<reason>`` after a failed push or unresolved GitLab merge request.
This module maps each reason to an explanation and recovery advice.
"""

from __future__ import annotations

import re
from typing import Optional

PUBLICATION_FAILED_MARKER = "PRELOOP_PUBLICATION_FAILED"
#: GitHub refused a GitHub App installation token that lacks ``workflows``.
PUSH_REASON_APP_WORKFLOWS = "github_app_workflows_permission"
#: GitHub refused an OAuth/personal token that lacks the ``workflow`` scope.
PUSH_REASON_TOKEN_WORKFLOW = "github_token_workflow_scope"
#: Any other rejected push.
PUSH_REASON_REJECTED = "push_rejected"
MR_REASON_UNRESOLVED = "gitlab_mr_unresolved"

#: Every execution message for a refused push starts with this.
PUBLICATION_FAILED_PREFIX = "Publication failed:"

RECOVERY_HINT = (
    "The agent's commit was kept in this execution's evidence pack "
    "(branch.bundle and branch.patch); see 'Republishing a refused push' in "
    "docs/guide/flows/environments-and-recovery.md."
)

_MARKER_RE = re.compile(
    rf"^{re.escape(PUBLICATION_FAILED_MARKER)} reason=([a-z_]+)\s*$", re.MULTILINE
)
_WORKFLOW_PATH_RE = re.compile(r"update workflow `([^`\s]{1,200})`")


def _workflow_path(logs_text: str) -> Optional[str]:
    """The workflow file GitHub named in its refusal, when it named one."""
    match = _WORKFLOW_PATH_RE.search(logs_text)
    return match.group(1) if match else None


def publication_failure_message(reason: str, logs_text: str = "") -> str:
    """Return the execution message for a publication failure.

    Args:
        reason: The reason from the publication marker.
        logs_text: The run's log text, used to name the refused file.

    Returns:
        A message with the publication failure prefix and recovery advice.
    """
    if reason == MR_REASON_UNRESOLVED:
        return (
            f"{PUBLICATION_FAILED_PREFIX} GitLab did not confirm an open merge "
            "request for the pushed branch. Check the project and branch in "
            "GitLab and the API response in the execution evidence before retrying."
        )
    path = _workflow_path(logs_text)
    changed = f"changed {path}" if path else "changed a file under .github/workflows/"
    if reason == PUSH_REASON_APP_WORKFLOWS:
        detail = (
            f"GitHub refused the push because the agent {changed} and the "
            "repository's GitHub App installation lacks the 'workflows: write' "
            "permission. Grant it in the GitHub App settings (Permissions, "
            "Repository permissions, Workflows: Read and write), have an "
            "organization owner accept the updated permissions on the "
            "installation, then republish or rerun."
        )
    elif reason == PUSH_REASON_TOKEN_WORKFLOW:
        detail = (
            f"GitHub refused the push because the agent {changed} and the "
            "tracker's token lacks the 'workflow' scope. Add the scope (or, "
            "for a fine-grained token, Workflows: Read and write), update the "
            "tracker, then republish or rerun."
        )
    else:
        detail = (
            "the code host rejected the push of the agent's branch; the "
            "remote's reason is in the execution log."
        )
    return f"{PUBLICATION_FAILED_PREFIX} {detail} {RECOVERY_HINT}"


def scan_publication_failure(logs_text: str) -> Optional[tuple[str, str]]:
    """Find the last publication failure marker in the logs.

    Args:
        logs_text: Full runtime log text.

    Returns:
        ``(reason, message)`` for the last marker, or None if absent.
    """
    matches = _MARKER_RE.findall(logs_text)
    if not matches:
        return None
    reason = matches[-1]
    return reason, publication_failure_message(reason, logs_text)
