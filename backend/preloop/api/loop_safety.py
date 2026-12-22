"""Helpers that keep synchronous database work off the API event loop.

Why this module exists
----------------------
FastAPI dispatches ``def`` handlers (and ``def`` dependencies, including the
``get_db_session`` generator) on the anyio worker threadpool, but it runs
``async def`` handlers directly on the event loop. A SQLAlchemy ``Session`` is
lazy: no connection is checked out when the dependency yields, only when the
first query runs inside the handler body. So an ``async def`` handler that
takes ``db: Session = Depends(get_db_session)`` and then queries is doing a
blocking pool checkout on the loop. When the pool is saturated that checkout
blocks for up to ``pool_timeout`` seconds, and while it blocks *nothing else*
on that worker can run, including the dependency-free ``/api/v1/ping``
liveness probe. The kubelet then kills a process whose only problem was a
queue of database waiters.

Handlers on hot console paths therefore either stay plain ``def`` (threadpool)
or wrap their synchronous body in :func:`run_db_off_loop`.
"""

from __future__ import annotations

import asyncio
import gc
from typing import Callable, TypeVar

from anyio import CancelScope, CapacityLimiter, to_thread
from anyio.lowlevel import RunVar
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from preloop.models.db.session import in_permission_check_db_scope

T = TypeVar("T")
_permission_workers: RunVar[CapacityLimiter] = RunVar("permission_check_workers")


def exempt_startup_objects_from_gc() -> None:
    """Keep full garbage collections from walking the loaded application.

    A full collection holds the interpreter lock, so it stops the event loop
    from whichever thread it starts in. Imports leave about a million objects
    that live as long as the process, and walking them takes over 100 ms each
    time. Call this once, at the end of startup: later objects are collected as
    usual.
    """
    gc.collect()
    gc.freeze()


def _permission_worker_limiter() -> CapacityLimiter:
    """Keep general-pool waiters from using all worker slots for decisions."""
    limiter = _permission_workers.get(None)
    if limiter is None:
        limiter = CapacityLimiter(8)
        _permission_workers.set(limiter)
    return limiter


__all__ = ["run_db_off_loop"]


async def run_db_off_loop(
    operation: Callable[[], T],
    *,
    releasing_connection: bool = False,
    session: Session | None = None,
) -> T:
    """Run a blocking database call on the threadpool instead of the loop.

    The request-scoped ``Session`` stays the same object; only the blocking
    part (pool checkout, query, result fetch) moves to a worker thread, so a
    saturated pool costs one worker thread rather than the whole event loop.
    The session is still used by one thread at a time, which is all
    SQLAlchemy's session-per-request contract requires.

    Args:
        operation: Zero-argument callable performing the synchronous database
            work, usually a closure over the request-scoped session.
        releasing_connection: Use independent capacity when closing a session.
            Otherwise workers waiting for checkouts could prevent the very
            cleanup that returns their connections.
        session: The session a caller uses in several steps. While it has an
            open transaction it holds a connection, and a shared worker slot
            could be waiting for exactly that one, so such a step gets
            independent capacity too. Pass it for every step after the first.

    Returns:
        Whatever ``operation`` returns.
    """
    # Shield the worker future from raw asyncio cancellation as well as AnyIO
    # cancellation scopes. Dependency cleanup may rollback/close the same
    # request Session as soon as this coroutine exits.
    if releasing_connection or (session is not None and session.in_transaction()):
        # Like FastAPI's contextmanager_in_threadpool exit, give cleanup, and
        # work that already has its connection, its own permit even if all
        # shared worker slots are occupied.
        work = to_thread.run_sync(operation, limiter=CapacityLimiter(1))
    elif in_permission_check_db_scope():
        work = to_thread.run_sync(operation, limiter=_permission_worker_limiter())
    else:
        work = run_in_threadpool(operation)
    worker = asyncio.create_task(work)
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        # AnyIO cancellation is level-triggered. Shield its enclosing scope
        # while draining; still handle repeated raw Task.cancel separately.
        with CancelScope(shield=True):
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
        # Retrieve a worker exception even when cancellation takes precedence.
        if not worker.cancelled():
            worker.exception()
        raise
