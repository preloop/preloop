"""Shared realtime notices across a schema upgrade, with in-memory sinks."""

import asyncio
import json
import threading
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services import db_executor, execution_realtime
from preloop.services import websocket_manager as ws
from preloop.sync.services.realtime_publisher import RealtimePublisher

ACCOUNT, OTHER, FLOW, RUN, SESSION, ORDINARY, PUBLIC_RUN = (
    str(UUID(int=n)) for n in range(1, 8)
)


def _listeners() -> tuple[ws.WebSocketManager, dict[str, AsyncMock]]:
    """Include a subscribed peer, an unfiltered owner and another account."""
    manager = ws.WebSocketManager()
    sinks = {name: AsyncMock() for name in ("owner", "peer", "other")}
    for name, sink in sinks.items():
        manager.active_connections[name] = sink
        manager.connection_accounts[name] = OTHER if name == "other" else ACCOUNT
        manager.connection_users[name] = name
        manager.approval_visibility[name] = True
    manager.subscribe("peer", "flow_executions")
    manager.subscribe("peer", "runtime_sessions")
    manager.subscribe("peer", "audit")
    return manager, sinks


def _counts(sinks: dict[str, AsyncMock]) -> list[int]:
    """Record counts only, without retaining any output as evidence."""
    return [s.send_text.await_count for s in sinks.values()]


def _schema(db: Session) -> None:
    """Shadow just the relationships under test for this transaction."""
    for columns in (
        "flow (id uuid, account_id uuid)",
        "flow_execution (id uuid, flow_id uuid, trigger_event_details jsonb)",
        "agent_control_command (account_id uuid, command_id text, "
        "runtime_session_id uuid, flow_execution_id uuid, consuming_account_id uuid)",
        "runtime_session (id uuid, account_id uuid, session_source_type text, "
        "session_source_id text, runtime_principal_type text, "
        "runtime_principal_id text, parent_session_id uuid, root_session_id uuid)",
        "runtime_session_activity (account_id uuid, runtime_session_id uuid, "
        "flow_execution_id uuid)",
        "api_usage (id uuid, account_id uuid, runtime_session_id uuid, "
        "flow_id uuid, flow_execution_id uuid, runtime_principal_type text, "
        "runtime_principal_id text)",
        "audit_log (id uuid, account_id uuid, resource_type text, "
        "resource_id text, details jsonb)",
        "approval_request (id uuid, account_id uuid, tool_name text, "
        "execution_id text, runtime_session_id uuid)",
        "owner_consent (id uuid, approval_request_id uuid)",
    ):
        db.execute(text(f"CREATE TEMP TABLE {columns} ON COMMIT DROP"))
    db.execute(
        text("INSERT INTO pg_temp.flow VALUES (:flow, :account)"),
        [{"flow": f, "account": ACCOUNT} for f in (FLOW, ORDINARY)],
    )
    db.execute(
        text("INSERT INTO pg_temp.flow_execution VALUES (:run, :flow)"),
        [{"run": RUN, "flow": FLOW}, {"run": PUBLIC_RUN, "flow": ORDINARY}],
    )
    db.execute(
        text(
            "INSERT INTO pg_temp.runtime_session VALUES "
            "(:id, :account, 'flow_execution', :source, NULL, NULL, NULL)"
        ),
        {"id": SESSION, "account": ACCOUNT, "source": f"{RUN}:client"},
    )


def _upgrade(db: Session) -> None:
    """Simulate adding the marker without restarting the reader."""
    db.execute(text("ALTER TABLE pg_temp.flow ADD builtin_agent boolean DEFAULT false"))
    db.execute(
        text("UPDATE pg_temp.flow SET builtin_agent = true WHERE id = :id"),
        {"id": FLOW},
    )


