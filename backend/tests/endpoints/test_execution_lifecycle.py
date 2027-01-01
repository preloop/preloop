"""Bounded lifecycle stream and snapshot ordering, without external services."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable, Coroutine
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import WebSocketDisconnect
from nats.aio.client import Client
from nats.aio.subscription import Subscription

from preloop.api.endpoints import websockets as ws
from preloop.services.execution_realtime import MAX_LIFECYCLE_BYTES, lifecycle_event
from preloop.sync.services import event_bus as event_bus_module

Callback = Callable[[SimpleNamespace], Coroutine[Any, Any, None]]


def socket() -> MagicMock:
    """Create an authenticated socket without live credentials or traffic."""
    user = SimpleNamespace(account_id=uuid4(), id=uuid4(), username="owner")
    result = MagicMock()
    result.scope = {"state": {"user": user}}
    result.accept = AsyncMock()
    result.close = AsyncMock()
    result.send_json = AsyncMock()
    result.send_text = AsyncMock()
    result.query_params = {}
    return result


def bus() -> MagicMock:
    """Mock NATS with a real async subscription boundary."""
    result = MagicMock()
    result.connect = AsyncMock()
    result.close = AsyncMock()
    result.nc.flush = AsyncMock()
    result.nc.subscribe = AsyncMock(return_value=MagicMock(unsubscribe=AsyncMock()))
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event_type,seq",
    [("status_update", 5), ("model_gateway_call", 3), ("agent_log_line", 6)],
)
async def test_execution_socket_sends_snapshot_after_subscribe(
    event_type: str, seq: int
) -> None:
    client, event_bus = socket(), bus()
    execution_id = uuid4()
    order = []
    callback_task = None
    snapshot = {
        "type": "snapshot",
        "execution_id": str(execution_id),
        "flow_id": str(uuid4()),
        "seq": 4,
        "status": "STOPPED",
        "agent_session_reference": "run-1",
        "start_time": "2026-10-28T10:00:00+00:00",
        "end_time": "2026-10-28T10:01:00+00:00",
        "stop_requested_at": "2026-10-28T10:00:59+00:00",
        "stop_confirmed_at": "2026-10-28T10:01:00+00:00",
    }

    async def subscribe(subject: str, cb: Callback) -> MagicMock:
        nonlocal callback_task
        order.append("subscribed")
        callback_task = asyncio.create_task(
            cb(
                SimpleNamespace(
                    subject=subject,
                    data=json.dumps(
                        {
                            "type": event_type,
                            "account_id": str(client.scope["state"]["user"].account_id),
                            "flow_id": snapshot["flow_id"],
                            "execution_id": str(execution_id),
                            "seq": seq,
                            "payload": {"status": "STOPPED"},
                        }
                    ).encode(),
                )
            )
        )
        await asyncio.sleep(0)
        return MagicMock(unsubscribe=AsyncMock())

    async def load(operation: object) -> object:
        if not order:
            return client.scope["state"]["user"].account_id
        order.append("snapshot_read")
        assert callback_task is not None and not callback_task.done()
        return snapshot

    async def receive() -> None:
        assert callback_task is not None
        await callback_task
        if event_type == "agent_log_line":
            relay = event_bus.nc.subscribe.await_args.kwargs["cb"]
            event = client.send_json.await_args.args[0]
            for field in ("execution_id", "flow_id", "account_id"):
                frame = {**event, field: str(uuid4())}
                await relay(
                    SimpleNamespace(
                        subject=f"flow-updates.{execution_id}",
                        data=json.dumps(frame).encode(),
                    )
                )
        raise WebSocketDisconnect()

    event_bus.nc.subscribe.side_effect = subscribe
    client.receive_json = receive
    with (
        patch.object(ws, "EventBus", return_value=event_bus),
        patch.object(ws, "run_db_async", load),
        patch.object(ws.ExecutionRecipient, "delivery", return_value=ws.Delivery.FULL),
        patch.object(
            ws,
            "delivery_scope",
            return_value=ws.EventScope(execution_id, UUID(str(snapshot["flow_id"]))),
        ),
    ):
        await ws.flow_execution_websocket(client, execution_id)
    assert order == ["subscribed", "snapshot_read"]
    assert [call.args[0]["type"] for call in client.send_json.call_args_list] == [
        "connected",
        "snapshot",
        event_type,
    ]
    assert client.send_json.call_args_list[1].args[0] == snapshot
    event_bus.nc.flush.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("revoked", [False, True])
async def test_flow_stream_filters_before_send_and_rechecks_permission(
    revoked: bool,
) -> None:
    client, event_bus = socket(), bus()
    flow_id = uuid4()
    account_id = client.scope["state"]["user"].account_id
    handler: Callback | None = None
    execution = uuid4()
    reads = AsyncMock(return_value=True)
    decision = AsyncMock(return_value=ws.Delivery.DROP if revoked else ws.Delivery.FULL)

    async def subscribe(subject: str, cb: Callback, **kwargs: object) -> MagicMock:
        nonlocal handler
        handler = cb
        assert subject == "flow-updates.*"
        return MagicMock(unsubscribe=AsyncMock())

    async def receive() -> None:
        assert handler is not None
        base = {
            "flow_id": str(flow_id),
            "account_id": str(account_id),
            "execution_id": str(execution),
            "type": "status_update",
            "seq": 200,
            "lifecycle_seq": 2,
            "payload": {
                "status": "RUNNING",
                "line": "private" * 10000,
                "agent_session_reference": "😀" * 30000,
            },
        }
        for changes in (
            {"account_id": str(uuid4())},
            {"flow_id": str(uuid4())},
            {"account_id": None},
            {"type": "agent_log_line"},
            {},
        ):
            await handler(
                SimpleNamespace(
                    subject=f"flow-updates.{execution}",
                    data=json.dumps({**base, **changes}).encode(),
                )
            )
        if revoked:
            # A queued event must not authorize again after revocation, and
            # an idle receive must be cancelled without waiting sixty seconds.
            await handler(
                SimpleNamespace(
                    subject=f"flow-updates.{execution}", data=json.dumps(base).encode()
                )
            )
            await asyncio.Event().wait()
        # Delivery runs beside this read, as it does on a live connection.
        async with asyncio.timeout(5):
            while not client.send_text.await_count:
                await asyncio.sleep(0)
        raise WebSocketDisconnect()

    event_bus.nc.subscribe.side_effect = subscribe
    client.receive_text = receive
    with (
        patch.object(ws, "EventBus", return_value=event_bus),
        patch.object(ws, "run_db_async", reads),
        patch.object(
            ws, "delivery_scope", return_value=ws.EventScope(execution, flow_id)
        ),
        patch.object(ws.ExecutionRecipient, "delivery", decision),
    ):
        await ws.flow_lifecycle_websocket(client, flow_id)
        # A queued callback cannot outlive an ordinary client disconnect.
        assert handler is not None
        await handler(
            SimpleNamespace(
                subject=f"flow-updates.{execution}",
                data=json.dumps(
                    {
                        "execution_id": str(execution),
                        "flow_id": str(flow_id),
                        "account_id": str(account_id),
                        "type": "status_update",
                    }
                ).encode(),
            )
        )
    # Wrong scope and log frames never reauthorize or send.
    reads.assert_awaited_once()
    decision.assert_awaited_once()
    if revoked:
        client.send_text.assert_not_called()
        client.close.assert_awaited_once_with(code=1008)
    else:
        client.send_text.assert_awaited_once()
        encoded = client.send_text.call_args.args[0]
        assert len(encoded.encode()) <= MAX_LIFECYCLE_BYTES
        event = json.loads(encoded)
        assert event["seq"] == 2
        assert event["sequence_domain"] == "lifecycle"
        assert "private" not in encoded
        assert "line" not in event["payload"]


@pytest.mark.asyncio
async def test_flow_stream_unauthorized_never_subscribes() -> None:
    client, event_bus = socket(), bus()
    with (
        patch.object(ws, "EventBus", return_value=event_bus),
        patch.object(ws, "run_db_async", AsyncMock(return_value=False)),
    ):
        await ws.flow_lifecycle_websocket(client, uuid4())
    event_bus.connect.assert_not_called()
    client.close.assert_awaited_once_with(code=1008)


def test_lifecycle_projection_uses_filtered_domain_and_withholds_unknown_fields() -> (
    None
):
    assert lifecycle_event({"type": "tool_call", "lifecycle_seq": 1}) is None
    event = lifecycle_event(
        {
            "type": "status_update",
            "seq": 700,
            "lifecycle_seq": 2,
            "payload": {"status": "RUNNING", "result": "secret"},
        }
    )
    assert event == {
        "type": "status_update",
        "seq": 2,
        "sequence_domain": "lifecycle",
        "payload": {"status": "RUNNING"},
    }


@pytest.mark.asyncio
async def test_runner_and_gateway_publishers_preserve_shared_cursor() -> None:
    """Both API-side publishers stamp exactly once before encoding."""
    from preloop.api.endpoints.runners import _publish_flow_update
    from preloop.services.model_gateway_events import ModelGatewayEventEmitter

    nc = MagicMock(publish=AsyncMock())
    execution_id = str(uuid4())
    runner = {"type": "agent_log_line", "payload": {"line": "synthetic"}}
    gateway = {
        "execution_id": execution_id,
        "type": "model_gateway_call",
        "payload": {},
    }
    with (
        patch(
            "preloop.services.realtime_visibility.execution_scope",
            AsyncMock(return_value=(str(uuid4()), str(uuid4()))),
        ),
        patch(
            "preloop.sync.services.event_bus.get_nats_client",
            AsyncMock(return_value=nc),
        ),
        patch(
            "preloop.services.execution_realtime.stamp_execution_event_async",
            AsyncMock(side_effect=lambda e: {**e, "seq": 41}),
        ) as async_stamp,
        patch(
            "preloop.services.execution_realtime.stamp_execution_event",
            side_effect=lambda e: {**e, "seq": 42},
        ) as sync_stamp,
        patch("preloop.services.model_gateway_events.publish_realtime") as publish,
    ):
        await _publish_flow_update(execution_id, runner)
        ModelGatewayEventEmitter(MagicMock())._publish_to_nats(gateway)
    async_stamp.assert_awaited_once()
    sync_stamp.assert_called_once()
    assert json.loads(nc.publish.call_args.args[1])["seq"] == 41
    assert json.loads(publish.call_args.args[1])["seq"] == 42


def test_lifecycle_recovery_checks_permission_before_read() -> None:
    from fastapi import HTTPException

    with (
        patch.object(ws, "ensure_permission_in_oss", side_effect=HTTPException(403)),
        patch.object(ws.crud_realtime, "lifecycle_snapshot") as read,
    ):
        with pytest.raises(HTTPException) as error:
            ws.get_execution_lifecycle(
                uuid4(), socket().scope["state"]["user"], MagicMock()
            )
    assert error.value.status_code == 403
    read.assert_not_called()


@pytest.mark.asyncio
async def test_inventory_failure_withholds_output_and_requests_recovery() -> None:
    from preloop.services import execution_realtime

    event = {
        "type": "status_update",
        "execution_id": str(uuid4()),
        "seq": 999,
        "lifecycle_seq": 999,
        "payload": {"status": "STOPPED"},
    }
    with (
        patch.object(
            execution_realtime,
            "run_db_sync",
            side_effect=RuntimeError("db unavailable"),
        ),
        patch.object(
            execution_realtime,
            "run_db_async",
            AsyncMock(side_effect=RuntimeError("db unavailable")),
        ),
    ):
        for result in [
            execution_realtime.stamp_execution_event(event),
            await execution_realtime.stamp_execution_event_async(event),
        ]:
            assert "payload" not in result
            assert result["resync_required"] is True
            assert "seq" not in result and "lifecycle_seq" not in result
            projected = execution_realtime.lifecycle_event(result)
            assert projected["resync_required"] is True
            assert "seq" not in projected


@pytest.mark.asyncio
async def test_cursor_failure_preserves_already_masked_output() -> None:
    """Sequence storage failure does not discard safely normalized output."""
    from preloop.services import execution_realtime
    from preloop.utils.execution_credentials import CredentialMasker

    token = "synthetic-output-credential-123456789"
    event = {
        "type": "agent_log_line",
        "execution_id": str(uuid4()),
        "seq": 999,
        "payload": {"line": token},
    }
    db = MagicMock()
    with (
        patch.object(execution_realtime, "run_db_sync", side_effect=lambda fn: fn(db)),
        patch.object(
            execution_realtime, "run_db_async", AsyncMock(side_effect=lambda fn: fn(db))
        ),
        patch(
            "preloop.models.crud.execution_credentials.for_execution",
            return_value=CredentialMasker.from_values([token]),
        ),
        patch.object(
            execution_realtime.crud_realtime,
            "allocate_sequence",
            side_effect=RuntimeError("cursor unavailable"),
        ),
    ):
        for result in [
            execution_realtime.stamp_execution_event(event),
            await execution_realtime.stamp_execution_event_async(event),
        ]:
            assert result["payload"] == {"line": "[REDACTED]"}
            assert result["resync_required"] is True
            assert "seq" not in result


def test_lifecycle_recovery_runs_synchronously_and_preserves_domain() -> None:
    """FastAPI dispatches this session-owning handler on its worker threadpool."""
    import inspect

    assert not inspect.iscoroutinefunction(ws.get_execution_lifecycle)
    snapshot = {
        "flow_id": uuid4(),
        "seq": 19,
        "lifecycle_seq": 4,
        "sequence_domain": "execution",
    }
    with (
        patch.object(ws, "ensure_permission_in_oss"),
        patch("preloop.services.member_scope.ensure_execution_visible"),
        patch.object(ws.crud_realtime, "lifecycle_snapshot", return_value=snapshot),
    ):
        result = ws.get_execution_lifecycle(
            uuid4(), socket().scope["state"]["user"], MagicMock(), "lifecycle"
        )
    assert result["seq"] == 4
    assert result["sequence_domain"] == "lifecycle"


class LiveSocket:
    """Run the flow lifecycle socket on the real NATS client, without a broker.

    Messages enter where the client parses them off the wire, so its buffer
    limits and its slow-consumer callback are the real ones.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.client = socket()
        self.client.send_text = AsyncMock(
            side_effect=lambda text: self.sent.append(json.loads(text))
        )
        self.sent: list[dict[str, Any]] = []
        self.flow_id = uuid4()
        self.account_id = self.client.scope["state"]["user"].account_id
        self.stored = {}
        self.deliverable = asyncio.Event()
        self.deliverable.set()
        self.closing = asyncio.Event()
        self.bus = event_bus_module.EventBus()
        self.nats = Client()
        self.nats._error_cb = self.bus._error_cb
        self.nats._send_subscribe = AsyncMock()  # type: ignore[method-assign]
        self.nats._send_unsubscribe = AsyncMock()  # type: ignore[method-assign]
        self.nats.flush = AsyncMock()  # type: ignore[method-assign]
        self.bus.connect = AsyncMock()  # type: ignore[method-assign]
        self.bus.close = AsyncMock()  # type: ignore[method-assign]
        self.bus.nc = self.nats
        self.nats._status = Client.CONNECTED
        self.reads = AsyncMock(side_effect=self.read)
        self.client.receive_text = self.receive
        monkeypatch.setattr(event_bus_module, "_slow_consumer_windows", {})
        monkeypatch.setattr(ws, "EventBus", lambda: self.bus)
        monkeypatch.setattr(ws, "run_db_async", self.reads)
        monkeypatch.setattr(ws, "delivery_scope", self.scope)
        monkeypatch.setattr(ws.ExecutionRecipient, "delivery", self.delivery)
        monkeypatch.setattr(
            ws.realtime_visibility, "execution_scope", lambda _db, run: self.owner(run)
        )

    def owner(self, run: UUID) -> tuple[UUID, UUID] | None:
        """Return the stored account and flow of a run."""
        return self.stored.get(run)

    async def read(self, operation: Callable[[Any], Any]) -> Any:
        """Allow the connection, then run the socket's stored reads."""
        return True if self.reads.await_count == 1 else operation(None)

    async def scope(self, data: dict, _account: str) -> Any:
        """Resolve an ordinary event of the viewer's flow."""
        return ws.EventScope(UUID(data["execution_id"]), UUID(data["flow_id"]))

    async def delivery(self, _scope: Any) -> Any:
        """Authorize after whatever delay the test sets."""
        await self.deliverable.wait()
        return ws.Delivery.FULL

    async def receive(self) -> str:
        """Stay connected until the test closes."""
        await self.closing.wait()
        raise WebSocketDisconnect()

    @property
    def subscription(self) -> Subscription:
        """The one subscription of this socket."""
        [found] = self.nats._subs.values()
        return found

    async def publish(self, run: UUID, event: dict[str, Any]) -> None:
        """Hand one broker message to the client."""
        data = json.dumps({"execution_id": str(run), **event}).encode()
        await self.nats._process_msg(
            next(iter(self.nats._subs)), f"flow-updates.{run}".encode(), b"", data, None
        )

    async def update(self, run: UUID, seq: int, **extra: Any) -> None:
        """Publish a transition of the viewer's flow."""
        await self.publish(
            run,
            {
                "type": "status_update",
                "flow_id": str(self.flow_id),
                "account_id": str(self.account_id),
                "lifecycle_seq": seq,
                "payload": {"status": "RUNNING", **extra},
            },
        )

    async def foreign(self, run: UUID, size: int) -> None:
        """Publish bulk output of another account."""
        await self.publish(
            run,
            {
                "type": "agent_log_line",
                "flow_id": str(uuid4()),
                "account_id": str(uuid4()),
                "payload": {"line": "x" * size},
            },
        )

    async def until(self, condition: Callable[[], object]) -> None:
        """Let the socket work until a condition holds."""
        async with asyncio.timeout(5):
            while not condition():
                await asyncio.sleep(0)

    async def settle(self) -> None:
        """Let every ready task run."""
        for _ in range(50):
            await asyncio.sleep(0)


