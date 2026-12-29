import asyncio
import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Optional
from weakref import WeakKeyDictionary

import nats
from nats.aio.client import Client as NATSClient
from nats.aio.errors import ErrConnectionClosed, ErrNoServers, ErrTimeout
from nats.aio.subscription import Subscription
from nats.errors import SlowConsumerError
from nats.js.api import StreamConfig
from nats.js.errors import APIError
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_fixed

from preloop.sync.services.realtime_publisher import realtime_publisher

try:
    from preloop.config import settings
except ImportError:
    settings = None


logger = logging.getLogger(__name__)

NATS_FLUSH_TIMEOUT_SECONDS = 5.0
SLOW_CONSUMER_LOG_INTERVAL_SECONDS = 60.0

_CONSUMER_FAMILIES = {
    "flow-updates.*": "flow_updates",
    "account-updates.*": "account_updates",
    "approval-updates": "approval_updates",
    "admin.activity": "admin_activity",
    "auth.revoked": "auth_revocations",
}
_CONSUMER_PREFIXES = {
    "flow-updates.": "flow_execution_updates",
    "flow-commands.": "flow_commands",
    "agent-control.commands.": "agent_commands",
    "preloop.runner_models.": "runner_models",
    "desktop.": "desktop",
    "_INBOX.": "request_reply",
}


@dataclass
class _SlowConsumerWindow:
    """Track repeated callbacks and peak pending counts for one family."""

    level: int = logging.ERROR
    suppressed: int = 0
    peak_pending_msgs: int = 0
    peak_pending_bytes: int = 0


# Share the limit across clients on one loop, including per-WebSocket clients.
_slow_consumer_windows: WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[str, _SlowConsumerWindow]
] = WeakKeyDictionary()


def _consumer_family(subscription: Subscription) -> str:
    """Return a fixed log category for a NATS subscription."""
    subject = subscription.subject
    if subject == "flow-updates.*" and subscription.queue == "log-persisters":
        return "flow_log_persistence"
    if subject in _CONSUMER_FAMILIES:
        return _CONSUMER_FAMILIES[subject]
    for prefix, family in _CONSUMER_PREFIXES.items():
        if subject.startswith(prefix):
            return family
    return "unknown"


def _report_slow_consumer_window(
    windows: dict[str, _SlowConsumerWindow], family: str
) -> None:
    """Report repeats even when no further callbacks arrive."""
    window = windows.pop(family)
    if window.suppressed:
        logger.log(
            window.level,
            "NATS client error: SlowConsumerError consumer_family=%s "
            "suppressed=%d peak_pending_msgs=%d peak_pending_bytes=%d",
            family,
            window.suppressed,
            window.peak_pending_msgs,
            window.peak_pending_bytes,
        )
        # A summary also starts a cooldown so an error immediately after it
        # cannot produce a second log for the same family.
        windows[family] = _SlowConsumerWindow(level=window.level)
        asyncio.get_running_loop().call_later(
            SLOW_CONSUMER_LOG_INTERVAL_SECONDS,
            _report_slow_consumer_window,
            windows,
            family,
        )


class _TaskPayloadEncoder(json.JSONEncoder):
    """JSON encoder that handles UUID and other non-serializable types in task payloads."""

    def default(self, o):
        if isinstance(o, uuid.UUID):
            return str(o)
        return super().default(o)


