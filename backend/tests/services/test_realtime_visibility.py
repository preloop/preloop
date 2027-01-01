"""Synthetic account-event publication and recipient boundaries."""

import asyncio
import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest

from preloop.api.endpoints import websockets
from preloop.models import models
from preloop.models.crud import realtime_visibility as crud
from preloop.services import realtime_visibility as visibility
from preloop.services.account_realtime import build_account_event, emit_account_event
from preloop.services.execution_event_cost import Delivery
from preloop.services.websocket_manager import SessionStreamFilter, WebSocketManager
from preloop.sync.services.realtime_publisher import RealtimePublisher

ACCOUNT, FLOW, RUN, SESSION = (uuid4() for _ in range(4))


def _bind(
    manager: WebSocketManager, key: str, decision: Delivery = Delivery.FULL
) -> None:
    """Isolate routing queries from the independent permission reads."""
    manager.execution_recipients[key] = MagicMock(
        account_id=ACCOUNT, delivery=AsyncMock(return_value=decision)
    )


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> Iterator[MagicMock]:
    """Run real scope checks off-loop against an isolated mock session."""
    db = MagicMock()
    monkeypatch.setattr(
        "preloop.services.db_executor.get_db_session", lambda: iter([db])
    )
    db.execute.return_value.one_or_none.return_value = None
    db.execute.return_value.mappings.return_value.one_or_none.return_value = {
        "session_source_type": "flow_execution",
        "session_source_id": f"{RUN}:generation",
    }
    # Unrelated work on the process-wide pool can exhaust the publisher's
    # scope-check timeout before this test's mocked lookup starts.
    with ThreadPoolExecutor(max_workers=1) as executor:
        monkeypatch.setattr("preloop.services.db_executor._db_executor", executor)
        yield db


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "topic,kind,fields",
    [
        (
            "runtime_sessions",
            "runtime_session_created",
            {"runtime_session_id": str(SESSION)},
        ),
        ("runtime_sessions", "runtime_session_updated", {"execution_id": str(RUN)}),
        ("runtime_sessions", "runtime_session_ended", {"flow_id": str(FLOW)}),
        (
            "audit",
            "audit_event",
            {
                "payload": {
                    "action": "runtime_session_created",
                    "flow_execution_id": str(RUN),
                }
            },
        ),
        (
            "audit",
            "audit_event",
            {
                "payload": {
                    "action": "runtime_session_ended",
                    "runtime_session_id": str(SESSION),
                }
            },
        ),
        (
            "gateway_activity",
            "model_gateway_request_started",
            {"runtime_session_id": str(SESSION)},
        ),
        (
            "gateway_activity",
            "model_gateway_call",
            {
                "payload": {
                    "runtime_principal": {"type": "flow_execution", "id": str(RUN)}
                }
            },
        ),
        ("budget_health", "budget_health_updated", {"execution_id": str(RUN)}),
        (
            "managed_agents",
            "managed_agent_updated",
            {
                "payload": {
                    "session_source_type": "flow_execution",
                    "session_source_id": f"{RUN}:client",
                }
            },
        ),
        (
            "session_progress",
            "managed_agent_session_progress",
            {"payload": {"runtime_session_id": str(SESSION)}},
        ),
        (
            "code_activity",
            "code_activity",
            {"payload": {"flow_ids": [str(FLOW), str(uuid4())]}},
        ),
        (
            "runners",
            "runner_updated",
            {"payload": {"running_execution_ids": [str(RUN)]}},
        ),
        ("flow_executions", "model_gateway_call", {"execution_id": str(RUN)}),
        ("activity", "status_update", {"execution_id": str(RUN)}),
        ("approvals", "approval_created", {"execution_id": str(RUN)}),
    ],
)
async def test_no_private_copies(
    database: MagicMock, topic: str, kind: str, fields: dict
) -> None:
    """A queued frame never leaves for old readers or reaches a local socket."""
    event = build_account_event(
        account_id=str(ACCOUNT), topic=topic, event_type=kind, **fields
    )
    event["payload"].update(builtin_agent=False, owner_user_id="owner", public=True)
    sink = SimpleNamespace(is_closed=False, publish=AsyncMock())
    publisher = RealtimePublisher()
    publisher.start(lambda: sink)
    try:
        with patch(
            "preloop.sync.services.realtime_publisher.realtime_publisher", publisher
        ):
            emit_account_event(event)
            if topic == "flow_executions":
                publisher.submit(f"flow-updates.{RUN}", json.dumps(event).encode())
        # Wait for the worker to classify every frame before bounded shutdown.
        async with asyncio.timeout(10):
            while publisher.pending[0]:
                await asyncio.sleep(0.01)
    finally:
        await publisher.stop()
    assert publisher.stats.submitted == (2 if topic == "flow_executions" else 1)
    assert publisher.stats.dropped == {"event_scope": publisher.stats.submitted}
    sink.publish.assert_not_awaited()

    manager = WebSocketManager()
    clients = [AsyncMock() for _ in range(4)]
    for index, socket in enumerate(clients):
        key = await manager.connect_with_account(
            socket, str(uuid4() if index == 3 else ACCOUNT)
        )
        manager.connection_users[key] = "owner" if index == 0 else "peer"
        manager.approval_visibility[key] = True
        _bind(manager, key)
        if index == 1:
            manager.subscribe(key, topic)
        if index == 2:
            manager.session_streams[key] = SessionStreamFilter(
                str(SESSION), str(RUN), True
            )
    await manager.broadcast_json(event, account_id=str(ACCOUNT))
    await manager.broadcast(json.dumps(event), account_id=str(ACCOUNT))
    for socket in clients:
        socket.send_text.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [
        "status_update",
        "agent_log_line",
        "execution_started",
        "execution_failed",
        "execution_warning",
        "mcp_call",
        "token_usage_update",
    ],
)
async def test_ordinary_execution_relay(database: MagicMock, kind: str) -> None:
    """Classify once for all recipients, including legacy implicit topics."""
    manager = WebSocketManager()
    full, limited, unrelated, disconnected = [AsyncMock() for _ in range(4)]
    for socket in (full, limited, unrelated, disconnected):
        key = await manager.connect_with_account(
            socket, str(uuid4() if socket is unrelated else ACCOUNT)
        )
        _bind(manager, key, Delivery.FULL if socket is full else Delivery.PROJECT)
        if socket is disconnected:
            manager.disconnect(key)
    event = {
        "account_id": str(ACCOUNT),
        "flow_id": str(FLOW),
        "execution_id": str(RUN),
        "type": kind,
        "payload": {"total_tokens": 15},
    }
    database.execute.return_value.one_or_none.return_value = (ACCOUNT, FLOW)
    await manager.broadcast_json(event, str(ACCOUNT))
    assert json.loads(full.send_text.await_args.args[0]) == event
    limited.send_text.assert_awaited_once()
    if kind == "token_usage_update":
        assert json.loads(limited.send_text.await_args.args[0])["payload"] == {}
    unrelated.send_text.assert_not_awaited()
    disconnected.send_text.assert_not_awaited()
    database.execute.assert_called_once()
    database.execute.return_value.one_or_none.return_value = None
    await manager.broadcast_json(event, str(ACCOUNT))
    full.send_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_conflicting_or_unresolved_identity(
    database: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Neither conflicting links nor a failed lookup authorize a fallback."""
    database.execute.return_value.one_or_none.return_value = (ACCOUNT, FLOW)
    event = {
        "execution_id": str(RUN),
        "type": "status_update",
        "account_id": str(ACCOUNT),
    }
    for changes in (
        {"payload": {"execution_id": str(uuid4())}},
        {"payload": {"flow_id": str(uuid4())}},
        {"account_id": str(uuid4())},
        {"runtime_principal_type": "flow_execution", "runtime_principal_id": "invalid"},
        {"execution_id": None},
        {"payload": {"flow_execution_id": ""}},
    ):
        assert not await visibility.event_visible({**event, **changes}, str(ACCOUNT))
    assert not await visibility.event_visible(event, None)
    database.execute.side_effect = RuntimeError("synthetic private detail")
    assert not await visibility.event_visible(event, str(ACCOUNT))
    assert "synthetic private detail" not in caplog.text
    assert not visibility.matches_subject(f"flow-updates.{uuid4()}", event)
    assert not visibility.matches_subject(f"account-updates.{uuid4()}", event)
    assert not visibility.matches_subject(
        f"flow-updates.{RUN}", {"execution_id": str(RUN)}
    )


@pytest.mark.asyncio
async def test_indirect_references_and_ordinary_delivery(database: MagicMock) -> None:
    """Receipts and usage can identify a runtime without a direct flow field."""
    audit_id, approval_id, usage_id = uuid4(), uuid4(), uuid4()
    with (
        patch.object(crud, "audit_links", return_value={"approval_id": approval_id}),
        patch.object(
            crud, "approval_links", return_value={"runtime_session_id": SESSION}
        ),
        patch.object(crud, "usage_links", return_value={"runtime_session_id": SESSION}),
        patch.object(
            crud,
            "runtime_links",
            return_value={
                "runtime_principal_type": "flow_execution",
                "runtime_principal_id": str(RUN),
            },
        ),
    ):
        for links in ({"audit_log_id": str(audit_id)}, {"api_usage_id": str(usage_id)}):
            event = {"type": "audit_event", "payload": links}
            for target in (None, (uuid4(), FLOW), (ACCOUNT, FLOW)):
                database.execute.return_value.one_or_none.return_value = target
                assert await visibility.event_visible(event, str(ACCOUNT)) is (
                    target == (ACCOUNT, FLOW)
                )


@pytest.mark.asyncio
async def test_unrelated_events_and_consent_keep_their_audience(
    database: MagicMock,
) -> None:
    """Consent, approval read rights and unrelated updates keep existing gates."""
    manager = WebSocketManager()
    owner, teammate, without_right = [AsyncMock() for _ in range(3)]
    for socket in (owner, teammate, without_right):
        key = await manager.connect_with_account(socket, str(ACCOUNT))
        manager.approval_visibility[key] = socket is not without_right
        manager.approval_recipients[key] = "peer" if socket is teammate else "owner"
    await manager.broadcast_json(
        {
            "type": "approval_created",
            "tool_name": "owner_consent",
            "consent_owner_id": "owner",
        },
        str(ACCOUNT),
    )
    owner.send_text.assert_awaited_once()
    teammate.send_text.assert_not_awaited()
    without_right.send_text.assert_not_awaited()
    await manager.broadcast_json({"type": "approval_created"}, str(ACCOUNT))
    teammate.send_text.assert_awaited_once()
    without_right.send_text.assert_not_awaited()
    await manager.broadcast_json({"topic": "activity_metrics"}, str(ACCOUNT))
    without_right.send_text.assert_awaited_once()
    database.execute.assert_not_called()


def test_session_attach_has_no_private_fallback(database: MagicMock) -> None:
    """Even unrestricted legacy viewers cannot attach to a reserved alias."""
    user = models.User(id=uuid4(), account_id=ACCOUNT)
    with (
        patch.object(websockets, "_session_read_allowed"),
        patch(
            "preloop.models.crud.crud_runtime_session.get_account_session",
            return_value=models.RuntimeSession(id=SESSION),
        ),
    ):
        result = websockets._authorize_session_attach(
            database, user=user, runtime_session_id=str(SESSION), execution_id=None
        )
    assert result["error"] == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("ordinary", [True, False])
async def test_gateway_copies_and_storage(database: MagicMock, ordinary: bool) -> None:
    """The pre-usage start, execution, account and budget copies share a boundary."""
    from preloop.services.model_gateway_events import ModelGatewayEventEmitter
    from preloop.services.openai_gateway import OpenAIGatewayService
    from tests.services.test_model_gateway_events import _build_usage

    auth = SimpleNamespace(
        account_id=ACCOUNT,
        api_key=SimpleNamespace(
            context_data={
                "flow_execution_id": str(RUN),
                "flow_id": str(FLOW),
                "runtime_principal": {"type": "flow_execution", "id": str(RUN)},
            }
        ),
    )
    service = MagicMock(
        spec=OpenAIGatewayService,
        auth_context=auth,
        _resolve_runtime_session=lambda: None,
        _resolve_managed_agent_id=lambda: None,
        _gateway_request_id="request",
    )
    usage = _build_usage(
        account_id=ACCOUNT,
        flow_execution_id=RUN,
        flow_id=FLOW,
        runtime_session_id=SESSION,
        runtime_principal_id=str(RUN),
        api_key_id=None,
    )
    database.execute.return_value.one_or_none.return_value = (
        (ACCOUNT, FLOW) if ordinary else None
    )
    sink = SimpleNamespace(is_closed=False, publish=AsyncMock())
    publisher = RealtimePublisher()
    publisher.start(lambda: sink)
    with (
        patch("preloop.sync.services.realtime_publisher.realtime_publisher", publisher),
        patch(
            "preloop.services.execution_realtime.stamp_execution_event",
            side_effect=lambda event: event,
        ),
        patch("preloop.models.crud.execution_tool_evidence.persist_tool_evidence"),
        patch(
            "preloop.services.model_gateway_events.crud_flow_execution.append_log"
        ) as store,
        patch.object(ModelGatewayEventEmitter, "_emit_budget_webhooks") as budget,
        patch.object(
            ModelGatewayEventEmitter, "_resolve_managed_agent_id", return_value=None
        ),
    ):
        try:
            OpenAIGatewayService._emit_gateway_request_started(
                service,
                MagicMock(),
                "example",
                {"execution_id": str(uuid4())},
                "responses",
            )
            ModelGatewayEventEmitter(database).emit_for_usage(
                usage=usage, request_payload=None, response_payload=None
            )
            # Wait for the worker to handle every copy before bounded shutdown.
            async with asyncio.timeout(10):
                while publisher.pending[0]:
                    await asyncio.sleep(0.01)
        finally:
            await publisher.stop()
    store.assert_called_once()
    budget.assert_called_once()
    assert publisher.stats.submitted == 4
    if ordinary:
        assert sink.publish.await_count == 4
        for call in sink.publish.await_args_list:
            event = json.loads(call.args[1])
            assert event["account_id"] == str(ACCOUNT)
            assert event["execution_id"] == str(RUN)
        assert any(
            call.args[0] == f"flow-updates.{RUN}"
            for call in sink.publish.await_args_list
        )
    else:
        sink.publish.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("ordinary", [True, False])
async def test_linked_approval_update(database: MagicMock, ordinary: bool) -> None:
    """Keep the original approval lifecycle and do not relay a private run."""
    from datetime import UTC, datetime, timedelta

    from preloop.services import approval_service

    database.execute.return_value.one_or_none.return_value = (
        (ACCOUNT, FLOW) if ordinary else None
    )
    now = datetime.now(UTC)
    row = models.ApprovalRequest(
        id=uuid4(),
        account_id=ACCOUNT,
        approval_workflow_id=uuid4(),
        execution_id=str(RUN),
        tool_name="example",
        tool_args={},
        status="pending",
        requested_at=now,
        expires_at=now + timedelta(minutes=1),
    )
    service = approval_service.ApprovalService(AsyncMock(), "")
    publisher = AsyncMock()
    with (
        patch.object(approval_service, "get_task_publisher", return_value=publisher),
        patch(
            "preloop.models.crud.owner_consent.get_by_approval_async", return_value=None
        ),
        patch.object(service, "_enqueue_approval_webhook") as webhook,
    ):
        await service._broadcast_approval_update(row, "created", {"execution_id": None})
    webhook.assert_awaited_once()
    assert publisher.nc.publish.await_count == int(ordinary)


@pytest.mark.asyncio
async def test_legacy_execution_socket_never_subscribes_to_a_private_run(
    database: MagicMock,
) -> None:
    """The owner panel is the reader for private runs, even for an admin."""
    from tests.endpoints.test_execution_lifecycle import socket

    client = socket()
    account = client.scope["state"]["user"].account_id
    flow = models.Flow(id=FLOW, account_id=account, builtin_agent=True)
    with (
        patch.object(websockets.crud_flow_execution, "get_flow_id", return_value=FLOW),
        patch.object(websockets.crud_flow, "get", return_value=flow),
        patch.object(websockets, "EventBus") as bus,
    ):
        await websockets.flow_execution_websocket(client, RUN)
    bus.assert_not_called()
    client.send_json.assert_awaited_once_with({"error": "Execution not found"})
    client.close.assert_awaited_once_with(code=1008)


@pytest.mark.asyncio
async def test_unavailable_runtime_and_conflicting_alias_are_private(
    database: MagicMock,
) -> None:
    """Deny missing associations even when an ordinary outer run is present."""
    event = {"runtime_session_id": str(SESSION), "execution_id": str(RUN)}
    database.execute.return_value.one_or_none.return_value = (ACCOUNT, FLOW)
    for links in (None, {"execution_id": uuid4()}, {"flow_id": uuid4()}):
        with patch.object(crud, "runtime_links", return_value=links):
            assert not await visibility.event_visible(event, str(ACCOUNT))


@pytest.mark.asyncio
async def test_mixed_relay_and_persistence(database: MagicMock) -> None:
    """Old execution and account frames share a gate, separate from storage."""
    import asyncio
    from typing import Any

    from preloop.services import websocket_manager as sockets

    manager = WebSocketManager()
    peer = AsyncMock()
    _bind(manager, await manager.connect_with_account(peer, str(ACCOUNT)))
    callbacks: dict[tuple[str, str], Any] = {}
    ready = asyncio.Event()

    async def subscribe(subject: str, *, queue: str, cb: Any) -> AsyncMock:
        """Capture handlers without creating a transport."""
        callbacks[(subject, queue)] = cb
        if ("account-updates.*", "") in callbacks:
            ready.set()
        return AsyncMock()

    bus = SimpleNamespace(is_connected=True, subscribe=subscribe, flush=AsyncMock())
    event = {
        "type": "status_update",
        "execution_id": str(RUN),
        "account_id": str(ACCOUNT),
        "flow_id": str(FLOW),
        "payload": {"status": "STARTING", "resolved_input_prompt": "example"},
    }
    flow_frame = SimpleNamespace(
        subject=f"flow-updates.{RUN}", data=json.dumps(event).encode()
    )
    account_frame = SimpleNamespace(
        subject=f"account-updates.{ACCOUNT}",
        data=json.dumps({**event, "topic": "audit", "type": "audit_event"}).encode(),
    )
    with (
        patch.object(
            sockets, "get_task_publisher", return_value=SimpleNamespace(nc=bus)
        ),
        patch.object(sockets, "persist_execution_log") as persist,
    ):
        task = asyncio.create_task(sockets.nats_consumer(manager))
        try:
            await asyncio.wait_for(ready.wait(), timeout=2)
            await callbacks[("flow-updates.*", "log-persisters")](flow_frame)
            persist.assert_awaited_once_with(str(RUN), event)
            for message in (flow_frame, account_frame):
                await callbacks[(message.subject.partition(".")[0] + ".*", "")](message)
            peer.send_text.assert_not_awaited()
            database.execute.return_value.one_or_none.return_value = (ACCOUNT, FLOW)
            relay = callbacks[("flow-updates.*", "")]
            await relay(flow_frame)
            await relay(
                SimpleNamespace(subject=f"flow-updates.{uuid4()}", data=flow_frame.data)
            )
            await relay(
                SimpleNamespace(
                    subject=flow_frame.subject,
                    data=json.dumps({**event, "account_id": None}).encode(),
                )
            )
            peer.send_text.assert_awaited_once()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("lineage", ["parent_session_id", "root_session_id"])
@pytest.mark.parametrize("ordinary", [True, False])
def test_session_ancestry_is_part_of_delivery_scope(
    database: MagicMock, lineage: str, ordinary: bool
) -> None:
    """An ordinary-looking child can be attached to a protected execution."""
    parent = uuid4()
    links = {
        SESSION: {lineage: parent},
        parent: {"root_session_id": parent, "execution_id": RUN},
    }
    database.execute.return_value.one_or_none.return_value = (
        (ACCOUNT, FLOW) if ordinary else None
    )
    with patch.object(
        crud, "runtime_links", side_effect=lambda db, account, key: links[key]
    ) as lookup:
        assert visibility.ordinary_session(database, ACCOUNT, SESSION) is ordinary
        assert (
            visibility.ordinary_session_end(
                database, ACCOUNT, SESSION, {"reason": "idle"}
            )
            is ordinary
        )
        assert lookup.call_count == 4


def test_runtime_projection_checks_indirect_run_sources(database: MagicMock) -> None:
    """A usage principal or command may be the only recorded association."""
    crud.runtime_links(database, ACCOUNT, SESSION)
    sql = str(database.execute.call_args.args[0])
    assert "api_usage.runtime_principal_type" in sql
    assert "api_usage.runtime_principal_id" in sql
    assert "agent_control_command.flow_execution_id" in sql


@pytest.mark.asyncio
async def test_scope_lookup_once_off_loop(database: MagicMock) -> None:
    """One notice needs a single routing lookup regardless of listener count."""
    from threading import get_ident

    manager = WebSocketManager()
    first, second, unrelated = (AsyncMock() for _ in range(3))
    for member in (first, second):
        _bind(manager, await manager.connect_with_account(member, str(ACCOUNT)))
    await manager.connect_with_account(unrelated, str(uuid4()))
    threads: list[int] = []

    def scope() -> tuple[UUID, UUID]:
        threads.append(get_ident())
        return ACCOUNT, FLOW

    database.execute.return_value.one_or_none.side_effect = scope
    await manager.broadcast_json(
        {"type": "status_update", "execution_id": str(RUN)}, str(ACCOUNT)
    )
    assert len(threads) == 1 and threads[0] != get_ident()
    first.send_text.assert_awaited_once()
    second.send_text.assert_awaited_once()
    unrelated.send_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_stale_execution_snapshot_preserves_unstored_logs(
    database: MagicMock,
) -> None:
    """An ordinary local snapshot does not override the current routing scope."""
    from preloop.services import flow_orchestrator
    from tests.services.test_private_execution_events import _run

    run = _run(False)
    with (
        patch(
            "preloop.services.execution_realtime.stamp_execution_event_async",
            side_effect=lambda event, **kwargs: event,
        ),
        patch.object(flow_orchestrator.crud_flow_execution_log, "append_logs") as store,
    ):
        await run._publish_update("agent_log_line", {})
        await run._publish_update("agent_log_line", {}, stored_log_id=str(uuid4()))
        run.nats_client.publish.assert_not_awaited()
        store.assert_called_once()
        [(execution, saved)] = store.call_args.args[1]
        assert execution == str(run.execution_log.id)
        assert saved["type"] == "agent_log_line" and saved["_persistence_id"]

        database.execute.return_value.one_or_none.return_value = (
            run.flow.account_id,
            run.flow.id,
        )
        await run._publish_update("agent_log_line", {})
        run.nats_client.publish.assert_awaited_once()
        store.assert_called_once()
