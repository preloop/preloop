"""Activated Code Mode flows go through the normal, freshly authorized gateway."""

from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from preloop.services import dynamic_fastmcp_http as transport
from preloop.services import mcp_code_flow_runtime as runtime
from preloop.services import mcp_code_flows, mcp_code_gateway
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.flow_trigger_service import FlowTriggerService


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    db = MagicMock()
    owner, key, session = uuid4(), uuid4(), uuid4()
    flow = SimpleNamespace(
        id=uuid4(),
        account_id=uuid4(),
        config_revision=8,
        ai_model_id=None,
        agent_type="mcp_code",
        trigger_event_source="manual",
        retired_at=None,
        is_enabled=True,
        created_by_user_id=owner,
    )
    execution = SimpleNamespace(
        id=uuid4(),
        flow_id=flow.id,
        flow_revision=8,
        status="RUNNING",
        external_effect_claimed_at=object(),
        stop_requested_at=None,
        orchestrator_worker_id="worker",
        trigger_event_details={
            runtime.REVISION: 8,
            "source": "manual",
            runtime.ROUTING_RECORD_KEY: {"agent_type": "mcp_code", "source": "default"},
        },
    )
    source = 'async () => "private script"'
    snapshot = mcp_code_flows.CodeFlowSnapshot(
        owner_id=owner,
        source=source,
        source_digest=sha256(source.encode()).hexdigest(),
        schemas={"tool": "schema"},
        effects={"tool": "write"},
        servers={"tool": str(uuid4())},
        tools={"tool": "update_item"},
        limits={"wall_seconds": 100, "calls": 32, "result_bytes": 65536},
        mode="plan",
        inputs={"email": "private input"},
    )
    caller = UserContext(
        str(owner),
        str(flow.account_id),
        "owner",
        api_key_id=str(key),
        flow_id=str(flow.id),
        flow_execution_id=str(execution.id),
        runtime_session_id=str(session),
        runtime_principal_type="flow_execution",
        runtime_principal_id=str(execution.id),
        api_key_scopes=("mcp:read", "mcp:write"),
    )
    caller.code_mode = True
    resolve = MagicMock(return_value=snapshot)
    mint = MagicMock(return_value=("private token", key))
    revoke = MagicMock(return_value=1)
    auth = AsyncMock(return_value=("scope", "principal"))
    claim = MagicMock(return_value=True)
    monkeypatch.setattr(mcp_code_flows, "resolve_snapshot", resolve)
    monkeypatch.setattr(runtime.flow_runtime_token, "create_flow_runtime_token", mint)
    monkeypatch.setattr(
        runtime.flow_runtime_token, "revoke_flow_runtime_tokens", revoke
    )
    monkeypatch.setattr(runtime.crud_flow, "get", MagicMock(return_value=flow))
    monkeypatch.setattr(
        runtime.crud_flow_execution, "get", MagicMock(return_value=execution)
    )
    monkeypatch.setattr(runtime.crud_flow_execution, "claim_external_effect", claim)
    monkeypatch.setattr(
        runtime.crud_flow_execution,
        "record_runtime_attempt",
        lambda db, **kw: setattr(execution, "runtime_attempt_id", kw["attempt_id"]),
    )
    monkeypatch.setattr(runtime, "get_session_factory", MagicMock())
    monkeypatch.setattr(transport.PreloopBearerAuthBackend, "authenticate", auth)
    monkeypatch.setattr(
        transport, "create_user_context_from_scope", lambda scope: caller
    )
    monkeypatch.setattr(runtime, "_gateway", MagicMock())

    async def dispatch(*args: object) -> SimpleNamespace:
        async with transport.fresh_code_caller(caller):
            return SimpleNamespace(
                is_error=False,
                structured_content={
                    "execution_id": str(execution.id),
                    "state": "completed",
                    "result": "private output",
                },
            )

    handle = AsyncMock(side_effect=dispatch)
    monkeypatch.setattr(mcp_code_gateway, "handle", handle)
    return SimpleNamespace(**locals())


