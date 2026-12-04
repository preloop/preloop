"""Asyncpg connections leave their pool before the owning loop closes."""

import asyncio

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import NullPool

from preloop.models.crud import crud_permission
from preloop.models.db import session as sessions


async def _use_approval_database() -> AsyncEngine:
    """Check out a real approval database connection and put it back."""
    async with sessions.get_async_db_session() as db:
        permission = await db.run_sync(
            lambda sync: crud_permission.get_by_name(sync, name="decide_approvals")
        )
        assert permission is not None
        assert isinstance(db.bind, AsyncEngine)
        return db.bind


def test_approval_pools_stay_on_their_owning_loop() -> None:
    """Exercise the request and reserved pools alongside a short-lived loop."""

    async def transient_loop() -> tuple[AsyncEngine, AsyncEngine]:
        general = await _use_approval_database()
        with sessions.permission_check_db_scope():
            reserved = await _use_approval_database()
        assert isinstance(general.pool, NullPool)
        assert isinstance(reserved.pool, NullPool)
        return general, reserved

    async def serving_loop() -> tuple[AsyncEngine, AsyncEngine]:
        async with sessions.async_db_pool_scope():
            general = await _use_approval_database()
            with sessions.permission_check_db_scope():
                reserved = await _use_approval_database()
            assert general.pool.checkedin() == reserved.pool.checkedin() == 1

            # A synchronous endpoint can run a coroutine on its thread while
            # the main loop still has live, idle connections in both pools.
            other_pools = await asyncio.to_thread(lambda: asyncio.run(transient_loop()))
            assert (general, reserved) != other_pools
            assert await _use_approval_database() is general
            with sessions.permission_check_db_scope():
                assert await _use_approval_database() is reserved
        assert general.pool.checkedin() == reserved.pool.checkedin() == 0
        return general, reserved

    first = asyncio.run(serving_loop())
    second = asyncio.run(serving_loop())
    assert first[0] is not second[0]
    assert first[1] is not second[1]


@pytest.mark.asyncio
async def test_cancelled_pool_shutdown_waits_for_detached_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancelling the lifespan still drains both pools on their owning loop."""
    closing = asyncio.Event()
    release = asyncio.Event()
    pending = asyncio.create_task(release.wait())
    monkeypatch.setattr(sessions, "_pending_async_closes", {pending})
    engines: list[AsyncEngine] = []

    async def serve() -> None:
        async with sessions.async_db_pool_scope():
            engines.append(await _use_approval_database())
            with sessions.permission_check_db_scope():
                engines.append(await _use_approval_database())
            closing.set()

    serving = asyncio.create_task(serve())
    try:
        await asyncio.wait_for(closing.wait(), timeout=10)
        serving.cancel()
        await asyncio.sleep(0)
        assert not pending.cancelled()
    finally:
        release.set()
        await asyncio.gather(serving, pending, return_exceptions=True)

    assert serving.cancelled()
    assert all(engine.pool.checkedin() == 0 for engine in engines)
