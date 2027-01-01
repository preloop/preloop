"""Polling guidance shared by approval handoffs and status reads."""

import asyncio
import logging
from datetime import UTC, datetime
from math import ceil
from time import monotonic
from typing import Any
from uuid import UUID


# Leave room for setup, execution and transport on a 60-second MCP client.
ASYNC_WAIT_SECONDS = 40


async def wait_tick(
    ctx: Any,
    message: str,
    *,
    elapsed: float,
    total: float,
    started: float,
    limit: float | None,
) -> float:
    """Report progress and yield until the next status read, outside any session."""
    if ctx and elapsed % 10 == 0:
        try:
            await ctx.report_progress(
                progress=min(99, 100 * elapsed / max(total, 1)),
                total=100,
                message=message,
            )
        except Exception as exc:
            logging.getLogger(__name__).debug(
                "Approval progress unavailable: %s", type(exc).__name__
            )
    delay = 2.0
    if limit is not None:
        delay = min(delay, max(0.0, limit - max(elapsed, monotonic() - started)))
    await asyncio.sleep(delay)
    return delay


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
    open_question: bool = False,
    managed: bool = False,
) -> dict[str, Any]:
    """Describe the next check and the remaining time to collect a decision.

    Args:
        request_id: Request to check without resubmitting the call.
        requested_at: Original creation time, including on repeated checks.
        expires_at: Persisted answer deadline.
        fallback_seconds: Resolved window if no timestamp is available.
        managed: A linked session may receive a prompt after its turn ends.
        open_question: An answer can arrive on a later turn via a continuation.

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
    check = f"get_approval_status(request_id='{request_id}')"
    if managed and not open_question:
        instruction = (
            f"Keep checking {check}. Polling runs the approved call. Do not resubmit it. "
            "If your turn ends, a human decision may prompt this session through remote control. "
        )
    elif open_question:
        instruction = (
            f"Still waiting for a person. Keep checking {check} while the request is open. "
            "Poll every 15 seconds for the first 5 minutes after the request, "
            "every minute until 1 hour, then every 5 minutes. "
            "Continue with other work between checks if there is any. "
        )
    else:
        instruction = (
            f"Nothing will wake you up. Call {check} again now. "
            "Do not finish your turn or ask the person to report back "
            "while the request is open. "
            "Continue with other work between checks if available. "
            "For longer waits, check every 15 seconds for the first 5 minutes, "
            "every minute until 1 hour, then every 5 minutes. "
        )
    fields: dict[str, Any] = {
        "message": instruction + "Check once at the deadline if still pending.",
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
