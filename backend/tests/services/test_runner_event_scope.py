"""Runner log routing with inert frames and in-memory recipients."""

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from preloop.api.endpoints import runners
from preloop.services import db_executor, execution_realtime
from preloop.services import websocket_manager as ws
from preloop.sync.services import event_bus

ACCOUNT, OTHER, FLOW, RUN = (str(UUID(int=n)) for n in range(1, 5))
FRAME = {
    "type": "agent_log_line",
    "execution_id": RUN,
    "flow_id": FLOW,
    "account_id": ACCOUNT,
    "persisted": True,
    "payload": {"line": 1},
}


@pytest.fixture
def scope(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Supply only an execution and its ordinary parent in this transaction."""
    db_session.execute(text("CREATE TEMP TABLE flow (id uuid, account_id uuid)"))
    db_session.execute(text("CREATE TEMP TABLE flow_execution (id uuid, flow_id uuid)"))
    db_session.execute(
        text("INSERT INTO pg_temp.flow VALUES (:flow, :account)"),
        {"flow": FLOW, "account": ACCOUNT},
    )
    db_session.execute(
        text("INSERT INTO pg_temp.flow_execution VALUES (:run, :flow)"),
        {"run": RUN, "flow": FLOW},
    )
    lookup = AsyncMock(side_effect=lambda operation: operation(db_session))
    monkeypatch.setattr(db_executor, "run_db_async", lookup)
    return lookup


@pytest.mark.asyncio
async def test_runner_scopes_before_publish_and_preserves_stamp(
    scope: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Build the live frame from persisted ownership, ignoring supplied scope."""
    publish = AsyncMock()
    monkeypatch.setattr(
        event_bus,
        "get_nats_client",
        AsyncMock(return_value=SimpleNamespace(publish=publish)),
    )
    stamp = AsyncMock(side_effect=lambda event: {**event, "seq": 7})
    monkeypatch.setattr(execution_realtime, "stamp_execution_event_async", stamp)
    await runners._publish_flow_update(
        RUN, {**FRAME, "account_id": OTHER, "flow_id": OTHER}
    )
    stamp.assert_awaited_once_with(FRAME)
    assert publish.await_args is not None
    subject, encoded = publish.await_args.args
    assert subject == f"flow-updates.{RUN}"
    assert json.loads(encoded) == {**FRAME, "seq": 7}
    await runners._publish_flow_update(OTHER, FRAME)
    scope.side_effect = RuntimeError()
    await runners._publish_flow_update(RUN, FRAME)
    publish.assert_awaited_once()


@pytest.mark.asyncio
async def test_runner_relay_checks_scope_once_before_fanout(
    scope: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing or inconsistent routing field must never widen the audience."""
    manager = ws.WebSocketManager()
    sinks = [AsyncMock() for _ in range(4)]
    for index, sink in enumerate(sinks):
        manager.active_connections[str(index)] = sink
    manager.connection_accounts.update({"0": ACCOUNT, "1": ACCOUNT, "2": OTHER})
    manager.subscribe("1", "flow_executions")
    handlers: dict[tuple[str, str], Any] = {}
    ready = asyncio.Event()

    async def subscribe(subject: str, queue: str, cb: Any) -> None:
        handlers[subject, queue] = cb
        if subject == "account-updates.*":
            ready.set()

    bus = SimpleNamespace(is_connected=True, subscribe=subscribe)
    monkeypatch.setattr(
        ws, "get_task_publisher", AsyncMock(return_value=SimpleNamespace(nc=bus))
    )
    persist = AsyncMock()
    monkeypatch.setattr(ws, "persist_execution_log", persist)
    consumer = asyncio.create_task(ws.nats_consumer(manager))
    try:
        await asyncio.wait_for(ready.wait(), 2)
        relay = handlers["flow-updates.*", ""]

        def frame(subject: str = f"flow-updates.{RUN}", **changes: Any) -> Any:
            return SimpleNamespace(
                subject=subject, data=json.dumps({**FRAME, **changes}).encode()
            )

        await relay(frame())
        scope.assert_awaited_once()
        assert [s.send_text.await_count for s in sinks] == [1, 1, 0, 0]
        for message in (
            frame(account_id=None),
            frame(account_id=OTHER),
            frame(flow_id=None),
            frame(flow_id=OTHER),
            frame(execution_id=None),
            frame(subject=f"flow-updates.{OTHER}"),
        ):
            await relay(message)
        await manager.broadcast_json(FRAME, OTHER)
        await manager.broadcast_json(FRAME)
        await manager.broadcast(json.dumps(FRAME), OTHER)
        scope.side_effect = RuntimeError()
        await relay(frame())
        assert [s.send_text.await_count for s in sinks] == [1, 1, 0, 0]

        store = handlers["flow-updates.*", "log-persisters"]
        await store(frame())
        persist.assert_not_awaited()
        await store(frame(account_id=None, persisted=False))
        persist.assert_awaited_once()
    finally:
        consumer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await consumer
