"""Admit only as many dashboard reads as the request pool can finish.

A signed-in read holds one pooled connection from authentication until its
response is built, and it needs a worker thread for every step in between.
Without a limit, a burst of tabs leaves every worker thread waiting for a
connection while every connection waits for a worker thread, and nothing moves
until the waits time out. New arrivals then fill the threads again.

This middleware keeps dashboard reads below the size of the pool, so an
admitted read can always finish and the rest of the pool stays available to
writes and agents. A read that cannot start soon is refused with a retryable
503 before it takes a thread or a connection. Nothing is authenticated or
authorized here: an admitted request runs the unchanged checks, and a refused
one never reaches a handler.
"""

from __future__ import annotations

import asyncio
import logging
import os
import weakref
from contextvars import ContextVar
from time import monotonic

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from preloop.api.auth.jwt import decode_token
from preloop.models.db.session import request_pool_ceiling

logger = logging.getLogger(__name__)

DEFAULT_WAIT_SECONDS = 2.0
RETRY_AFTER_SECONDS = 2
#: Tells the console that this read never ran, so asking again is safe and
#: useful. Other 503s do not carry it.
REFUSAL_HEADER = "Preloop-Refusal"
REFUSAL_REASON = "dashboard-read"
WARNING_INTERVAL_SECONDS = 30.0
API_PREFIX = "/api/v1/"
#: Probes and permission checks answer whatever the dashboards are doing.
EXEMPT_PREFIXES = (
    "/api/v1/health",
    "/api/v1/ping",
    "/api/v1/agents/permission-check",
)


def read_admission_limit() -> int | None:
    """Return how many dashboard reads may run at once, or None for no limit.

    The default leaves a quarter of the request pool to everything else.
    ``DASHBOARD_READ_CONCURRENCY`` overrides it; 0 turns admission off.
    """
    raw = os.getenv("DASHBOARD_READ_CONCURRENCY", "").strip()
    if raw:
        try:
            value = int(raw)
        except ValueError:
            logger.warning("Invalid DASHBOARD_READ_CONCURRENCY; using the default")
        else:
            return value if value > 0 else None
    ceiling = request_pool_ceiling()
    if ceiling is None:
        return None
    return max(1, ceiling - max(1, ceiling // 4))


def _wait_seconds() -> float:
    """Return how long a read may queue before it is refused."""
    try:
        return max(
            0.0,
            float(os.getenv("DASHBOARD_READ_WAIT_SECONDS", str(DEFAULT_WAIT_SECONDS))),
        )
    except ValueError:
        logger.warning("Invalid DASHBOARD_READ_WAIT_SECONDS; using the default")
        return DEFAULT_WAIT_SECONDS


class ReadSlot:
    """One read's place in the gate. Releasing twice is harmless."""

    def __init__(self, gate: asyncio.Semaphore, wait: float) -> None:
        self._gate = gate
        self._wait = wait
        self._held = False

    async def acquire(self) -> bool:
        """Take a place, or return False once the wait is over."""
        try:
            async with asyncio.timeout(self._wait):
                await self._gate.acquire()
        except TimeoutError:
            return False
        self._held = True
        return True

    def release(self) -> None:
        """Give the place to the next read."""
        if self._held:
            self._held = False
            self._gate.release()


_current_slot: ContextVar[ReadSlot | None] = ContextVar("read_admission_slot")


def current_slot() -> ReadSlot | None:
    """Return the place this request holds, or None when it was not queued.

    Work that queues elsewhere without a thread or a connection releases the
    place first and takes it back afterwards, so that a few slow pages cannot
    shut out every light read.
    """
    return _current_slot.get(None)


def _is_dashboard_read(scope: Scope) -> bool:
    """Whether this is a read made with a console session.

    Only a login token this server signed counts as a session. Some older keys
    contain a period, so the shape of a credential is not enough. This decides
    who may be asked to wait, nothing else: whatever is not a session goes on
    to the unchanged authentication.
    """
    if scope["type"] != "http" or scope["method"] not in {"GET", "HEAD"}:
        return False
    path = scope["path"]
    if not path.startswith(API_PREFIX) or path.startswith(EXEMPT_PREFIXES):
        return False
    for name, value in scope["headers"]:
        if name == b"authorization":
            return value[:7].lower() == b"bearer " and _is_session(value[7:])
    return False


def _is_session(token: bytes) -> bool:
    """Whether this is a console login, checked without the database.

    The server also signs refresh tokens, tokens for one purpose, such as an
    action from a paired chat, and CLI logins, which carry a session id.
    """
    if b"." not in token:
        return False
    try:
        claims = decode_token(token.decode("latin-1").strip())
    except HTTPException:
        return False
    return not (claims.refresh or claims.sid or claims.claims.get("purpose"))


def refusal() -> HTTPException:
    """Build the retryable error for a read that could not run in time."""
    return HTTPException(
        503,
        "The server is busy. Please retry shortly.",
        headers={
            "Retry-After": str(RETRY_AFTER_SECONDS),
            REFUSAL_HEADER: REFUSAL_REASON,
        },
    )


class ReadAdmissionMiddleware:
    """Queue dashboard reads briefly, then refuse them."""

    def __init__(self, app: ASGIApp, limit: int, wait: float | None = None) -> None:
        self.app = app
        self.limit = limit
        self.wait = _wait_seconds() if wait is None else wait
        # One gate per loop: the API serves from one, each test client its own.
        self._gates: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, asyncio.Semaphore
        ] = weakref.WeakKeyDictionary()
        self._refused = 0
        self._last_warning = float("-inf")

    def _count_refusal(self) -> None:
        """Log how many reads were refused, at most twice a minute."""
        self._refused += 1
        now = monotonic()
        if now - self._last_warning < WARNING_INTERVAL_SECONDS:
            return
        logger.warning(
            "Dashboard reads refused: count=%d limit=%d", self._refused, self.limit
        )
        self._last_warning = now
        self._refused = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Run the request now, after a short wait, or not at all."""
        if not _is_dashboard_read(scope):
            await self.app(scope, receive, send)
            return
        gate = self._gates.setdefault(
            asyncio.get_running_loop(), asyncio.Semaphore(self.limit)
        )
        slot = ReadSlot(gate, self.wait)
        if not await slot.acquire():
            self._count_refusal()
            error = refusal()
            await JSONResponse(
                {"detail": error.detail}, error.status_code, headers=error.headers
            )(scope, receive, send)
            return

        async def release_on_stream(message: Message) -> None:
            # A download lasts as long as its client reads; do not let a few
            # slow ones hold every place.
            if message["type"] == "http.response.body" and message.get("more_body"):
                slot.release()
            await send(message)

        token = _current_slot.set(slot)
        try:
            await self.app(scope, receive, release_on_stream)
        finally:
            _current_slot.reset(token)
            slot.release()
