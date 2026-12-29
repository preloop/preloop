"""An expected refusal of a tool call is a warning, a failure is an incident."""

import logging
from collections.abc import Iterator
from typing import Any

import pytest
import sentry_sdk
from fastapi import HTTPException
from fastmcp import Client
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.transport import Transport

from preloop.services.dynamic_fastmcp import DynamicFastMCP
from preloop.utils.sentry_filters import sentry_before_send

TOOL_LOGGER = "fastmcp.server.server"


@pytest.fixture
def reports() -> Iterator[list[dict[str, Any]]]:
    """Collect the error events the production Sentry setup would send."""
    events: list[dict[str, Any]] = []

    class Memory(Transport):
        """Keep events in memory instead of sending them."""

        def capture_envelope(self, envelope: Any) -> None:
            """Record one event."""
            if event := envelope.get_event():
                events.append(event)

    previous = sentry_sdk.get_client()
    sentry_sdk.init(
        dsn="https://public@example.com/1",
        transport=Memory,
        before_send=sentry_before_send,
        # The production default; the tool logger reaches it.
        integrations=[LoggingIntegration()],
    )
    yield events
    sentry_sdk.get_client().close(timeout=0)
    sentry_sdk.get_global_scope().set_client(previous)


async def _call(monkeypatch: pytest.MonkeyPatch, error: Exception) -> str:
    """Call a failing tool over MCP and return the text its caller receives."""
    server = DynamicFastMCP("example")

    @server.tool()
    async def example() -> str:
        """Fail as asked."""
        raise error

    monkeypatch.setattr(server, "_api_key_scope_allowed", lambda _scope: True)
    call_tool = server.call_tool

    async def dispatch(name: str, arguments: dict | None = None, **_: Any) -> Any:
        # Account authorization is not under test; keep the real dispatch.
        return await call_tool(name, arguments, run_middleware=False)

    monkeypatch.setattr(server, "call_tool", dispatch)
    async with Client(server) as client:
        result = await client.call_tool("example", {}, raise_on_error=False)
    assert result.is_error
    return str(result.content[0].text)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 404, 409, 422, 499])
async def test_client_error_refusal_is_a_warning_not_an_incident(
    monkeypatch: pytest.MonkeyPatch, reports: list[dict[str, Any]], status: int
) -> None:
    """The caller still learns the reason and the log still shows the refusal."""
    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    monkeypatch.setattr(handler, "emit", records.append)
    tool_logger = logging.getLogger(TOOL_LOGGER)
    tool_logger.addHandler(handler)
    try:
        text = await _call(
            monkeypatch, HTTPException(status_code=status, detail="Check the head")
        )
    finally:
        tool_logger.removeHandler(handler)

    assert "Check the head" in text and str(status) in text
    assert reports == []
    [record] = [row for row in records if "Error calling tool" in row.getMessage()]
    assert (record.levelno, record.levelname) == (logging.WARNING, "WARNING")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        HTTPException(status_code=500, detail="Database error"),
        HTTPException(status_code=502, detail="Provider unavailable"),
        RuntimeError("boom"),
    ],
)
async def test_server_errors_and_unexpected_exceptions_stay_incidents(
    monkeypatch: pytest.MonkeyPatch, reports: list[dict[str, Any]], error: Exception
) -> None:
    """Only the client-error class of status is an expected answer."""
    await _call(monkeypatch, error)
    assert [event["level"] for event in reports] == ["error"]
