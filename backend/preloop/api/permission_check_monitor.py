"""Count and log permission-check server errors independently of the database."""

import logging

from opentelemetry import metrics
from starlette._utils import get_route_path
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from preloop.models.db.session import permission_check_db_scope

logger = logging.getLogger(__name__)
PATH = "/api/v1/agents/permission-check"
_counter = metrics.get_meter("preloop.permission_check").create_counter(
    "preloop.permission_check.errors",
    description="Permission check requests with an HTTP 5xx response",
)


def _record_failure(status: int) -> None:
    """Emit only low-cardinality diagnostics, without request data."""
    _counter.add(1, {"http.response.status_code": status})
    logger.warning("Permission check server error: status=%d", status)


class PermissionCheckMiddleware:
    """Reserve capacity from credential classification through the response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or get_route_path(scope).rstrip("/") != PATH
        ):
            await self.app(scope, receive, send)
            return

        started = False

        async def observe(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                status = message["status"]
                if 500 <= status < 600:
                    _record_failure(status)
            await send(message)

        try:
            with permission_check_db_scope():
                await self.app(scope, receive, observe)
        except Exception:
            if not started:
                _record_failure(500)
            raise
