"""Requests that ended without a decision: dismissed, or left by their session.

A closed request keeps its ordinary status (``cancelled`` or ``expired``). Why
it was closed, by whom and when is recorded by the server in ``rule_context``,
apart from the comment: a person who wrote nothing is never quoted.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

#: Server-owned key of ``ApprovalRequest.rule_context``.
CLOSURE_KEY = "closure"
#: A person said that the request no longer matters.
DISMISSED = "dismissed"
#: The session that asked ended, and its hook cannot take a decision any more.
SESSION_ENDED = "session_ended"

#: What the caller of a dismissed request is told.
DISMISSED_MESSAGE = (
    "A person closed this request without a decision. This is not an approval: "
    "do not run it and do not ask again."
)
#: Timeline and audit text of a request that its session left behind.
SESSION_ENDED_DETAIL = "Expired: the session ended"

#: ``stop_source`` and message of a run whose request was dismissed.
STOP_SOURCE_DISMISSED = "dismissed"
DISMISSED_RUN_MESSAGE = (
    "Cancelled: the request this run waited for was dismissed without a decision."
)


def closure(reason: str, by: UUID | None = None) -> dict[str, str | None]:
    """Build the record of who closed a request, why and when."""
    return {
        "reason": reason,
        "by": str(by) if by else None,
        "at": datetime.now(UTC).isoformat(),
    }


def _record(request: Any) -> dict[str, Any]:
    context = getattr(request, "rule_context", None)
    found = context.get(CLOSURE_KEY) if isinstance(context, dict) else None
    return found if isinstance(found, dict) else {}


def closed_reason(request: Any) -> str | None:
    """Why the request ended without a decision, or None when it did not."""
    reason = _record(request).get("reason")
    status = getattr(request, "status", None)
    if (reason, status) in ((DISMISSED, "cancelled"), (SESSION_ENDED, "expired")):
        return str(reason)
    return None


def closed_by(request: Any) -> str | None:
    """The id of the person who dismissed the request."""
    found = _record(request).get("by") if is_dismissed(request) else None
    return str(found) if found else None


def is_dismissed(request: Any) -> bool:
    """Whether a person closed this request without deciding it."""
    return closed_reason(request) == DISMISSED
