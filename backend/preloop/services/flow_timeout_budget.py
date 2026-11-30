"""The wall-clock budget of a flow execution, resolved in one place.

The orchestrator times a run out against this budget, and everything that has
to live as long as the run (its runtime token, the runtime's own deadline)
derives its lifetime from the same number, so the two cannot drift apart.
"""

from __future__ import annotations

import logging
from typing import Any

from preloop.config import settings

logger = logging.getLogger(__name__)

# Bounds for a per-flow timeout budget. The floor keeps a typo from making a
# flow unrunnable (a container needs longer than a few seconds just to pull an
# image and clone), and the ceiling keeps a runaway run from holding a worker
# slot and an agent Job for more than a day.
FLOW_TIMEOUT_SECONDS_MIN = 60
FLOW_TIMEOUT_SECONDS_MAX = 86400

#: Extra seconds a Kubernetes agent Job may live past the execution's
#: deadline (``activeDeadlineSeconds``). The monitor times the run out at the
#: deadline and stops the Job itself, capturing logs and the result artifact;
#: the Job deadline is only the backstop for when the monitor cannot (worker
#: gone, API server unreachable), so it leaves room for that teardown. The
#: execution's runtime token is sized from the same grace; see
#: ``flow_runtime_token.flow_runtime_token_lifetime`` for the exact rule.
RUNTIME_DEADLINE_GRACE_SECONDS = 300


def _clamp(seconds: int) -> int:
    return max(FLOW_TIMEOUT_SECONDS_MIN, min(FLOW_TIMEOUT_SECONDS_MAX, seconds))


def resolve_flow_timeout_seconds(flow: Any) -> tuple[int, str]:
    """Resolve the full wall-clock budget a flow's executions run against.

    A flow that carries ``timeout_seconds`` sets its own budget; every other
    flow keeps the global default (``FLOW_EXECUTION_MAX_WAIT_SECONDS``). The
    value is clamped so that a bad number cannot make a flow unrunnable or
    let one hold a worker slot indefinitely.

    This is the budget before any park accounting: a resumed run is charged
    the remainder of it, never more.

    Args:
        flow: Flow row (or snapshot) that may carry ``timeout_seconds``.

    Returns:
        ``(seconds, source)`` where ``source`` is ``"flow"`` when the flow's
        own value applies and ``"default"`` when the global setting does.
    """
    default_seconds = _clamp(int(settings.flow_execution_max_wait_seconds))
    configured = getattr(flow, "timeout_seconds", None)
    if configured is None:
        return default_seconds, "default"
    try:
        seconds = int(configured)
    except (TypeError, ValueError):
        logger.warning(
            "Flow %s has a non-numeric timeout_seconds (%r); using the default budget",
            getattr(flow, "id", None),
            configured,
        )
        return default_seconds, "default"
    clamped = _clamp(seconds)
    if clamped != seconds:
        logger.warning(
            "Flow %s timeout_seconds %s is outside [%s, %s]; clamped to %s",
            getattr(flow, "id", None),
            seconds,
            FLOW_TIMEOUT_SECONDS_MIN,
            FLOW_TIMEOUT_SECONDS_MAX,
            clamped,
        )
    return clamped, "flow"


def confirmation_nudge_timeout_seconds() -> int:
    """Seconds the confirmation nudge may run after the main agent exits.

    The nudge is a second session of the same execution. It starts once the
    main run is over and has its own timeout rather than what is left of the
    execution's budget, so anything sized to the whole execution has to add
    it on top.

    Returns:
        ``FLOW_CONFIRMATION_NUDGE_TIMEOUT_SECONDS``, floored at 30 seconds.
    """
    return max(30, int(settings.flow_confirmation_nudge_timeout_seconds))
