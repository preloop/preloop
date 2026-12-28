"""Standard-library tests for the per-connection writer."""

import ast
import asyncio
import inspect
import sys
import unittest
from unittest.mock import patch

from preloop.services import _bounded_writer
from preloop.services._bounded_writer import BoundedWriter


class TestWriterImports(unittest.TestCase):
    def test_only_standard_library_imports(self) -> None:
        """Check lazy imports too, even when site packages are available."""
        for node in ast.walk(ast.parse(inspect.getsource(_bounded_writer))):
            if isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                self.assertIn(
                    (node.module or "").split(".")[0], sys.stdlib_module_names
                )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertIn(alias.name.split(".")[0], sys.stdlib_module_names)


class TestBoundedWriter(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.items: list[int] = []
        self.retired: list[tuple[str | None, int, int]] = []

    async def deliver(self, item: int) -> None:
        self.items.append(item)
        self.started.set()
        await self.release.wait()

    def retire(self, writer: BoundedWriter[int], reason: str | None) -> None:
        self.retired.append((reason, writer.pending_count, writer.pending_bytes))

    def writer(self, *, timeout: float = 10, max_items: int = 3) -> BoundedWriter[int]:
        return BoundedWriter(
            self.deliver, self.retire, max_items=max_items, max_bytes=8, timeout=timeout
        )

    async def test_one_drain_in_fifo_order_retires_when_idle(self) -> None:
        writer = self.writer()
        async with asyncio.timeout(2):
            self.assertIsNone(writer.enqueue(1, 3, wait_for_delivery=False))
            await self.started.wait()
            writer.enqueue(2, 4, wait_for_delivery=False)
            last = writer.enqueue(3, 1, wait_for_delivery=True)
            assert last is not None
            # Give any incorrectly scheduled parallel drains a turn.
            await asyncio.sleep(0)
            self.assertEqual(self.items, [1])
            self.assertFalse(last.is_set())
            self.release.set()
            await last.wait()
        self.assertEqual(self.items, [1, 2, 3])
        self.assertEqual(self.retired, [(None, 0, 0)])

    async def test_overflow_counts_active_item_and_releases_all_waiters(self) -> None:
        # At two items, one more byte would fit but the count is full.
        # With room for a third item, a two-byte item exceeds the byte limit.
        for max_items, extra in [(2, 1), (3, 2)]:
            with self.subTest(max_items=max_items):
                self.started.clear()
                self.items.clear()
                self.retired.clear()
                writer = self.writer(max_items=max_items)
                async with asyncio.timeout(2):
                    first = writer.enqueue(1, 6, wait_for_delivery=True)
                    assert first is not None
                    await self.started.wait()
                    second = writer.enqueue(2, 1, wait_for_delivery=True)
                    assert second is not None
                    self.assertIsNone(writer.enqueue(3, extra, wait_for_delivery=True))
                    await asyncio.gather(first.wait(), second.wait())
                self.assertEqual(self.items, [1])
                self.assertEqual(self.retired, [("overflow", 2, 7)])
                self.assertEqual((writer.pending_count, writer.pending_bytes), (0, 0))

    async def test_cancel_before_first_step_releases_waiter_once(self) -> None:
        writer = self.writer()
        done = writer.enqueue(1, 4, wait_for_delivery=True)
        assert done is not None
        with patch.object(done, "set", wraps=done.set) as notify:
            writer.stop()
            writer.stop()
            await asyncio.wait_for(done.wait(), 2)
            notify.assert_called_once_with()
        self.assertEqual(self.items, [])
        self.assertEqual(self.retired, [(None, 1, 4)])

    async def test_timeout_discards_backlog(self) -> None:
        writer = self.writer(timeout=0)
        writer.enqueue(1, 2, wait_for_delivery=False)
        last = writer.enqueue(2, 1, wait_for_delivery=True)
        assert last is not None
        await asyncio.wait_for(last.wait(), 2)
        self.assertEqual(self.items, [1])
        self.assertEqual(self.retired, [("timeout", 2, 3)])

    async def test_delivery_failure_reports_only_exception_type(self) -> None:
        async def fail(item: int) -> None:
            raise OSError("private payload")

        writer = BoundedWriter(fail, self.retire, max_items=1, max_bytes=1, timeout=10)
        done = writer.enqueue(1, 1, wait_for_delivery=True)
        assert done is not None
        await asyncio.wait_for(done.wait(), 2)
        self.assertEqual(self.retired, [("OSError", 1, 1)])
