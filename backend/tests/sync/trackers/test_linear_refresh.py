"""Linear webhook coordination across independent PostgreSQL sessions."""

import asyncio
import hashlib
import hmac
import json
import time
from collections.abc import Iterator
from unittest.mock import AsyncMock, PropertyMock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import Request
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from preloop.api.endpoints import webhooks
from preloop.models import models
from preloop.models.crud import crud_account, crud_tracker
from preloop.sync import tasks
from preloop.sync.cli import scheduler_commands


@pytest.fixture
def trackers(db_engine: Engine) -> Iterator[tuple[str, str]]:
    """Commit two trackers so intake, scheduler and workers see the same rows."""
    with Session(db_engine) as db:
        account = crud_account.create(
            db, obj_in={"organization_name": f"Example {uuid4().hex}"}
        )
        rows = [
            models.Tracker(name=name, account_id=account.id, tracker_type="linear")
            for name in ("First", "Second")
        ]
        db.add_all(rows)
        db.commit()
        ids = str(rows[0].id), str(rows[1].id)
        db.rollback()
        try:
            with patch.object(
                models.Tracker,
                "resolved_webhook_secret",
                new_callable=PropertyMock,
                return_value="example",
            ):
                yield ids
        finally:
            db.delete(account)
            db.commit()


async def deliver(engine: Engine, tracker_id: str, team: str | None = None) -> None:
    """Sign a wake-up and verify intake does not flood the polling queue."""
    raw = json.dumps(
        {
            "webhookTimestamp": int(time.time() * 1000),
            "data": {"teamId": team},
        }
    ).encode()
    signature = hmac.new(b"example", raw, hashlib.sha256).hexdigest().encode()
    request = Request(
        {"type": "http", "headers": [(b"linear-signature", signature)]},
        receive=AsyncMock(return_value={"type": "http.request", "body": raw}),
    )
    bus = AsyncMock()
    with Session(engine) as db:
        result = await webhooks.receive_webhook("linear", tracker_id, request, db, bus)
    assert result["status"] == "queued"
    bus.publish_task.assert_not_awaited()


async def dispatch() -> list[str]:
    """Run one scheduler tick against the actual database."""
    with patch.object(
        scheduler_commands.event_bus_service, "publish_task", new_callable=AsyncMock
    ) as publish:
        await scheduler_commands.publish_linear_refreshes()
    for call in publish.await_args_list:
        assert call.args[0] == "poll_tracker_on_demand"
        assert call.kwargs == {"force_update": False}
    return [call.args[1] for call in publish.await_args_list]


@pytest.mark.asyncio
async def test_burst_and_trailing_scan(
    db_engine: Engine, trackers: tuple[str, str]
) -> None:
    """Only one worker scans even when a burst outlasts the minimum gap."""
    first, second = trackers

    async def burst() -> None:
        """Deliver 100 signed changes in concurrent batches."""
        for _ in range(10):
            await asyncio.gather(*(deliver(db_engine, first, "A") for _ in range(10)))

    await burst()
    with (
        patch(
            "preloop.models.crud.linear_refresh.time", return_value=time.time()
        ) as now,
        patch.object(tasks, "scan_tracker", return_value={"errors": 0}) as scan,
    ):
        assert await dispatch() == [first]
        assert await dispatch() == []

        async def during_scan(*args: object, **kwargs: object) -> dict[str, int]:
            """Simulate another process after several scanner commits."""
            scan.side_effect = None
            await burst()
            now.return_value += 180
            await tasks.poll_tracker_on_demand(first, force_update=False)
            assert scan.await_count == 1
            await deliver(db_engine, second)
            assert await dispatch() == [second]
            await tasks.poll_tracker_on_demand(second, force_update=False)
            return {"errors": 0}

        scan.side_effect = during_scan
        result = await tasks.poll_tracker_on_demand(first, force_update=False)
        assert result == {"errors": 0}
        assert await dispatch() == [first]
        await tasks.poll_tracker_on_demand(first, force_update=False)
        assert scan.await_count == 3
        assert scan.await_args_list[-1].kwargs["linear_team_id"] == "A"
        assert scan.await_args_list[-1].kwargs["bypass_cooldown"] is True
        assert scan.await_args_list[-1].kwargs["force_update"] is False
        now.return_value += 180
        assert await dispatch() == []


