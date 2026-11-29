"""Apply the OSS CLI release contract to the optional tracker's check-in."""

import json

from starlette._utils import get_route_path
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from preloop.services.cli_releases import cli_release_version


class CliCheckinReleaseMiddleware:
    """Keep plugin check-in handling and supply the same update as GET /version."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or get_route_path(scope) != "/api/v1/cli/version-check"
        ):
            await self.app(scope, receive, send)
            return

        # Legacy CLIs prefer this plugin response and consult GET /version
        # only on 404/405. Preserve the tracker's fields and all error responses.
        start: Message | None = None
        body = bytearray()

        async def send_checkin(message: Message) -> None:
            nonlocal start
            if message["type"] == "http.response.start" and message["status"] == 200:
                start = message
            elif start is not None and message["type"] == "http.response.body":
                body.extend(message.get("body", b""))
                if not message.get("more_body"):
                    payload = json.loads(body)
                    payload["latest_version"] = await cli_release_version()
                    encoded = json.dumps(payload, separators=(",", ":")).encode()
                    MutableHeaders(scope=start)["content-length"] = str(len(encoded))
                    await send(start)
                    await send({"type": "http.response.body", "body": encoded})
            else:
                await send(message)

        await self.app(scope, receive, send_checkin)
