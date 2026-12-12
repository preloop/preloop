"""Windowed runner model transport: batching, credit, timings, compatibility.

One frame in flight made every streamed SSE line pay a full runner round
trip, so a 40-chunk reply over a 36 ms link took seconds. These tests pin the
windowed protocol and its compatibility with one-frame peers.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from preloop.services import runner_model_proxy as proxy


def _connection(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, AsyncMock]:
    send = AsyncMock()
    connection = proxy.RunnerModelConnection(
        SimpleNamespace(send_json=send), "account-1", "runner-1"
    )
    monkeypatch.setattr(connection, "_authorized", lambda raw: True)
    return connection, send


def _message(operation: str, **extra: Any) -> SimpleNamespace:
    raw = {"operation": operation, "request_id": "one", **extra}
    if operation == "start":
        raw["base_url"] = "http://localhost:11434/v1"
    return SimpleNamespace(
        data=json.dumps(raw).encode(), reply="inbox", respond=AsyncMock()
    )


def _reply(message: SimpleNamespace) -> dict[str, Any]:
    return json.loads(message.respond.call_args.args[0])


def _sent(send: AsyncMock) -> list[dict[str, Any]]:
    return [call.args[0] for call in send.call_args_list]


async def _start(connection: Any, send: AsyncMock) -> asyncio.Task[None]:
    """Start a request and wait until the relay has forwarded it."""
    task = asyncio.create_task(connection._request(_message("start")))
    while not send.called:
        await asyncio.sleep(0)
    return task


@pytest.mark.asyncio
async def test_relay_advertises_window_and_batches_queued_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, send = _connection(monkeypatch)
    start = await _start(connection, send)
    assert _sent(send)[0]["window"] == proxy.MODEL_WINDOW_FRAMES
    connection.response({"request_id": "one", "data": "data: 1"})
    await start
    # Frames the runner pushes while the gateway is busy wait in the relay.
    for index in (2, 3, 4):
        connection.response({"request_id": "one", "data": f"data: {index}"})
    message = _message("next", batch=True)
    await connection._request(message)
    frames = _reply(message)["frames"]
    assert [frame["data"] for frame in frames] == ["data: 2", "data: 3", "data: 4"]
    # Draining returns exactly the credit consumed, in one socket message.
    credit = _sent(send)[-1]
    assert credit["operation"] == "next" and credit["credit"] == 3
    await connection.close()


@pytest.mark.asyncio
async def test_unbatched_gateway_still_gets_one_frame_per_pull(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, send = _connection(monkeypatch)
    start = await _start(connection, send)
    connection.response({"request_id": "one", "data": "data: 1"})
    await start
    connection.response({"request_id": "one", "data": "data: 2"})
    connection.response({"request_id": "one", "data": "data: [DONE]", "done": True})
    first, second = _message("next"), _message("next")
    await connection._request(first)
    await connection._request(second)
    assert _reply(first) == {"request_id": "one", "data": "data: 2"}
    assert _reply(second)["done"] is True
    assert _sent(send)[-1]["operation"] == "cancel"
    assert not connection.active


@pytest.mark.asyncio
async def test_one_frame_runner_gets_credit_as_each_frame_drains(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A runner that ignores `window` sends only after each `next`."""
    connection, send = _connection(monkeypatch)
    start = await _start(connection, send)
    connection.response({"request_id": "one", "data": "data: 1"})
    await start
    assert _sent(send)[-1] == {
        "type": "model_request",
        "operation": "next",
        "request_id": "one",
        "credit": 1,
    }
    pull = asyncio.create_task(connection._request(_message("next", batch=True)))
    await asyncio.sleep(0)
    assert not pull.done()  # Waits for the runner, not a busy loop.
    connection.response({"request_id": "one", "data": "data: 2"})
    await pull
    await connection.close()


@pytest.mark.asyncio
async def test_frames_beyond_the_window_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, send = _connection(monkeypatch)
    start = await _start(connection, send)
    connection.response({"request_id": "one", "data": "data: 0"})
    await start
    for index in range(proxy.MODEL_WINDOW_FRAMES + 1):
        connection.response({"request_id": "one", "data": f"data: {index}"})
    message = _message("next", batch=True)
    await connection._request(message)
    frames = _reply(message)["frames"]
    assert frames == [{"status": 502, "error": "runner_proxy_error", "done": True}]
    assert not connection.active