@pytest.mark.asyncio
async def test_gap_and_manual_sync(
    db_engine: Engine, trackers: tuple[str, str]
) -> None:
    """Defer a mixed-team burst, while manual and initial scans run immediately."""
    first, _ = trackers
    await deliver(db_engine, first, "A")
    with (
        patch(
            "preloop.models.crud.linear_refresh.time", return_value=time.time()
        ) as now,
        patch.object(tasks, "scan_tracker", return_value={"errors": 0}) as scan,
    ):
        await tasks.poll_tracker_on_demand(first, force_update=False)
        await deliver(db_engine, first, "B")
        await deliver(db_engine, first, "A")
        now.return_value += 59
        assert await dispatch() == []
        await tasks.poll_tracker_on_demand(first, force_update=False)
        assert scan.await_count == 1
        await tasks.poll_tracker_on_demand(first)
        assert scan.await_count == 2
        assert scan.await_args_list[-1].kwargs["force_update"] is True
        now.return_value += 1
        assert await dispatch() == [first]
        await tasks.poll_tracker_on_demand(first, force_update=False)
        assert scan.await_count == 3
        assert scan.await_args_list[-1].kwargs.get("linear_team_id") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 429])
async def test_quota_reset(
    db_engine: Engine, trackers: tuple[str, str], status: int
) -> None:
    """Honor exhausted quota even on the last successful page of a manual sync."""
    first, _ = trackers
    with (
        patch(
            "preloop.models.crud.linear_refresh.time", return_value=time.time()
        ) as now,
        patch.object(
            models.Tracker,
            "resolved_api_key",
            new_callable=PropertyMock,
            return_value="example",
        ),
        patch.object(
            httpx.AsyncClient,
            "post",
            return_value=httpx.Response(
                status,
                headers={
                    "X-RateLimit-Requests-Remaining": "0",
                    "X-RateLimit-Requests-Reset": str(int((time.time() + 300) * 1000)),
                },
                json={
                    "data": {"teams": {"nodes": [], "pageInfo": {"hasNextPage": False}}}
                },
            ),
        ) as post,
    ):
        if status == 429:
            await deliver(db_engine, first)
        await tasks.poll_tracker_on_demand(first, force_update=status == 200)
        if status == 200:
            await deliver(db_engine, first)
        # A failed webhook scan must retry even without another delivery.
        now.return_value += 290
        assert await dispatch() == []
        await tasks.poll_tracker_on_demand(first, force_update=False)
        assert post.await_count == 1
        now.return_value += 11
        assert await dispatch() == [first]


@pytest.mark.asyncio
async def test_lost_dispatch_and_stale_tracker_edit(
    db_engine: Engine, trackers: tuple[str, str]
) -> None:
    """An old console save and an unacknowledged message cannot erase a request."""
    first, _ = trackers
    with Session(db_engine) as db:
        tracker = crud_tracker.get(db, id=first)
        assert tracker is not None
        await deliver(db_engine, first)
        crud_tracker.update(
            db, db_obj=tracker, obj_in={"meta_data": {"linear_refresh": {}}}
        )
    with (
        patch(
            "preloop.models.crud.linear_refresh.time", return_value=time.time()
        ) as now,
        patch.object(
            scheduler_commands.event_bus_service, "publish_task", return_value=None
        ) as publish,
    ):
        await scheduler_commands.publish_linear_refreshes()
        publish.assert_awaited_once()
        now.return_value += 121
    with patch(
        "preloop.models.crud.linear_refresh.time", return_value=now.return_value
    ):
        assert await dispatch() == [first]


@pytest.mark.asyncio
async def test_short_quota_does_not_sleep(
    db_engine: Engine, trackers: tuple[str, str]
) -> None:
    """Even a short GraphQL rate limit yields the worker to other accounts."""
    first, _ = trackers
    await deliver(db_engine, first)
    with (
        patch.object(
            models.Tracker,
            "resolved_api_key",
            new_callable=PropertyMock,
            return_value="example",
        ),
        patch.object(
            httpx.AsyncClient,
            "post",
            return_value=httpx.Response(
                400,
                headers={"Retry-After": "2"},
                json={"errors": [{"extensions": {"code": "RATELIMITED"}}]},
            ),
        ) as post,
        patch(
            "preloop.sync.trackers.linear.asyncio.sleep", new_callable=AsyncMock
        ) as sleep,
    ):
        await tasks.poll_tracker_on_demand(first, force_update=False)
        post.assert_awaited_once()
        sleep.assert_not_awaited()