class EventBus:
    """One NATS connection and the reporting of its client errors.

    Attributes:
        recover_overflow: Set by an owner that can repair a message dropped by a
            full subscription buffer. It returns whether the repair is arranged.
            Only then is the overflow reported as a warning instead of an error.
    """

    recover_overflow: Callable[[SlowConsumerError], bool] | None = None

    def __init__(self):
        self.nc: Optional[NATSClient] = None
        self.js = None
        self.nats_url: str = settings.nats_url if settings else "nats://localhost:4222"

    async def connect(self) -> None:
        if self is event_bus_service:
            # Establish ownership before connecting: a foreign loop must not
            # replace a temporarily disconnected client under the owner drain.
            try:
                realtime_publisher.start(lambda: self.nc)
            except RuntimeError:
                logger.error(
                    "Realtime publisher is owned by another event loop; not moving it"
                )
                return
        await self._connect()

    async def _connect(self) -> None:
        if self.nc and self.nc.is_connected:
            logger.info("NATS client already connected.")
            return

        logger.info("Connecting to NATS server")
        try:
            self.nc = await nats.connect(
                self.nats_url,
                error_cb=self._error_cb,
                reconnected_cb=self._reconnected_cb,
                disconnected_cb=self._disconnected_cb,
                closed_cb=self._closed_cb,
                name="preloop-publisher",
                # Bound forced flushes; nats-py waits forever when unset.
                flush_timeout=NATS_FLUSH_TIMEOUT_SECONDS,
            )
            self.js = self.nc.jetstream()

            # Define the desired stream configuration
            config = StreamConfig(
                name="tasks",
                subjects=["preloop.sync.tasks.*"],
                retention="workqueue",
                max_age=24 * 60 * 60,  # 24 hours in seconds
            )

            # Check if the stream exists and update if its configuration is different
            try:
                stream = await self.js.stream_info("tasks")
                if stream.config.retention != "workqueue":
                    logger.error(
                        "Stream 'tasks' exists but has the wrong retention policy. "
                        "Please delete the stream and restart the service."
                    )
                    # Do not proceed with a misconfigured stream
                    return
                if set(stream.config.subjects) != set(config.subjects):
                    logger.warning(
                        "Stream 'tasks' exists with different subjects. Updating..."
                    )
                    await self.js.update_stream(config)
                    logger.info("Stream 'tasks' subjects updated successfully.")
            except APIError as e:
                if e.err_code == 10059:  # Stream not found
                    logger.info("Stream 'tasks' not found. Creating it...")
                    await self.js.add_stream(config)
                    logger.info("Stream 'tasks' created successfully.")
                else:
                    raise e

            logger.info("Successfully connected to NATS server")
        except ErrNoServers as e:
            logger.error("Could not connect to NATS: error_type=%s", type(e).__name__)
            self.nc = None
            self.js = None
        except Exception as e:
            logger.error("Error connecting to NATS: error_type=%s", type(e).__name__)
            self.nc = None
            self.js = None

    async def _error_cb(self, e: Exception) -> None:
        """Log client errors with bounded diagnostics for slow consumers."""
        if not isinstance(e, SlowConsumerError):
            logger.error("NATS client error: %s", type(e).__name__)
            return

        subscription = e.sub
        # A repaired overflow gets a family of its own, so that its cooldown
        # never hides an error of another consumer of the same subject.
        recovered = self.recover_overflow is not None and self.recover_overflow(e)
        family = "flow_lifecycle" if recovered else _consumer_family(subscription)
        level = logging.WARNING if recovered else logging.ERROR
        pending_msgs = subscription.pending_msgs
        pending_bytes = subscription.pending_bytes
        loop = asyncio.get_running_loop()
        windows = _slow_consumer_windows.setdefault(loop, {})
        window = windows.get(family)
        if window is not None:
            window.suppressed += 1
            window.peak_pending_msgs = max(window.peak_pending_msgs, pending_msgs)
            window.peak_pending_bytes = max(window.peak_pending_bytes, pending_bytes)
            return

        logger.log(
            level,
            "NATS client error: SlowConsumerError consumer_family=%s "
            "pending_msgs=%d pending_bytes=%d",
            family,
            pending_msgs,
            pending_bytes,
        )
        windows[family] = _SlowConsumerWindow(
            level=level,
            peak_pending_msgs=pending_msgs,
            peak_pending_bytes=pending_bytes,
        )
        loop.call_later(
            SLOW_CONSUMER_LOG_INTERVAL_SECONDS,
            _report_slow_consumer_window,
            windows,
            family,
        )

    async def _reconnected_cb(self):
        logger.info("NATS client reconnected")

    async def _disconnected_cb(self):
        logger.warning("NATS client disconnected.")

    async def _closed_cb(self):
        logger.info("NATS client connection closed.")

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_fixed(2),
        retry=retry_if_exception_type((ErrTimeout, ErrConnectionClosed)),
        reraise=True,
    )
    async def publish_task(self, function_name: str, *args, **kwargs):
        """
        Publishes a task to the NATS 'preloop_sync.tasks' subject.
        """
        if not self.js:
            logger.error("JetStream not initialized. Cannot publish task.")
            # Optionally, attempt to connect here or raise an exception
            await self.connect()
            if not self.js:
                logger.error("Failed to reconnect to NATS. Task not published.")
                return None

        subject = f"preloop.sync.tasks.{function_name}"
        task_payload = {"function": function_name, "args": args, "kwargs": kwargs}
        payload_bytes = json.dumps(task_payload, cls=_TaskPayloadEncoder).encode(
            "utf-8"
        )

        try:
            publish_kwargs: dict[str, Any] = {}
            execution_id = kwargs.get("execution_id")
            if (
                function_name in {"execute_flow", "resume_flow_execution"}
                and execution_id
            ):
                # Workqueue duplicate window is 2m. Reaper republish of the
                # same unclaimed execution collapses instead of stacking.
                publish_kwargs["headers"] = {
                    "Nats-Msg-Id": f"{function_name}:{execution_id}"
                }
            ack = await self.js.publish(subject, payload_bytes, **publish_kwargs)
            logger.info(
                f"Published task '{function_name}', Stream: {ack.stream}, Seq: {ack.seq}"
            )
            return ack
        except (ErrTimeout, ErrConnectionClosed) as e:
            logger.error(
                f"Failed to publish task '{function_name}' to NATS subject '{subject}': {type(e).__name__}"
            )
            # Let the bounded retry decorator actually retry transient failures.
            raise
        except Exception as e:
            logger.error(
                f"An unexpected error occurred while publishing task '{function_name}' to NATS subject '{subject}': {type(e).__name__}"
            )
        return None

    async def close(self):
        if self is event_bus_service:
            # Flush queued realtime messages while the client can still send.
            await realtime_publisher.stop()
        if self.nc and not self.nc.is_closed:
            logger.info("Closing NATS client connection...")
            try:
                await self.nc.drain()
                logger.info("NATS client connection drained and closed.")
            except Exception as e:
                logger.error(
                    f"Error closing NATS client connection: {type(e).__name__}"
                )
        else:
            logger.info("NATS client connection already closed or not established.")
        self.nc = None
        self.js = None


# Global instance for FastAPI dependency injection
event_bus_service = EventBus()


async def get_task_publisher() -> EventBus:
    if event_bus_service.nc is None or not event_bus_service.nc.is_connected:
        logger.warning(
            "Task publisher accessed but not connected. Ensure connect() is called on app startup."
        )
    return event_bus_service


async def get_nats_client() -> NATSClient:
    if event_bus_service.nc is None or not event_bus_service.nc.is_connected:
        logger.warning(
            "NATS client accessed but not connected. Ensure connect() is called on app startup."
        )
    return event_bus_service.nc


# Functions to be called by FastAPI startup/shutdown events
async def connect_nats():
    await event_bus_service.connect()


async def close_nats():
    await event_bus_service.close()