@pytest.mark.asyncio
async def test_deadline_outranks_frames_still_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, send = _connection(monkeypatch)
    start = await _start(connection, send)
    connection.response({"request_id": "one", "data": "data: 1"})
    await start
    message = _message("next", batch=True)
    pull = asyncio.create_task(connection._request(message))
    await asyncio.sleep(0)
    # A frame lands, but the total deadline fires before the pull wakes.
    state = connection.active["one"]
    connection.response({"request_id": "one", "data": "data: late"})
    assert state.queue
    await connection._abort("one", "total")
    await pull
    reply = _reply(message)
    assert reply["error"] == "runner_proxy_timeout"
    assert reply["timeout"] == "total"
    await connection.close()


@pytest.mark.asyncio
async def test_relay_reports_hop_timings_once_and_sanitizes_runner_timings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, send = _connection(monkeypatch)
    message = _message("start")
    start = asyncio.create_task(connection._request(message))
    while not send.called:
        await asyncio.sleep(0)
    connection.response(
        {
            "request_id": "one",
            "data": "data: 1",
            "timings": {
                "upstream_headers_ms": 1.25,
                "upstream_first_byte_ms": float("nan"),
                "upstream_end_ms": -1,
                "secret": "dropped",
            },
        }
    )
    await start
    first = _reply(message)
    assert first["timings"] == {"upstream_headers_ms": 1.2}
    assert set(first["relay_timings"]) == {"relay_authorize_ms", "relay_dispatch_ms"}
    connection.response({"request_id": "one", "data": "data: 2"})
    later = _message("next", batch=True)
    await connection._request(later)
    assert "relay_timings" not in _reply(later)["frames"][0]
    await connection.close()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, {}),
        ("x", {}),
        ({"upstream_end_ms": True}, {}),
        ({"upstream_end_ms": float("inf")}, {}),
        ({"upstream_end_ms": 12}, {"upstream_end_ms": 12.0}),
    ],
)
def test_sanitize_runner_timings(value: Any, expected: dict[str, float]) -> None:
    assert proxy.sanitize_runner_timings(value) == expected


def _model() -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        account_id=uuid4(),
        runner_id=uuid4(),
        api_endpoint="http://localhost:11434/v1",
    )


def _chunk(text: str) -> str:
    return "data: " + json.dumps(
        {
            "id": "example-completion",
            "model": "example",
            "choices": [{"index": 0, "delta": {"content": text}}],
        }
    )


def test_stream_reads_a_batch_with_one_round_trip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timings: list[dict[str, Any]] = []
    stream = proxy.RunnerModelStream(
        _model(), {"model": "example", "stream": True}, on_timings=timings.append
    )
    rpc = AsyncMock(
        side_effect=[
            {
                "status": 200,
                "data": _chunk("a"),
                "relay_timings": {"relay_authorize_ms": 2.0, "relay_dispatch_ms": 3},
                "timings": {"upstream_headers_ms": 1.0},
            },
            {
                "frames": [
                    {"status": 200, "data": _chunk("b")},
                    {"status": 200, "data": _chunk("c")},
                    {
                        "status": 200,
                        "data": "data: [DONE]",
                        "done": True,
                        "timings": {"upstream_end_ms": 9.5},
                    },
                ]
            },
        ]
    )
    monkeypatch.setattr(stream, "_rpc", rpc)
    text = [chunk.choices[0].delta.content for chunk in stream]
    assert text == ["a", "b", "c"]
    assert [call.args[0]["operation"] for call in rpc.call_args_list] == [
        "start",
        "next",
    ]
    assert rpc.call_args_list[1].args[0]["batch"] is True
    assert "window" not in rpc.call_args_list[0].args[0]
    assert len(timings) == 1
    recorded = timings[0]
    assert recorded["round_trips"] == 2 and recorded["frames"] == 4
    assert recorded["relay_authorize_ms"] == 2.0
    assert recorded["upstream_headers_ms"] == 1.0
    assert recorded["upstream_end_ms"] == 9.5
    assert recorded["transport_total_ms"] >= recorded["first_reply_ms"]


