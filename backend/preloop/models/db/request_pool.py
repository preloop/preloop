"""The pool behind general requests: it never waits on the API event loop."""

from __future__ import annotations

import asyncio
import logging
import threading
import weakref
from collections.abc import Iterator
from contextlib import contextmanager
from time import monotonic

from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.pool import ConnectionPoolEntry, QueuePool
from sqlalchemy.util import queue as sqla_queue

from .pool_diagnostics import _capture_callsite

logger = logging.getLogger(__name__)

WARNING_INTERVAL_SECONDS = 30.0
_serving_loops: weakref.WeakSet[asyncio.AbstractEventLoop] = weakref.WeakSet()
_warning_lock = threading.Lock()
_last_warning = float("-inf")


@contextmanager
def refuse_checkout_waits_on_this_loop() -> Iterator[None]:
    """Mark the running loop as one that serves requests."""
    loop = asyncio.get_running_loop()
    _serving_loops.add(loop)
    try:
        yield
    finally:
        _serving_loops.discard(loop)


def on_serving_loop() -> bool:
    """Whether the calling thread is running a loop that serves requests."""
    try:
        return asyncio.get_running_loop() in _serving_loops
    except RuntimeError:
        return False


class RequestQueuePool(QueuePool):
    """Fail at once instead of waiting when the caller is the event loop.

    Requests hand their connections back through the loop, so a wait on the
    loop cannot end early: it stops the whole process until the pool timeout
    and then fails anyway. The caller sees the same timeout error, and the
    client the same retryable 503, without the freeze. Worker threads wait as
    configured.
    """

    def _do_get(self) -> ConnectionPoolEntry:
        """Check out a connection, waiting only off the loop."""
        if not on_serving_loop():
            return super()._do_get()
        # The same steps as QueuePool, but no step can wait. Looking at the
        # counts first and then calling it could: a worker may take the last
        # connection in between.
        try:
            return self._pool.get(False)
        except sqla_queue.Empty:
            pass
        if self._inc_overflow():
            try:
                return self._create_connection()
            except BaseException:
                self._dec_overflow()
                raise
        _warn_refused()
        raise PoolTimeoutError(
            f"QueuePool limit of size {self.size()} overflow "
            f"{self._max_overflow} reached on the event loop",
            code="3o7r",
        )


def _warn_refused() -> None:
    """Name the code that queried on the loop, at most twice a minute."""
    global _last_warning
    now = monotonic()
    with _warning_lock:
        if now - _last_warning < WARNING_INTERVAL_SECONDS:
            return
        _last_warning = now
    logger.warning(
        "Database checkout refused on the event loop: at=%s", _capture_callsite(3)
    )
