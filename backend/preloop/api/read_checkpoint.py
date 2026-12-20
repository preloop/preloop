"""Cooperative cancellation between expensive stages of bodyless console GETs."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from threading import Event

from fastapi import HTTPException, Request


async def read_checkpoint(request: Request) -> AsyncIterator[Callable[[], None]]:
    """Stop subsequent reads once the ASGI server observes a disconnect.

    Only use on bodyless GETs with a non-streaming response. The endpoint
    thread retains exclusive ownership of the session and any running SQL.
    """
    disconnected = Event()

    async def watch() -> None:
        while True:
            message = await request.receive()
            if message["type"] == "http.disconnect":
                disconnected.set()
                return
            if message.get("more_body"):
                # Never drain an unexpected streaming request body.
                return

    def check() -> None:
        if disconnected.is_set():
            raise HTTPException(499, "Client closed request")

    watcher = asyncio.create_task(watch())
    try:
        yield check
    finally:
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await watcher