def test_error_frame_inside_a_batch_raises_after_earlier_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from preloop.services.model_gateway_errors import ModelGatewayAPIError

    stream = proxy.RunnerModelStream(_model(), {"model": "example", "stream": True})
    monkeypatch.setattr(
        stream,
        "_rpc",
        AsyncMock(
            return_value={
                "frames": [
                    {"status": 200, "data": _chunk("a")},
                    {"status": 504, "error": "runner_proxy_timeout", "done": True},
                ]
            }
        ),
    )
    assert next(stream).choices[0].delta.content == "a"
    with pytest.raises(ModelGatewayAPIError) as error:
        next(stream)
    assert error.value.code == "runner_proxy_timeout"
    assert stream.closed


def test_gateway_records_runner_timings_with_dispatch_hop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from preloop.services.model_gateway_auth import ModelGatewayAuthContext
    from preloop.services.openai_gateway import OpenAIGatewayService

    auth = ModelGatewayAuthContext(
        token="test", user=SimpleNamespace(id=uuid4(), account_id=uuid4())
    )
    service = OpenAIGatewayService(MagicMock(), auth, upstream_backend=MagicMock())
    service._begin_request_accounting()
    model = SimpleNamespace(
        endpoint_type="runner",
        runner_id=uuid4(),
        model_identifier="example-model",
        provider_name="openai",
    )
    monkeypatch.setattr(
        service, "_optimize_request_context", lambda **kwargs: (kwargs["messages"], {})
    )

    def dispatch(*args: Any, on_timings: Any, **kwargs: Any) -> str:
        on_timings({"round_trips": 1, "frames": 1, "first_reply_ms": 40.0})
        return "response"

    monkeypatch.setattr(proxy, "runner_completion", dispatch)
    service._call_litellm(
        model,
        messages=[{"role": "user", "content": "Hello"}],
        payload={},
        provider="openai",
        purpose="summary",
    )
    timings = service._runner_timings
    assert timings is not None
    assert timings["first_reply_ms"] == 40.0
    assert isinstance(timings["gateway_dispatch_ms"], float)
    # The next request starts with nothing recorded.
    service._begin_request_accounting()
    assert service._runner_timings is None


@pytest.mark.asyncio
async def test_scheduled_expiry_outranks_a_frame_landing_in_the_same_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, send = _connection(monkeypatch)
    start = await _start(connection, send)
    connection.response({"request_id": "one", "data": "data: 1"})
    await start
    message = _message("next", batch=True)
    pull = asyncio.create_task(connection._request(message))
    await asyncio.sleep(0)
    # The loop's expiry timer fires, then a frame wakes the blocked pull
    # before the abort task has run.
    connection._schedule_expiry("one")
    connection.response({"request_id": "one", "data": "data: late"})
    await pull
    reply = _reply(message)
    assert reply["error"] == "runner_proxy_timeout"
    assert reply["timeout"] == "total"
    assert not connection.active
    await connection.close()


@pytest.mark.asyncio
async def test_disconnect_outranks_a_queued_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, send = _connection(monkeypatch)
    start = await _start(connection, send)
    connection.response({"request_id": "one", "data": "data: 1"})
    await start
    message = _message("next", batch=True)
    pull = asyncio.create_task(connection._request(message))
    await asyncio.sleep(0)
    connection.response({"request_id": "one", "data": "data: queued"})
    await connection.close()
    await pull
    replies = [json.loads(call.args[0]) for call in message.respond.call_args_list]
    assert replies and all(reply["error"] == "runner_offline" for reply in replies)


@pytest.mark.asyncio
async def test_batch_stops_at_the_byte_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(proxy, "MAX_BATCH_BYTES", 300)
    connection, send = _connection(monkeypatch)
    start = await _start(connection, send)
    connection.response({"request_id": "one", "data": "data: 0"})
    await start
    for index in range(1, 6):
        connection.response({"request_id": "one", "data": "data: " + "x" * 100})
    message = _message("next", batch=True)
    await connection._request(message)
    frames = _reply(message)["frames"]
    assert 1 < len(frames) < 5
    assert len(json.dumps(frames)) <= 300 + 200
    assert _sent(send)[-1]["credit"] == len(frames)
    await connection.close()


def test_window_overflow_reaches_the_client_as_its_own_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from preloop.services.model_gateway_errors import ModelGatewayAPIError

    stream = proxy.RunnerModelStream(_model(), {"model": "example", "stream": True})
    monkeypatch.setattr(
        stream,
        "_rpc",
        AsyncMock(
            return_value={"status": 502, "error": "runner_proxy_error", "done": True}
        ),
    )
    with pytest.raises(ModelGatewayAPIError) as error:
        next(stream)
    assert error.value.code == "runner_proxy_error"
