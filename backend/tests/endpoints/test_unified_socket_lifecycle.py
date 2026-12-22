"""Exercise the unified handler with real Starlette socket state changes."""

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.types import Message
from starlette.websockets import WebSocket

from preloop.api.endpoints import websockets as ws


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        "close_before_read",
        "close_before_ack",
        "closed_transport",
        "asgi_closed",
        "internal_error",
        "handshake_error",
    ],
)
async def test_unified_disconnect_during_io(
    failure: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A close race must release the registration and leave other errors visible."""
    session = SimpleNamespace(
        id="session",
        connection_id="connection",
        display_name="guest",
        is_authenticated=False,
    )
    sessions = MagicMock(
        create_session=AsyncMock(return_value=session),
        end_session=AsyncMock(),
        sessions={},
    )
    manager = MagicMock(active_connections={}, unwatch_user_connection=AsyncMock())
    manager.get_subscriptions.return_value = {"activity"}
    monkeypatch.setattr(ws, "session_manager", sessions)
    monkeypatch.setattr(ws, "manager", manager)
    incoming = iter(
        [
            {"type": "websocket.connect"},
            {
                "type": "websocket.receive",
                "text": json.dumps({"type": "subscribe", "topic": "activity"}),
            },
            {"type": "websocket.disconnect", "code": 1000},
        ]
    )

    async def receive() -> Message:
        message = next(incoming)
        if failure == "close_before_ack" and message["type"] == "websocket.receive":
            # A revocation watcher can close while receive_text is waiting.
            await socket.close(code=4401)
        return message

    async def send(message: Message) -> None:
        if message["type"] != "websocket.send":
            return
        kind = json.loads(message["text"])["type"]
        if failure == "close_before_read" and kind == "handshake":
            await socket.close(code=4401)
        if failure == "handshake_error" and kind == "handshake":
            raise RuntimeError("private diagnostic")
        if kind == "subscription_ack":
            if failure == "asgi_closed":
                raise RuntimeError(
                    "Unexpected ASGI message 'websocket.send', after sending 'websocket.close' "
                    "or response already completed."
                )
            if failure == "closed_transport":
                raise RuntimeError(
                    "unable to perform operation on <TCPTransport closed=True "
                    "reading=False 0x1234>; the handler is closed"
                )
            if failure == "internal_error":
                raise RuntimeError("private diagnostic")

    socket = WebSocket(
        {
            "type": "websocket",
            "headers": [],
            "query_string": b"",
            "client": ("127.0.0.1", 80),
        },
        receive=receive,
        send=send,
    )
    with caplog.at_level(logging.INFO, logger=ws.__name__):
        await ws.unified_websocket(socket)

    manager.disconnect.assert_called_once_with("connection")
    manager.unwatch_user_connection.assert_awaited_once_with(None)
    sessions.end_session.assert_awaited_once_with("session")
    errors = [
        r
        for r in caplog.records
        if r.name == ws.__name__ and r.levelno >= logging.ERROR
    ]
    if failure in {"close_before_read", "close_before_ack"}:
        manager.subscribe.assert_not_called()
    if failure in {"internal_error", "handshake_error"}:
        assert len(errors) == 1
        assert "RuntimeError" in errors[0].getMessage()
        assert "private diagnostic" not in caplog.text
        assert "send:" in errors[0].getMessage()
    else:
        assert not errors
        assert "disconnected" in caplog.text