@pytest_asyncio.fixture
async def live(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LiveSocket]:
    """Connect one viewer and disconnect it afterwards."""
    viewer = LiveSocket(monkeypatch)
    task = asyncio.create_task(
        ws.flow_lifecycle_websocket(viewer.client, viewer.flow_id)
    )
    await viewer.until(lambda: viewer.client.send_json.await_count)
    yield viewer
    viewer.closing.set()
    await task


BIG = 600 * 1024


@pytest.mark.asyncio
async def test_overflow_tells_the_viewer_to_resync_the_lost_run(
    live: LiveSocket, caplog: pytest.LogCaptureFixture
) -> None:
    """A dropped transition becomes one resync request and a warning."""
    run = uuid4()
    live.stored[run] = (live.account_id, live.flow_id)
    # No turn of the loop between them: the second does not fit the buffer.
    await live.foreign(uuid4(), BIG)
    await live.update(run, 7, result="y" * BIG)
    await live.update(run, 8, result="y" * BIG)
    await live.until(lambda: live.sent)
    await live.settle()

    assert live.sent == [
        {
            "type": "status_update",
            "execution_id": str(run),
            "flow_id": str(live.flow_id),
            "resync_required": True,
            "sequence_domain": "lifecycle",
            "payload": {},
        }
    ]
    [record] = [row for row in caplog.records if "SlowConsumer" in row.getMessage()]
    assert record.levelno == logging.WARNING
    assert "consumer_family=flow_lifecycle" in record.getMessage()


