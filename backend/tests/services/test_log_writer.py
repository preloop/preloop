"""Log writer lifecycle without a broker, database or application fixtures."""

import asyncio
import logging
import threading
import unittest
from collections.abc import Callable

from preloop.services._log_writer import LogEntry, LogWriter


class TestLogWriter(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.logger = logging.getLogger(__name__)
        self.writer = LogWriter(maxsize=3, logger=self.logger)
        self.entries: list[LogEntry] = [("execution", {"index": i}) for i in range(3)]

    def start(
        self, write: Callable[[list[LogEntry]], bool], *, wait: float = 0
    ) -> asyncio.Task[None]:
        return asyncio.create_task(
            self.writer.run(
                write,
                batch_size=2,
                batch_wait=wait,
                retryable=(TimeoutError,),
                retry_delay=0,
            )
        )

    async def test_shutdown_drains_bounded_batches_including_reported_drops(
        self,
    ) -> None:
        batches: list[list[LogEntry]] = []

        def write(batch: list[LogEntry]) -> bool:
            batches.append(batch)
            return len(batches) > 1

        for entry in self.entries:
            self.writer.queue.put_nowait(entry)
        with self.assertNoLogs(self.logger):
            await self.writer.shutdown(self.start(write), timeout=2)
        self.assertEqual(batches, [self.entries[:2], self.entries[2:]])
        self.assertEqual(self.writer.in_flight, 0)

    async def test_retry_keeps_batch_and_row_identity(self) -> None:
        attempts: list[list[LogEntry]] = []

        def write(batch: list[LogEntry]) -> bool:
            attempts.append(batch)
            if len(attempts) == 1:
                batch[0][1]["_persistence_id"] = "stable"
                raise TimeoutError
            return True

        for entry in self.entries:
            self.writer.queue.put_nowait(entry)
        with self.assertLogs(self.logger, level="WARNING"):
            await self.writer.shutdown(self.start(write), timeout=2)
        self.assertEqual(
            attempts, [self.entries[:2], self.entries[:2], self.entries[2:]]
        )
        self.assertEqual(attempts[1][0][1]["_persistence_id"], "stable")

    async def test_restart_after_cancellation_during_failed_write(self) -> None:
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()

        def unavailable(batch: list[LogEntry]) -> bool:
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5)
            raise TimeoutError

        self.writer.queue.put_nowait(self.entries[0])
        worker = self.start(unavailable)
        with (
            self.assertLogs(self.logger, level="ERROR"),
            self.assertNoLogs("asyncio", level="ERROR"),
        ):
            try:
                await asyncio.wait_for(started.wait(), 2)
                worker.cancel()
                await asyncio.sleep(0)
                self.assertFalse(worker.done())
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(worker, 2)
        self.assertEqual(self.writer.in_flight, 1)
        self.writer.queue.put_nowait(self.entries[1])
        written: list[LogEntry] = []

        def write(batch: list[LogEntry]) -> bool:
            written.extend(batch)
            return True

        await self.writer.shutdown(self.start(write), timeout=2)
        self.assertEqual(written, self.entries[:2])
        self.assertEqual(self.writer.in_flight, 0)