@pytest.fixture
def schema(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> Session:
    """Run the CRUD lookup on this test's isolated transaction."""
    _schema(db_session)

    async def lookup(operation: Any) -> Any:
        return operation(db_session)

    monkeypatch.setattr(db_executor, "run_db_async", lookup)
    return db_session


@pytest.mark.asyncio
async def test_live_upgrade_closes_every_account_copy(schema: Session) -> None:
    """Ordinary notices pass unchanged, including before a live upgrade."""
    manager, sinks = _listeners()
    status = {
        "type": "status_update",
        "account_id": ACCOUNT,
        "execution_id": RUN,
        "flow_id": FLOW,
        "payload": {"prompt": 1, "fleet_context": {"thread_id": 2}},
    }
    runtime = {"topic": "runtime_sessions", "runtime_session_id": SESSION}
    audit = {"topic": "audit", "payload": {"flow_execution_id": RUN}}
    for event in (status, runtime, audit):
        await manager.broadcast_json(event, ACCOUNT)
    assert _counts(sinks) == [3, 3, 0]
    _upgrade(schema)
    for event in (status, runtime, audit):
        await manager.broadcast_json(event, ACCOUNT)
    assert _counts(sinks) == [3, 3, 0]
    public = {**status, "execution_id": PUBLIC_RUN, "flow_id": ORDINARY}
    await manager.broadcast_json(public, ACCOUNT)
    assert _counts(sinks) == [4, 4, 0]
    assert json.loads(sinks["peer"].send_text.await_args.args[0]) == public


@pytest.mark.asyncio
async def test_linked_notices_and_conflicting_aliases(schema: Session) -> None:
    """Source, principal, lineage, usage, activity and compact audit pointers."""
    _upgrade(schema)
    usage, audit, child, recorded, metered, principal, controlled, history = (
        str(UUID(int=n)) for n in range(20, 28)
    )
    schema.execute(
        text(
            "INSERT INTO pg_temp.runtime_session (id, account_id, parent_session_id, "
            "runtime_principal_type, runtime_principal_id) "
            "VALUES (:id, :a, :parent, :kind, :principal)"
        ),
        [
            {
                "id": session,
                "a": ACCOUNT,
                "parent": SESSION if session == child else None,
                "kind": "flow_execution" if session == principal else None,
                "principal": f"{RUN}:idle:1" if session == principal else None,
            }
            for session in (child, recorded, metered, principal, controlled, history)
        ],
    )
    schema.execute(
        text("INSERT INTO pg_temp.runtime_session_activity VALUES (:a, :s, :run)"),
        {"a": ACCOUNT, "s": recorded, "run": RUN},
    )
    schema.execute(
        text(
            "INSERT INTO pg_temp.api_usage (id, account_id, runtime_session_id, flow_id) "
            "VALUES (:id, :a, :s, :f)"
        ),
        {"id": usage, "a": ACCOUNT, "s": metered, "f": FLOW},
    )
    schema.execute(
        text(
            "INSERT INTO pg_temp.audit_log (id, account_id, details) "
            "VALUES (:id, :a, cast(:details AS jsonb))"
        ),
        {
            "id": audit,
            "a": ACCOUNT,
            "details": json.dumps({"runtime_session_id": SESSION}),
        },
    )
    schema.execute(
        text("INSERT INTO pg_temp.agent_control_command VALUES (:a, '1', :s, :run)"),
        {"a": ACCOUNT, "s": controlled, "run": RUN},
    )
    schema.execute(
        text(
            "UPDATE pg_temp.flow_execution SET trigger_event_details = "
            "cast(:details AS jsonb) WHERE id = :run"
        ),
        {
            "details": json.dumps({"_agent_control": {"history_session_id": history}}),
            "run": RUN,
        },
    )
    manager, sinks = _listeners()
    variants = (
        ("audit", {"audit_log_id": audit}),
        ("audit", {"details": {"flow_execution_id": RUN}}),
        (
            "gateway_activity",
            {"runtime_principal": {"type": "flow_execution", "id": RUN}},
        ),
        ("budget_health", {"api_usage_id": usage}),
        (
            "managed_agents",
            {
                "session_source_type": "flow_execution",
                "session_source_id": f"{RUN}:client",
            },
        ),
        ("code_activity", {"flow_ids": [ORDINARY, FLOW]}),
        ("flow_executions", {"fleet_context": {"parent_execution_id": RUN}}),
        ("agent_control", {"runtime_session_id": recorded}),
        ("agent_control", {"agent_payload": {"command_id": "1"}}),
        ("session_progress", {"runtime_session_id": controlled}),
        ("session_progress", {"runtime_session_id": history}),
        ("session_progress", {"runtime_session_id": child}),
        ("runtime_sessions", {"id": principal}),
        ("runtime_sessions", {"runtime_session_id": metered}),
        (
            "runtime_sessions",
            {"runtime_session_id": metered, "parent_session_id": child},
        ),
    )
    for topic, payload in variants:
        await manager.broadcast_json(
            {"topic": topic, "execution_id": PUBLIC_RUN, "payload": payload}, ACCOUNT
        )
    assert _counts(sinks) == [0, 0, 0]
    await manager.broadcast_json(
        {"topic": "audit", "payload": {"flow_id": ORDINARY}}, ACCOUNT
    )
    assert _counts(sinks) == [1, 1, 0]
    await manager.broadcast_json(
        {
            "topic": "audit",
            "payload": {
                "session_source_type": "flow_execution",
                "session_source_id": f"{PUBLIC_RUN}-1",
            },
        },
        ACCOUNT,
    )
    assert _counts(sinks) == [2, 2, 0]

    # Reuse the identical references as ordinary controls. A broken query
    # that merely denies every event must fail the test.
    schema.execute(text("UPDATE pg_temp.flow SET builtin_agent = false"))
    for topic, payload in variants:
        sinks["owner"].send_text.reset_mock()
        await manager.broadcast_json(
            {"topic": topic, "execution_id": PUBLIC_RUN, "payload": payload}, ACCOUNT
        )
        sinks["owner"].send_text.assert_awaited_once()
    sinks["other"].send_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_approval_scope_is_independent_of_existing_permissions(
    schema: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither an owner binding nor a reserved name can use the general relay."""
    from preloop.models.crud import owner_consent
    from preloop.services import approval_service

    _upgrade(schema)
    monkeypatch.setattr(owner_consent, "_CONSOLE_TABLE", "pg_temp.approval_request")
    public, bound, reserved, linked = (str(UUID(int=n)) for n in range(30, 34))
    schema.execute(
        text(
            "INSERT INTO pg_temp.approval_request VALUES (:id, :a, :tool, :run, NULL)"
        ),
        [
            {
                "id": request,
                "a": ACCOUNT,
                "tool": "owner_consent" if request == reserved else "example",
                "run": RUN if request == linked else None,
            }
            for request in (public, bound, reserved, linked)
        ],
    )
    schema.execute(
        text("INSERT INTO pg_temp.owner_consent VALUES (NULL, :id)"), {"id": bound}
    )
    manager, sinks = _listeners()
    manager.subscribe("peer", "approvals")
    base = {"type": "approval_created", "account_id": ACCOUNT}
    for request in (bound, reserved, linked):
        await manager.broadcast_json({**base, "approval_request_id": request}, ACCOUNT)
        await manager.broadcast_json(
            {"topic": "audit", "payload": {"approval_id": request}}, ACCOUNT
        )
    for fields in ({"consent_owner_id": "owner"}, {"tool_name": "owner_consent"}):
        await manager.broadcast_json({**base, **fields}, ACCOUNT)
        await manager.broadcast_json({**base, "payload": fields}, ACCOUNT)
    assert _counts(sinks) == [0, 0, 0]
    manager.approval_visibility["peer"] = False
    await manager.broadcast_json({**base, "approval_request_id": public}, ACCOUNT)
    assert _counts(sinks) == [1, 0, 0]

    publish = AsyncMock()
    monkeypatch.setattr(
        approval_service,
        "get_task_publisher",
        AsyncMock(return_value=SimpleNamespace(nc=SimpleNamespace(publish=publish))),
    )
    service = approval_service.ApprovalService(AsyncMock(), "https://example.com")
    for identity in (bound, reserved, linked, public):
        row = models.ApprovalRequest(
            id=UUID(identity),
            account_id=UUID(ACCOUNT),
            tool_name="example",
            tool_args={},
            status="pending",
            requested_at=datetime(2026, 1, 1),
        )
        await service._broadcast_approval_update(row, "created", webhook=False)
    publish.assert_awaited_once()
    assert publish.await_args is not None
    assert json.loads(publish.await_args.args[1])["approval_request_id"] == public


@pytest.mark.asyncio
async def test_missing_and_failed_lookups_never_widen_delivery(
    schema: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Malformed, missing, foreign, null and unresolvable links fail closed."""
    _upgrade(schema)
    manager, sinks = _listeners()
    schema.execute(
        text("UPDATE pg_temp.flow SET builtin_agent = NULL WHERE id = :id"),
        {"id": FLOW},
    )
    event: dict[str, Any]
    for event in (
        {"execution_id": RUN},
        {"runtime_session_id": SESSION},
        {"execution_id": OTHER},
        {"flow_id": OTHER},
        {"flow_id": []},
        {"topic": "runtime_sessions"},
        {"type": "status_update", "payload": {"prompt": 1}},
        {
            "type": "status_update",
            "payload": {"fleet_context": {"parent_execution_id": PUBLIC_RUN}},
        },
        {"topic": "audit", "payload": {"runtime_principal_type": "flow_execution"}},
        {"execution_id": PUBLIC_RUN, "account_id": OTHER},
    ):
        await manager.broadcast_json(event, ACCOUNT)
    await manager.broadcast_json({"execution_id": PUBLIC_RUN}, OTHER)
    await manager.broadcast_json({"execution_id": PUBLIC_RUN})
    encoded = json.dumps({"execution_id": RUN})
    await manager.broadcast(encoded, ACCOUNT)
    await manager.broadcast(encoded[:-1], ACCOUNT)
    assert _counts(sinks) == [0, 0, 0]

    lookup = AsyncMock(side_effect=RuntimeError())
    monkeypatch.setattr(db_executor, "run_db_async", lookup)
    await manager.broadcast_json({"type": "device_registered"}, ACCOUNT)
    await manager.broadcast_json(
        {"topic": "audit", "payload": {"action": "login"}}, ACCOUNT
    )
    await ws.WebSocketManager().broadcast_json({"flow_id": ORDINARY}, ACCOUNT)
    lookup.assert_not_awaited()
    assert _counts(sinks) == [2, 2, 0]
    await manager.broadcast_json({"execution_id": PUBLIC_RUN}, ACCOUNT)
    lookup.assert_awaited_once()
    assert _counts(sinks) == [2, 2, 0]


@pytest.mark.asyncio
async def test_lookup_runs_off_loop_once_per_notice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The number of sockets does not affect the database work."""
    manager, sinks = _listeners()
    threads: list[int] = []

    def check(operation: Any) -> bool:
        threads.append(threading.get_ident())
        return True

    monkeypatch.setattr(db_executor, "run_db_sync", check)
    await manager.broadcast_json({"execution_id": PUBLIC_RUN}, ACCOUNT)
    assert len(threads) == 1 and threads[0] != threading.get_ident()
    assert _counts(sinks) == [1, 1, 0]


@pytest.mark.asyncio
async def test_queued_copies_and_independent_relay(
    schema: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old recipient independently checks both subjects from another publisher."""
    _upgrade(schema)
    manager, sinks = _listeners()
    handlers: dict[str, Any] = {}

    async def subscribe(subject: str, queue: str, cb: Any) -> None:
        if not queue:
            handlers[subject] = cb
        if subject == "auth.revoked":
            raise asyncio.CancelledError

    bus = SimpleNamespace(is_connected=True, subscribe=subscribe, publish=AsyncMock())
    monkeypatch.setattr(
        ws, "get_task_publisher", AsyncMock(return_value=SimpleNamespace(nc=bus))
    )
    with pytest.raises(asyncio.CancelledError):
        await ws.nats_consumer(manager)
    for fields in ({"consent_owner_id": "owner"}, {"tool_name": "owner_consent"}):
        approval = {"account_id": ACCOUNT, "type": "approval_created", **fields}
        await handlers["approval-updates"](
            SimpleNamespace(
                subject="approval-updates", data=json.dumps(approval).encode()
            )
        )
    assert _counts(sinks) == [0, 0, 0]
    publisher = RealtimePublisher()
    publisher.start(lambda: bus)
    try:
        for subject, event in (
            ("flow-updates", {"type": "status_update", "payload": {"prompt": 1}}),
            ("flow-updates", {"type": "execution_started", "resync_required": True}),
            ("flow-updates", {"type": "execution_failed", "payload": {"error": 2}}),
            ("flow-updates", {"type": "execution_completed", "payload": {"result": 3}}),
            ("flow-updates", {"type": "agent_log_line", "payload": {"line": 4}}),
            ("flow-updates", {"type": "model_gateway_call", "persisted": True}),
            (
                "account-updates",
                {"topic": "runtime_sessions", "runtime_session_id": SESSION},
            ),
            (
                "account-updates",
                {"topic": "audit", "payload": {"flow_execution_id": RUN}},
            ),
            ("account-updates", {"topic": "gateway_activity", "execution_id": RUN}),
            (
                "account-updates",
                {
                    "topic": "flow_executions",
                    "type": "status_update",
                    "execution_id": RUN,
                },
            ),
            ("account-updates", {"topic": "budget_health", "flow_id": FLOW}),
        ):
            if subject == "flow-updates":
                event.update(execution_id=RUN, flow_id=FLOW)
            channel = f"{subject}.{RUN if subject == 'flow-updates' else ACCOUNT}"
            encoded = json.dumps({**event, "account_id": ACCOUNT}).encode()
            assert publisher.submit(channel, encoded)
            await handlers[subject + ".*"](
                SimpleNamespace(subject=channel, data=encoded)
            )
        ordinary = json.dumps(
            {
                "type": "status_update",
                "execution_id": PUBLIC_RUN,
                "account_id": ACCOUNT,
                "flow_id": ORDINARY,
                "payload": {"status": "RUNNING"},
            }
        ).encode()
        for subject, target in (
            ("account-updates", ACCOUNT),
            ("flow-updates", PUBLIC_RUN),
        ):
            channel = f"{subject}.{target}"
            assert publisher.submit(channel, ordinary)
            await handlers[subject + ".*"](
                SimpleNamespace(subject=channel, data=ordinary)
            )
    finally:
        await publisher.stop()
    assert publisher.stats.dropped == {"visibility": 11}
    assert [call.args[1] for call in bus.publish.await_args_list] == [
        ordinary,
        ordinary,
    ]
    assert _counts(sinks) == [2, 2, 0]


@pytest.mark.asyncio
async def test_withheld_orchestrator_events_keep_only_uncommitted_log_writes(
    schema: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Withholding the shared execution stream cannot discard the stored copy."""
    from preloop.services import flow_orchestrator as flows

    _upgrade(schema)
    run: Any = flows.FlowExecutionOrchestrator.__new__(flows.FlowExecutionOrchestrator)
    run.flow_id = UUID(FLOW)
    run.flow = SimpleNamespace(account_id=ACCOUNT, name="Example")
    run.execution_log = SimpleNamespace(
        id=UUID(RUN),
        trigger_event_details={"_session_thread_id": "1"},
        trigger_event_id=None,
        parent_execution_id=None,
        root_execution_id=None,
        retry_of_execution_id=None,
        resume_execution_id=None,
    )
    publish = AsyncMock()
    run.nats_client = SimpleNamespace(is_connected=True, publish=publish)
    stamp = AsyncMock(side_effect=lambda frame, **kwargs: {**frame, "seq": 1})
    store = Mock()
    monkeypatch.setattr(execution_realtime, "stamp_execution_event_async", stamp)
    monkeypatch.setattr(flows.crud_flow_execution_log, "append_logs", store)
    await run._publish_update("status_update", {"prompt": 1})
    await run._publish_update("agent_log_line", {"line": 2})
    await run._publish_update("agent_log_line", {"line": 3}, stored_log_id="4")
    await run._publish_update("execution_completed", {"result": 5})
    publish.assert_not_awaited()
    assert [call.args[1][0][1]["type"] for call in store.call_args_list] == [
        "status_update",
        "agent_log_line",
        "execution_completed",
    ]
    assert all(call.args[1][0][0] == RUN for call in store.call_args_list)
    run.execution_log.id = UUID(PUBLIC_RUN)
    run.flow_id = UUID(ORDINARY)
    await run._publish_update("status_update", {"status": "RUNNING"})
    publish.assert_awaited_once()
    assert store.call_count == 3
    assert stamp.await_count == 5

    monkeypatch.setattr(
        db_executor, "run_db_async", AsyncMock(side_effect=RuntimeError())
    )
    await run._publish_update("agent_log_line", {"line": 6}, stored_log_id="7")
    publish.assert_awaited_once()
    assert store.call_count == 3


@pytest.mark.asyncio
async def test_request_start_keeps_scope_when_session_resolution_is_empty(
    schema: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No usage row exists at the start of a gateway request."""
    from preloop.services import openai_gateway as gateway

    _upgrade(schema)
    emit = Mock()
    monkeypatch.setattr(gateway, "_emit_account_event_nonblocking", emit)
    service: Any = gateway.OpenAIGatewayService.__new__(gateway.OpenAIGatewayService)
    service.auth_context = SimpleNamespace(
        account_id=ACCOUNT,
        api_key=SimpleNamespace(
            context_data={"flow_execution_id": RUN, "flow_id": FLOW}
        ),
    )
    service._gateway_request_id = "1"
    monkeypatch.setattr(service, "_resolve_runtime_session", lambda: None)
    monkeypatch.setattr(service, "_resolve_managed_agent_id", lambda: None)
    service._emit_gateway_request_started(
        ai_model=Mock(),
        requested_model="example",
        request_payload={},
        endpoint_kind="example",
    )
    manager, sinks = _listeners()
    await manager.broadcast_json(emit.call_args.args[0], ACCOUNT)
    assert _counts(sinks) == [0, 0, 0]
