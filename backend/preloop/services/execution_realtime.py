"""Sequenced execution updates and bounded lifecycle-only projections."""

import asyncio
import logging
from collections import deque
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from preloop.models.crud import execution_realtime as crud_realtime
from preloop.services.db_executor import run_db_async, run_db_sync
from preloop.utils.execution_credentials import CredentialMasker

logger = logging.getLogger(__name__)


def persistence_entry(execution_id: str, log_data: dict) -> tuple[str, dict]:
    """Give local and relayed writes the same replay identity."""
    log_id = log_data.get("log_id")
    if log_data.get("type") == "agent_log_line" and isinstance(log_id, str):
        # The live feed already showed the line under this id.
        try:
            return execution_id, {**log_data, "_persistence_id": str(UUID(log_id))}
        except ValueError:
            logger.warning("Ignored a malformed log line id")
    persistence_id = str(uuid4())
    payload = log_data.get("payload") or {}
    container_id, ordinal = (
        payload.get("docker_container_id"),
        payload.get("docker_log_ordinal"),
    )
    if (
        log_data.get("type") == "agent_log_line"
        and isinstance(container_id, str)
        and len(container_id) == 64
        and type(ordinal) is int
        and ordinal > 0
    ):
        from preloop.models.crud.flow_execution_log import docker_log_id

        persistence_id = docker_log_id(execution_id, container_id, ordinal)
    return execution_id, {**log_data, "_persistence_id": persistence_id}


def _unsequenced(event: dict) -> dict:
    """Keep best-effort delivery available without inventing a cursor."""
    logger.warning("Execution realtime cursor unavailable; requesting client resync")
    return {
        key: value
        for key, value in {
            **event,
            "resync_required": True,
            "sequence_domain": "execution",
        }.items()
        if key not in {"seq", "lifecycle_seq"}
    }


LIFECYCLE_TYPES = frozenset(
    {
        "execution_started",
        "status_update",
        "execution_completed",
        "execution_failed",
        "execution_parked",
        "execution_retry",
        "agent_status",
        "agent_started",
        "agent_stopped",
        "user_stopped",
    }
)
# No logs, prompts, results, fleet context or arbitrary tool arguments are allowed.
LIFECYCLE_FIELDS = (
    "status",
    "agent_session_reference",
    "start_time",
    "end_time",
    "stop_requested_at",
    "stop_confirmed_at",
)
MAX_LIFECYCLE_BYTES = 8192


class LifecycleBacklog:
    """Hold one viewer's undelivered lifecycle events within fixed bounds.

    An event that does not fit is replaced by a resync request for its run, so
    a viewer that falls behind reads the state again instead of missing it.
    """

    def __init__(self, max_events: int = 256, max_bytes: int = 1024 * 1024) -> None:
        """Set the bounds.

        Args:
            max_events: Most events held at once.
            max_bytes: Most encoded bytes held at once.
        """
        self._max_events = max_events
        self._max_bytes = max_bytes
        self._bytes = 0
        self._events: deque[tuple[dict, int]] = deque()
        # Ordered and without repeats: one read repairs any number of losses.
        self._lost: dict[UUID, None] = {}
        self._wakeup = asyncio.Event()

    def add(self, execution_id: UUID, event: dict, size: int) -> None:
        """Queue one event, or request a resync of its run if it does not fit.

        Args:
            execution_id: Run the event belongs to.
            event: Decoded broker message.
            size: Encoded size of the message in bytes.
        """
        # A single event always fits; its projection is small when it is sent.
        if self._events and (
            len(self._events) >= self._max_events
            or self._bytes + size > self._max_bytes
        ):
            self.lose(execution_id)
            return
        self._events.append((event, size))
        self._bytes += size
        self._wakeup.set()

    def lose(self, execution_id: UUID) -> None:
        """Request a resync of a run whose event was dropped."""
        self._lost[execution_id] = None
        self._wakeup.set()

    async def next(self) -> dict | UUID:
        """Wait for the next item.

        Returns:
            An event, or the ID of a run to resync. Resyncs come first: the
            viewer already ignores events older than the state it then reads.
        """
        while not self._lost and not self._events:
            self._wakeup.clear()
            await self._wakeup.wait()
        if self._lost:
            execution_id = next(iter(self._lost))
            del self._lost[execution_id]
            return execution_id
        event, size = self._events.popleft()
        self._bytes -= size
        return event


def _stamp(
    db: Session, event: dict, credential_masker: CredentialMasker | None = None
) -> dict:
    """Mask an event before allocating its delivery cursor."""
    from preloop.models.crud.execution_credentials import for_execution

    masker = (
        credential_masker
        if credential_masker is not None
        else for_execution(db, event["execution_id"])
    )
    event = masker.mask(event)
    try:
        seq, lifecycle_seq = crud_realtime.allocate_sequence(
            db,
            event["execution_id"],
            lifecycle=event.get("type") in LIFECYCLE_TYPES,
        )
    except Exception:
        return _unsequenced(event)
    return {
        **event,
        "seq": seq,
        "lifecycle_seq": lifecycle_seq,
        "sequence_domain": "execution",
    }


def _resync_without_output(event: dict) -> dict:
    """Request resync without forwarding output when masking cannot be checked."""
    return _unsequenced(
        {
            key: event[key]
            for key in ("execution_id", "flow_id", "account_id", "type", "timestamp")
            if key in event
        }
    )


def stamp_execution_event(event: dict) -> dict:
    """Mask and allocate an authoritative cursor for a synchronous publisher."""
    try:
        return run_db_sync(lambda db: _stamp(db, event))
    except Exception:
        return _resync_without_output(event)


async def stamp_execution_event_async(
    event: dict, *, credential_masker: CredentialMasker | None = None
) -> dict:
    """Mask and allocate, optionally reusing the current line's trusted snapshot."""
    try:
        return await run_db_async(lambda db: _stamp(db, event, credential_masker))
    except Exception:
        return _resync_without_output(event)


def lifecycle_event(event: dict) -> dict | None:
    """Project only bounded lifecycle scalars before serializing to a client."""
    if event.get("type") not in LIFECYCLE_TYPES:
        return None
    payload = event.get("payload")
    payload = payload if isinstance(payload, dict) else {}
    projected = {
        key: value[:256]
        for key in LIFECYCLE_FIELDS
        if isinstance(value := payload.get(key), str)
    }
    # IDs, type and timestamp are server-generated but bound defensively too.
    result = {
        key: value[:128]
        for key in ("type", "execution_id", "flow_id", "timestamp")
        if isinstance(value := event.get(key), str)
    }
    seq = event.get("lifecycle_seq")
    if type(seq) is int and 0 <= seq < 2**63:
        result["seq"] = seq
    if event.get("resync_required") is True:
        result["resync_required"] = True
    result["sequence_domain"] = "lifecycle"
    result["payload"] = projected
    return result
