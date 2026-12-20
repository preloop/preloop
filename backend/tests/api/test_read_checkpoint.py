"""Client disconnect skips the next query while leaving in-progress work alone."""

import asyncio
from datetime import UTC, datetime
from threading import Event
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import console_briefing, overview_pulse
from preloop.models import models
from preloop.models.crud.console_briefing import Read
from preloop.models.crud.console_inbox import InboxAccess
from preloop.models.db.session import get_db_session
from starlette.types import Message


@pytest.mark.asyncio
@pytest.mark.parametrize("classic", [False, True])
async def test_disconnect_skips_following_queries(classic: bool) -> None:
    """A closed connection must never start the preview or delivery query."""
    app = FastAPI()
    app.include_router(overview_pulse.router)
    app.include_router(console_briefing.router)
    user = models.User(id=uuid4(), account_id=uuid4(), is_superuser=True)
    db = MagicMock()
    read = Read(
        db, user, "scope", None, {"audit"}, InboxAccess(), "24h", datetime.now(UTC)
    )
    app.dependency_overrides[console_briefing._context] = lambda: MagicMock(
        request=MagicMock(return_value=read)
    )
    app.dependency_overrides[get_current_active_user] = lambda: user
    app.dependency_overrides[get_db_session] = lambda: db
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = Event()
    statuses: list[int] = []

    async def receive() -> Message:
        await started.wait()
        loop.call_soon(release.set)
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            statuses.append(message["status"])

    def first_query(*args: object, **kwargs: object) -> MagicMock:
        loop.call_soon_threadsafe(started.set)
        assert release.wait(3)
        return MagicMock()

    db.execute.side_effect = first_query
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/overview/pulse" if classic else "/briefing/activity",
        "headers": [],
        "query_string": (
            b"start_date=2026-11-01T00:00:00Z&end_date=2026-11-02T00:00:00Z"
            if classic
            else b""
        ),
    }
    with (
        patch.object(overview_pulse.pulse, "activity_buckets", side_effect=first_query),
        patch.object(overview_pulse.pulse, "delivery") as delivery,
    ):
        await asyncio.wait_for(app(scope, receive, send), 5)
    assert statuses == [499]
    delivery.assert_not_called()
    if not classic:
        db.execute.assert_called_once()