@pytest.mark.asyncio
async def test_overflow_by_another_flow_reveals_nothing_to_the_viewer(
    live: LiveSocket,
) -> None:
    """A run of another flow or account is not named, and the stream goes on."""
    other_flow, unknown, run = uuid4(), uuid4(), uuid4()
    live.stored[other_flow] = (live.account_id, uuid4())
    live.stored[unknown] = (uuid4(), uuid4())
    await live.foreign(uuid4(), BIG)
    await live.foreign(other_flow, BIG)
    await live.foreign(unknown, BIG)
    await live.settle()
    await live.update(run, 1)
    await live.until(lambda: live.sent)

    assert [(row["execution_id"], row["seq"]) for row in live.sent] == [(str(run), 1)]


@pytest.mark.asyncio
async def test_slow_delivery_does_not_leave_bulk_in_the_buffer(
    live: LiveSocket, caplog: pytest.LogCaptureFixture
) -> None:
    """Unrelated output is discarded while an authorization read is slow."""
    live.deliverable.clear()
    run = uuid4()
    await live.update(run, 1)
    for _ in range(10):
        await live.foreign(uuid4(), BIG)
        await live.settle()
        assert live.subscription.pending_bytes == 0
    await live.update(run, 2)
    await live.settle()
    live.deliverable.set()
    await live.until(lambda: len(live.sent) == 2)

    assert [row["seq"] for row in live.sent] == [1, 2]
    assert not any("SlowConsumer" in row.getMessage() for row in caplog.records)


@pytest.mark.asyncio
async def test_viewer_behind_its_own_backlog_is_told_to_resync(
    live: LiveSocket,
) -> None:
    """The viewer's own queue has the same bound and the same recovery."""
    live.deliverable.clear()
    run = uuid4()
    live.stored[run] = (live.account_id, live.flow_id)
    for seq in range(300):
        await live.update(run, seq)
        await live.settle()
    live.deliverable.set()
    await live.until(lambda: len(live.sent) == 258)
    await live.settle()

    # One was being delivered and 256 were queued when the rest were dropped.
    assert [row["seq"] for row in live.sent if "seq" in row] == list(range(257))
    assert [row.get("resync_required") for row in live.sent].count(True) == 1


@pytest.mark.asyncio
async def test_failed_resync_read_ends_the_stream(live: LiveSocket) -> None:
    """The viewer reads the state on reconnect instead of missing the update."""
    await live.foreign(uuid4(), BIG)
    live.reads.side_effect = RuntimeError("db unavailable")
    await live.foreign(uuid4(), BIG)
    await live.until(lambda: live.client.close.await_count)

    live.client.close.assert_awaited_once_with(code=1011)