@pytest.mark.asyncio
async def test_one_run_one_request_and_fresh_grant(run: SimpleNamespace) -> None:
    result = await runtime.run_code_flow(
        run.db, run.flow, run.execution, "worker", run.session
    )
    assert result["status"] == "SUCCEEDED"
    assert "private" not in repr(result)
    assert str(run.execution.id) in result["output_summary"]
    assert run.handle.await_args.args[1:] == (
        run.caller,
        "execute",
        {
            "request_id": str(run.execution.id),
            "source": run.snapshot.source,
            "mode": "plan",
        },
    )
    assert run.mint.call_args.kwargs["owner_user_id"] == run.owner
    assert run.auth.await_count == 2
    assert run.resolve.call_count >= 2
    assert transport.get_current_user_context() is None
    assert (
        run.revoke.call_args.kwargs["attempt_id"]
        == run.mint.call_args.kwargs["attempt_id"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason",
    ["replay", "stopped", "superseded", "matrix", "revoked", "mismatch", "unavailable"],
)
async def test_closed_before_dispatch(run: SimpleNamespace, reason: str) -> None:
    if reason == "replay":
        run.claim.return_value = False
    elif reason == "stopped":
        run.execution.stop_requested_at = object()
    elif reason == "superseded":
        run.flow.config_revision += 1
    elif reason == "matrix":
        run.execution.trigger_event_details[runtime.MATRIX_OVERRIDES_KEY] = {}
    elif reason == "revoked":
        run.resolve.side_effect = PermissionError("private reason")
    elif reason == "mismatch":
        run.caller.user_id = str(uuid4())
    else:
        run.auth.return_value = None
    result = await runtime.run_code_flow(
        run.db, run.flow, run.execution, "worker", run.session
    )
    assert result["status"] == "FAILED" and "private" not in repr(result)
    run.handle.assert_not_awaited()
    if run.mint.called:
        run.revoke.assert_called_once()
    if reason == "replay":
        run.mint.assert_not_called()
        run.revoke.assert_not_called()


@pytest.mark.asyncio
async def test_stopped_while_waiting_for_approval(run: SimpleNamespace) -> None:
    async def resumed(*args: object) -> None:
        run.execution.stop_requested_at = object()
        async with transport.fresh_code_caller(run.caller):
            pytest.fail("stopped flow resumed")

    run.handle.side_effect = resumed
    result = await runtime.run_code_flow(
        run.db, run.flow, run.execution, "worker", run.session
    )
    run.handle.assert_awaited_once()
    run.revoke.assert_called_once()
    assert result["status"] == "FAILED"


@pytest.mark.asyncio
async def test_disabled_manual_and_matrix(run: SimpleNamespace) -> None:
    service = FlowTriggerService(run.db)
    run.flow.is_enabled = False
    run.resolve.side_effect = PermissionError
    with pytest.raises(PermissionError):
        await service.trigger_flow(
            run.flow.id,
            authorization_context=SimpleNamespace(user=SimpleNamespace(id=run.owner)),
        )
    run.flow.is_enabled = True
    run.resolve.side_effect = None
    with pytest.raises(PermissionError):
        await service.trigger_flow_matrix(run.flow.id, [{}])
    with pytest.raises(PermissionError):
        await service.trigger_flow(
            run.flow.id,
            authorization_context=SimpleNamespace(user=SimpleNamespace(id=uuid4())),
        )


@pytest.mark.asyncio
async def test_schedule_pins_review_before_dispatch(
    run: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from preloop.services import flow_trigger_service as triggers

    run.flow.trigger_event_source = "schedule"
    run.flow.schedule_config = {"cron": "0 9 * * *"}
    run.flow.name = "Report"
    run.flow.precheck = None
    service = FlowTriggerService(run.db)
    launch = AsyncMock()
    monkeypatch.setattr(service, "_start_flow_execution", launch)
    monkeypatch.setattr(
        service,
        "_gate_on_precheck",
        AsyncMock(side_effect=lambda flow, event, **kw: event),
    )
    monkeypatch.setattr(triggers, "get_nats_client", AsyncMock())
    monkeypatch.setattr(triggers, "flows_halted", lambda db, account: False)
    monkeypatch.setattr(
        runtime.crud_flow_execution, "get_running_by_flow", MagicMock(return_value=[])
    )
    monkeypatch.setattr(
        runtime.crud_flow_execution,
        "last_successful_scheduled_at",
        MagicMock(return_value=None),
    )
    assert await service.run_scheduled_tick(run.flow.id) == "suppressed_disabled"
    assert (
        await service.run_scheduled_tick(run.flow.id, expected_code_revision=7)
        == "suppressed_disabled"
    )
    run.resolve.assert_not_called()
    run.resolve.side_effect = PermissionError
    assert (
        await service.run_scheduled_tick(run.flow.id, expected_code_revision=8)
        == "suppressed_disabled"
    )
    launch.assert_not_awaited()
    run.resolve.side_effect = None
    assert (
        await service.run_scheduled_tick(run.flow.id, expected_code_revision=8)
        == "triggered"
    )
    event = launch.await_args.kwargs["event_data"]
    assert event[runtime.REVISION] == 8
    assert "private" not in repr(event)


def test_orchestrator_rejects_agent_override(run: SimpleNamespace) -> None:
    from preloop.services.flow_orchestrator import FlowExecutionOrchestrator

    run.flow.name = "Report"
    event = run.execution.trigger_event_details
    orchestrator = FlowExecutionOrchestrator(run.db, run.flow.id, event, MagicMock())
    orchestrator._get_flow_details()
    assert orchestrator.agent_type == "mcp_code" and orchestrator.ai_model is None
    event[runtime.MATRIX_OVERRIDES_KEY] = {"agent_type": "codex"}
    with pytest.raises(PermissionError):
        orchestrator._get_flow_details()


@pytest.mark.asyncio
async def test_scheduler_replaces_job_and_delayed_delivery_stays_pinned(
    run: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from preloop.sync import tasks
    from preloop.sync.services import flow_schedules as schedules

    flow = run.flow
    flow.trigger_event_source = "schedule"
    flow.schedule_config = {"cron": "0 9 * * *"}
    flow.name = "Report"
    monkeypatch.setattr(schedules, "get_db_session", lambda: iter([run.db]))
    monkeypatch.setattr(tasks, "get_db_session", lambda: iter([run.db]))
    monkeypatch.setattr(runtime.crud_flow, "get_scheduled", lambda db: [flow])
    publish = AsyncMock()
    monkeypatch.setattr(schedules.event_bus_service, "publish_task", publish)
    scheduler = MagicMock()
    scheduler.get_jobs.return_value = []
    schedules.sync_flow_schedule_jobs(scheduler)
    first = scheduler.add_job.call_args.kwargs
    await schedules.publish_flow_schedule_tick(*first["args"])
    publish.assert_awaited_once_with(
        "run_scheduled_flow", str(flow.id), expected_code_revision=8
    )
    queued = publish.await_args

    # A subsequent review with the same cron still replaces the job.
    scheduler.get_jobs.return_value = [
        SimpleNamespace(id=first["id"], args=first["args"])
    ]
    flow.config_revision = 9
    schedules.sync_flow_schedule_jobs(scheduler)
    assert scheduler.add_job.call_count == 2
    assert scheduler.add_job.call_args.kwargs["args"] == [*first["args"][:2], 9]
    await tasks.run_scheduled_flow(*queued.args[1:], **queued.kwargs)
    run.resolve.assert_not_called()

    # Ordinary jobs keep the same two scheduler arguments and legacy wire format.
    flow.agent_type = "codex"
    schedules.sync_flow_schedule_jobs(scheduler)
    ordinary = scheduler.add_job.call_args.kwargs["args"]
    assert ordinary == first["args"][:2]
    await schedules.publish_flow_schedule_tick(*ordinary)
    publish.assert_awaited_with("run_scheduled_flow", str(flow.id))


@pytest.mark.asyncio
async def test_protected_receipt_does_not_signal_retry(run: SimpleNamespace) -> None:
    run.handle.side_effect = None
    run.handle.return_value = SimpleNamespace(
        is_error=False,
        structured_content={"execution_id": str(run.execution.id), "state": "withheld"},
    )
    result = await runtime.run_code_flow(
        run.db, run.flow, run.execution, "worker", run.session
    )
    assert result["status"] == "SUCCEEDED"
    assert "Outcome withheld" in result["output_summary"]
    assert "reconcile before retrying" in result["output_summary"]
