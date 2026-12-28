"""Loop-local execution log batching and shutdown."""

import asyncio
import logging
from collections.abc import Callable
from typing import Any

LogEntry = tuple[str, dict[str, Any]]


class LogWriter:
    """Keep accepted entries and an unfinished batch across worker restarts."""

    def __init__(self, *, maxsize: int, logger: logging.Logger) -> None:
        self.queue: asyncio.Queue[LogEntry] = asyncio.Queue(maxsize=maxsize)
        self._batch: list[LogEntry] = []
        self._logger = logger

    @property
    def in_flight(self) -> int:
        """Count entries removed from the queue but still awaiting completion."""
        return len(self._batch)

    async def run(
        self,
        write: Callable[[list[LogEntry]], bool],
        *,
        batch_size: int,
        batch_wait: float,
        retryable: tuple[type[Exception], ...],
        retry_delay: float,
    ) -> None:
        """Run one worker until cancelled, retrying only declared transient errors."""
        try:
            while True:
                await self._collect(batch_size, batch_wait)
                while True:
                    try:
                        await self._write_once(write, retryable)
                        break
                    except retryable as exc:
                        self._logger.warning(
                            "Log persistence delayed; retaining %d logs (%d queued), retrying in %.1fs: %s",
                            self.in_flight,
                            self.queue.qsize(),
                            retry_delay,
                            type(exc).__name__,
                        )
                        # Back off without holding a thread or a connection.
                        await asyncio.sleep(retry_delay)
        except asyncio.CancelledError:
            if self._batch:
                self._logger.warning(
                    "Log writer stopped with %d in-flight and %d queued logs; "
                    "retained for restart on this event loop, lost if the process exits",
                    self.in_flight,
                    self.queue.qsize(),
                )
            raise

    async def _collect(self, limit: int, wait: float) -> None:
        """Fill a new or retained batch within one coalescing window."""
        if not self._batch:
            self._batch.append(await self.queue.get())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        while self.in_flight < limit:
            try:
                self._batch.append(self.queue.get_nowait())
            except asyncio.QueueEmpty:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                try:
                    self._batch.append(
                        await asyncio.wait_for(self.queue.get(), remaining)
                    )
                except TimeoutError:
                    break

    async def _write_once(
        self,
        write: Callable[[list[LogEntry]], bool],
        retryable: tuple[type[Exception], ...],
    ) -> None:
        task = asyncio.create_task(asyncio.to_thread(write, self._batch))
        # Cancelling to_thread cannot stop its transaction. asyncio.wait leaves
        # the task running and lets us retrieve its outcome exactly once, even
        # if repeated cancellation arrives while joining the database thread.
        cancelled: asyncio.CancelledError | None = None
        while not task.done():
            try:
                await asyncio.wait((task,))
            except asyncio.CancelledError as exc:
                cancelled = exc
        try:
            task.result()
        except retryable:
            if cancelled is None:
                raise
            self._logger.error(
                "Shutdown interrupted persistence; %d logs remain unpersisted",
                self.in_flight,
            )
        else:
            self._complete()
        if cancelled is not None:
            raise cancelled

    def _complete(self) -> None:
        # A normal return includes permanent failures already reported by write.
        for _ in self._batch:
            self.queue.task_done()
        self._batch = []

    async def shutdown(self, worker: asyncio.Task[None], timeout: float) -> None:
        """Drain accepted entries after unsubscribe, then stop and join the worker."""
        try:
            await asyncio.wait_for(self.queue.join(), timeout)
        except TimeoutError:
            self._logger.error(
                "Log shutdown drain timed out; %d queued and %d in-flight logs "
                "may be lost on process exit because Core NATS cannot redeliver them",
                self.queue.qsize(),
                self.in_flight,
            )
        finally:
            worker.cancel()
            try:
                await worker
            except asyncio.CancelledError:
                pass
