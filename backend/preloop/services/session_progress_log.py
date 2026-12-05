"""Per-session sequence numbers and a bounded replay buffer for live progress.

Every ``session_progress`` event broadcast to viewers gets a ``seq`` assigned
here: per runtime session, starting at 1 and increasing by exactly 1. A
client that sees a gap, or that reconnects, asks for the events after the
last ``seq`` it saw (``GET /runtime-sessions/{id}/progress?after_seq=N``).

The buffer keeps the last :data:`MAX_EVENTS_PER_SESSION` events of each
session for :data:`EVENT_TTL`. When the requested ``seq`` is older than the
oldest kept event the caller gets ``reset=True`` and reloads the thread from
the stored activity stream.

Limits: the log is in process memory. With several API replicas, the replica
that receives a sidecar's events numbers them, and a resume request that lands
on another replica sees no events and gets ``reset=True`` (the client then
reloads the stored thread, which is always correct, only slower). A restart
also resets numbering; the first event after a restart starts at 1 again, so
clients treat a ``seq`` lower than their last one as a reset.
"""

from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Optional

#: Events kept per session for resume.
MAX_EVENTS_PER_SESSION = 2000
#: How long an event stays replayable, in seconds.
EVENT_TTL = 3600.0
#: Sessions tracked at once; the least recently written is dropped first.
MAX_SESSIONS = 5000
#: Retained bytes per session; the oldest events go first past this.
MAX_BYTES_PER_SESSION = 2 * 1024 * 1024
#: Retained bytes across all sessions; least recently written sessions go
#: first past this, so one noisy agent cannot grow a replica without bound.
MAX_TOTAL_BYTES = 64 * 1024 * 1024


@dataclass
class _SessionLog:
    next_seq: int = 1
    # (seq, monotonic time written, event payload, approximate size in bytes)
    events: deque[tuple[int, float, dict[str, Any], int]] = field(default_factory=deque)
    size: int = 0


@dataclass(frozen=True)
class ReplayResult:
    """Events after a client's last seen ``seq``.

    Attributes:
        events: Events with ``seq`` greater than the requested one, oldest
            first. Each carries its ``seq``.
        latest_seq: Highest ``seq`` assigned for the session, 0 when none.
        reset: The requested position is no longer in the buffer; reload.
    """

    events: list[dict[str, Any]]
    latest_seq: int
    reset: bool


_lock = threading.Lock()
_logs: "OrderedDict[str, _SessionLog]" = OrderedDict()
_total_bytes = 0


def _event_size(event: dict[str, Any]) -> int:
    """Approximate retained size of one event, in bytes."""
    try:
        return len(json.dumps(event, default=str))
    except (TypeError, ValueError):
        return len(str(event))


def _drop_oldest(log: _SessionLog) -> None:
    global _total_bytes
    dropped = log.events.popleft()
    log.size -= dropped[3]
    _total_bytes -= dropped[3]


def _prune(log: _SessionLog, now: float) -> None:
    while log.events and (
        now - log.events[0][1] > EVENT_TTL
        or len(log.events) > MAX_EVENTS_PER_SESSION
        or log.size > MAX_BYTES_PER_SESSION
    ):
        _drop_oldest(log)


def _drop_session(key: str) -> None:
    global _total_bytes
    log = _logs.pop(key)
    _total_bytes -= log.size


def record(runtime_session_id: str, event: dict[str, Any]) -> dict[str, Any]:
    """Assign the next ``seq`` to an event and keep it for replay.

    Args:
        runtime_session_id: Session the event belongs to.
        event: Event payload; not modified.

    Returns:
        A copy of ``event`` with ``seq`` and ``runtime_session_id`` set.
    """
    global _total_bytes
    key = str(runtime_session_id)
    now = time.monotonic()
    with _lock:
        log = _logs.get(key)
        if log is None:
            if len(_logs) >= MAX_SESSIONS:
                _drop_session(next(iter(_logs)))
            log = _SessionLog()
            _logs[key] = log
        else:
            _logs.move_to_end(key)
        stamped = {**event, "runtime_session_id": key, "seq": log.next_seq}
        log.next_seq += 1
        size = _event_size(stamped)
        log.events.append((stamped["seq"], now, stamped, size))
        log.size += size
        _total_bytes += size
        _prune(log, now)
        while _total_bytes > MAX_TOTAL_BYTES and len(_logs) > 1:
            oldest = next(iter(_logs))
            if oldest == key:
                break
            _drop_session(oldest)
    return stamped


def latest_seq(runtime_session_id: str) -> int:
    """Return the highest ``seq`` assigned for a session, 0 when none."""
    with _lock:
        log = _logs.get(str(runtime_session_id))
        return 0 if log is None else log.next_seq - 1


def events_after(runtime_session_id: str, after_seq: Optional[int]) -> ReplayResult:
    """Return the kept events after ``after_seq``.

    Args:
        runtime_session_id: Session to read.
        after_seq: Last ``seq`` the client saw; None or 0 asks for everything
            kept.

    Returns:
        The replay. ``reset`` is True when events between ``after_seq`` and
        the oldest kept event were dropped, or when ``after_seq`` is ahead of
        the server (the server restarted).
    """
    after = max(0, int(after_seq or 0))
    now = time.monotonic()
    with _lock:
        log = _logs.get(str(runtime_session_id))
        if log is None:
            return ReplayResult([], 0, reset=after > 0)
        _prune(log, now)
        latest = log.next_seq - 1
        if after > latest:
            return ReplayResult([], latest, reset=True)
        oldest = log.events[0][0] if log.events else log.next_seq
        reset = after + 1 < oldest
        events = [dict(item[2]) for item in log.events if item[0] > after]
    return ReplayResult(events, latest, reset=reset)


def publish(
    account_id: str,
    runtime_session_id: str,
    payload: dict[str, Any],
    **fields: Any,
) -> dict[str, Any]:
    """Number one event and broadcast it on the ``session_progress`` topic.

    Server-side kinds (``prompt_queued``, ``prompt_dequeued``) and relayed
    sidecar events both go through here so they share one ``seq`` stream.

    Args:
        account_id: Account whose viewers receive the event.
        runtime_session_id: Session the event belongs to.
        payload: Event payload with at least ``kind``.
        **fields: Extra envelope fields (``managed_agent_id`` and so on).

    Returns:
        The stamped payload that was broadcast.
    """
    from preloop.services.account_realtime import (
        ACCOUNT_TOPIC_SESSION_PROGRESS,
        build_account_event,
        emit_account_event,
    )

    stamped = record(runtime_session_id, payload)
    emit_account_event(
        build_account_event(
            account_id=str(account_id),
            topic=ACCOUNT_TOPIC_SESSION_PROGRESS,
            event_type="managed_agent_session_progress",
            payload=stamped,
            runtime_session_id=str(runtime_session_id),
            **fields,
        )
    )
    return stamped


def clear() -> None:
    """Drop every log (tests)."""
    global _total_bytes
    with _lock:
        _logs.clear()
        _total_bytes = 0
