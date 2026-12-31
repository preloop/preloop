"""Polling guidance shared by approval handoffs and status reads."""

from datetime import UTC, datetime
from math import ceil
from typing import Any
from uuid import UUID


def seconds_until(deadline: datetime) -> float:
    """Return time left on a persisted deadline, treating naive timestamps as UTC."""
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    return (deadline - datetime.now(UTC)).total_seconds()


def polling_fields(
    request_id: str | UUID,
    *,
    requested_at: datetime | None = None,
    expires_at: datetime | None = None,
    fallback_seconds: int | None = None,
) -> dict[str, Any]:
    """Describe the next check and the remaining time to collect a decision.

    Args:
        request_id: Request to check without resubmitting the call.
        requested_at: Original creation time, including on repeated checks.
        expires_at: Persisted answer deadline.
        fallback_seconds: Resolved window if no timestamp is available.

    Returns:
        Agent instructions and the same polling limits for programmatic clients.
    """
    age = -seconds_until(requested_at) if isinstance(requested_at, datetime) else 0
    interval = 15 if age < 300 else 60 if age < 3600 else 300
    remaining = (
        max(0, ceil(seconds_until(expires_at)))
        if isinstance(expires_at, datetime)
        else fallback_seconds
    )
    fields: dict[str, Any] = {
        "message": (
            "Still waiting for a person. Keep checking "
            f"get_approval_status(request_id='{request_id}') while the request is open. "
            "Poll every 15 seconds for the first 5 minutes after the request, "
            "every minute until 1 hour, then every 5 minutes. "
            "Continue with other work between checks if there is any. "
            "Check once at the deadline if still pending."
        ),
        "poll_interval_seconds": interval,
    }
    if remaining is not None:
        fields["timeout_seconds"] = remaining
        fields["poll_interval_seconds"] = max(1, min(interval, remaining))
    return fields


def polling_message(request_id: str | UUID, *, retry: bool = False) -> str:
    """Explain how to check a handed-off call and who runs it."""
    message = polling_fields(request_id)["message"]
    if retry:
        return (
            f"{message} This call did not run. Only after approval, retry the exact "
            "same tool call once in this session."
        )
    return f"{message} Polling runs the approved call. Do not resubmit it."
