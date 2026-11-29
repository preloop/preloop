"""Explain a refused post-run push as a publication failure.

The post-run publication script prints ``PRELOOP_PUBLICATION_FAILED
reason=<reason>`` after a failed ``git push`` (see
``ContainerAgentExecutor._classified_push``). This module owns that marker,
the reasons, and the sentence an execution reports for each, so the console
shows what was refused and how to fix it instead of an arbitrary log line.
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
    """Return the execution message for a refused push.

    Args:
        reason: One of the ``PUSH_REASON_*`` values.
        logs_text: The run's log text, used to name the refused file.

    Returns:
        A sentence that starts with ``PUBLICATION_FAILED_PREFIX``, names the
        missing permission and how to grant it, and says where the work is.
    """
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
    """Find the last refused-push marker in the logs.

    Args:
        logs_text: Full runtime log text.

    Returns:
        ``(reason, message)`` for the last marker, or None when the push was
        not refused.
    """
    matches = _MARKER_RE.findall(logs_text)
    if not matches:
        return None
    reason = matches[-1]
    return reason, publication_failure_message(reason, logs_text)
