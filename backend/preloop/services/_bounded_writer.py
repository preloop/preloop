"""One event-loop-local FIFO for a single burst of deliveries."""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Generic, TypeVar

T = TypeVar("T")


class BoundedWriter(Generic[T]):
    """Serialize opaque items until idle, cancelled or failed.

    The owner removes this writer on retirement and creates a fresh one for
    the next burst. The synchronous callback sees counts before cleanup.
    """

    def __init__(
        self,
        deliver: Callable[[T], Awaitable[None]],
        retire: Callable[["BoundedWriter[T]", str | None], None],
        *,
        max_items: int,
        max_bytes: int,
        timeout: float,
    ) -> None:
        self._deliver = deliver
        self._retire = retire
        self._max_items = max_items
        self._max_bytes = max_bytes
        self._timeout = timeout
        self._pending: deque[tuple[T, int, asyncio.Event | None]] = deque()
        self.pending_bytes = 0
        self._worker: asyncio.Task[None] | None = None
        self._stopped = False

    @property
    def pending_count(self) -> int:
        """Count the active item until delivery returns."""
        return len(self._pending)

    def enqueue(
        self, item: T, size: int, *, wait_for_delivery: bool
    ) -> asyncio.Event | None:
        """Return a completion event only for admitted items requesting one."""
        if self._stopped:
            return None
        if (
            self.pending_count >= self._max_items
            or self.pending_bytes + size > self._max_bytes
        ):
            self.stop("overflow")
            return None
        done = asyncio.Event() if wait_for_delivery else None
        self._pending.append((item, size, done))
        self.pending_bytes += size
        if self._worker is None:
            self._worker = asyncio.create_task(self._drain())
        return done

    def stop(self, reason: str | None = None) -> None:
        """Retire immediately, releasing waiters only after delivery unwinds."""
        if self._stopped:
            return
        self._stopped = True
        # Delivery may itself withdraw the writer while replacing its owner.
        if self._worker is not None and self._worker is not asyncio.current_task():
            self._worker.cancel()
            # A task cancelled before its first step never runs its finally.
            self._worker.add_done_callback(lambda _: self._discard())
        self._retire(self, reason)

    def _discard(self) -> None:
        while self._pending:
            self._complete()

    def _complete(self) -> None:
        _, size, done = self._pending.popleft()
        self.pending_bytes -= size
        if done is not None:
            done.set()

    async def _drain(self) -> None:
        try:
            while self._pending and not self._stopped:
                item, _, _ = self._pending[0]
                async with asyncio.timeout(self._timeout):
                    await self._deliver(item)
                self._complete()
        except TimeoutError:
            self.stop("timeout")
        except Exception as exc:
            self.stop(type(exc).__name__)
        finally:
            self.stop()
            self._discard()
