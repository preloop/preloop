"""Bounded, shared lookups of what a member's own upstream sign-in offers.

A tool listing asks every per-member OAuth server which tools the caller's
sign-in includes. This module keeps those questions cheap and bounded. It never
authorizes anything: a lookup only narrows a listing, and dispatch checks the
called server's live inventory again on its own session.

Nothing is reused on trust. Every lookup first resolves the caller's current
connection from the database, checks its grant, and only then asks for names
under a key made of that exact state. A reconnect, revocation, reassignment,
token rotation or server change therefore never meets an older answer, on any
replica and without an invalidation message.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Hashable

from anyio.lowlevel import RunVar

#: Longest a listing waits for one server, and longest one lookup may run.
LOOKUP_SECONDS = 5.0
#: How long a successful answer is reused while the connection is unchanged.
REUSE_SECONDS = 30.0
#: Grants resolved at once in this process. Each needs a database connection.
MAX_PREPARING = 8
#: Upstream listings running at once in this process.
MAX_LISTING = 32
#: Answers kept; the least recently used go first.
MAX_ENTRIES = 1024


class MemberInventories:
    """Coalesce, bound and briefly reuse upstream tool names on one event loop."""

    def __init__(
        self,
        *,
        lookup_seconds: float = LOOKUP_SECONDS,
        reuse_seconds: float = REUSE_SECONDS,
        max_preparing: int = MAX_PREPARING,
        max_listing: int = MAX_LISTING,
        max_entries: int = MAX_ENTRIES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Start with nothing known.

        Args:
            lookup_seconds: Deadline of one lookup.
            reuse_seconds: Lifetime of a successful answer.
            max_preparing: Concurrent grant preparations.
            max_listing: Concurrent upstream listings.
            max_entries: Answers kept.
            clock: Monotonic time source.
        """
        self.lookup_seconds = lookup_seconds
        self.preparing = asyncio.Semaphore(max_preparing)
        self._listing = asyncio.Semaphore(max_listing)
        self._reuse_seconds = reuse_seconds
        self._max_entries = max_entries
        self._clock = clock
        self._known: OrderedDict[Hashable, tuple[float, frozenset[str]]] = OrderedDict()
        self._running: dict[Hashable, asyncio.Task[frozenset[str]]] = {}

    async def names(
        self, key: Hashable, fetch: Callable[[], Awaitable[frozenset[str]]]
    ) -> frozenset[str]:
        """Return the names behind ``key``, asking upstream at most once at a time.

        The lookup runs in its own task, so a caller that disconnects does not
        end it for the others. Failures reach every waiter and are not kept.

        Args:
            key: Account, owner, connection and server state of the question.
            fetch: Asks the upstream server.

        Returns:
            The tool names the sign-in includes.

        Raises:
            TimeoutError: The server did not answer in time.
        """
        known = self._known.get(key)
        if known is not None:
            if known[0] > self._clock():
                self._known.move_to_end(key)
                return known[1]
            del self._known[key]
        task = self._running.get(key)
        if task is None:
            task = asyncio.create_task(self._fetch(key, fetch))
            self._running[key] = task
            task.add_done_callback(lambda done: self._finished(key, done))
        return await asyncio.shield(task)

    async def _fetch(
        self, key: Hashable, fetch: Callable[[], Awaitable[frozenset[str]]]
    ) -> frozenset[str]:
        """Ask once, within the deadline, and remember a successful answer."""
        async with asyncio.timeout(self.lookup_seconds):
            async with self._listing:
                names = await fetch()
        self._known[key] = (self._clock() + self._reuse_seconds, names)
        while len(self._known) > self._max_entries:
            self._known.popitem(last=False)
        return names

    def _finished(self, key: Hashable, task: asyncio.Task[frozenset[str]]) -> None:
        """Let the next caller ask again; mark an unread failure as handled."""
        self._running.pop(key, None)
        if not task.cancelled():
            task.exception()


_inventories: RunVar[MemberInventories] = RunVar("member_inventories")


def member_inventories() -> MemberInventories:
    """Return the lookups shared by every request of the running event loop."""
    inventories = _inventories.get(None)
    if inventories is None:
        inventories = MemberInventories()
        _inventories.set(inventories)
    return inventories
