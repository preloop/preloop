"""Tests for flow execution worker claim, dispatch, and recovery handoff."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_flow, crud_flow_execution
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import (
    FlowExecutionCreate,
    FlowExecutionUpdate,
)
from preloop.services.execution_recovery import ExecutionRecoveryService
from preloop.services.flow_execution_dispatcher import (
    EXECUTE_FLOW_TASK,
    dispatch_execute,
    flow_execution_worker_enabled,
)


@pytest.fixture
def flow_for_claim(db_session: Session, test_user: models.User) -> models.Flow:
    """Minimal enabled flow for claim lease tests."""
    flow = crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name=f"claim-test-{uuid.uuid4().hex[:8]}",
            prompt_template="hello",
            trigger_event_source="github",
            trigger_event_types=["test"],
            agent_type="openhands",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
            is_enabled=True,
            account_id=test_user.account_id,
        ),
        account_id=test_user.account_id,
    )
    db_session.commit()
    db_session.refresh(flow)
    return flow


def _create_pending_execution(
    db_session: Session, flow_id: uuid.UUID
) -> models.FlowExecution:
    execution = crud_flow_execution.create(
        db_session,
        obj_in=FlowExecutionCreate(
            flow_id=flow_id,
            status="PENDING",
            trigger_event_details={"source": "test"},
        ),
    )
    db_session.commit()
    db_session.refresh(execution)
    return execution


def test_claim_execution_second_worker_loses(
    db_session: Session, flow_for_claim
) -> None:
    """Two workers: first claim wins; second loses while lease is fresh."""
    execution = _create_pending_execution(db_session, flow_for_claim.id)

    claimed = crud_flow_execution.claim_execution(
        db_session,
        execution_id=execution.id,
        worker_id="worker-a",
        stale_after_seconds=120,
    )
    assert claimed is not None
    assert claimed.orchestrator_worker_id == "worker-a"
    assert claimed.orchestrator_heartbeat_at is not None

    lost = crud_flow_execution.claim_execution(
        db_session,
        execution_id=execution.id,
        worker_id="worker-b",
        stale_after_seconds=120,
    )
    assert lost is None

    # Same worker can re-claim (heartbeat refresh path).
    again = crud_flow_execution.claim_execution(
        db_session,
        execution_id=execution.id,
        worker_id="worker-a",
        stale_after_seconds=120,
    )
    assert again is not None
    assert again.orchestrator_worker_id == "worker-a"


def test_claim_execution_stale_lease_reclaimable(
    db_session: Session, flow_for_claim
) -> None:
    """Another worker can reclaim after heartbeat goes stale."""
    execution = _create_pending_execution(db_session, flow_for_claim.id)
    claimed = crud_flow_execution.claim_execution(
        db_session,
        execution_id=execution.id,
        worker_id="worker-a",
        stale_after_seconds=120,
    )
    assert claimed is not None

    stale_time = datetime.now(timezone.utc) - timedelta(seconds=300)
    claimed.orchestrator_heartbeat_at = stale_time
    db_session.add(claimed)
    db_session.commit()

    reclaimed = crud_flow_execution.claim_execution(
        db_session,
        execution_id=execution.id,
        worker_id="worker-b",
        stale_after_seconds=120,
    )
    assert reclaimed is not None
    assert reclaimed.orchestrator_worker_id == "worker-b"


def test_exclusive_claim_blocks_same_worker_but_preserves_recovery(
    db_session: Session, flow_for_claim
) -> None:
    """Triage's exclusive mode retains heartbeat, release and stale takeover."""
    execution = _create_pending_execution(db_session, flow_for_claim.id)
    options = {
        "execution_id": execution.id,
        "worker_id": "worker-a",
        "allow_same_worker": False,
    }
    first = crud_flow_execution.claim_execution(db_session, **options)
    assert first is not None
    assert crud_flow_execution.claim_execution(db_session, **options) is None
    assert crud_flow_execution.touch_heartbeat(
        db_session, execution_id=execution.id, worker_id="worker-a"
    )
    assert crud_flow_execution.release_claim(
        db_session, execution_id=execution.id, worker_id="worker-a"
    )
    released = crud_flow_execution.claim_execution(db_session, **options)
    assert released is not None
    released.orchestrator_heartbeat_at = datetime.now(timezone.utc) - timedelta(
        seconds=300
    )
    db_session.commit()
    assert crud_flow_execution.claim_execution(db_session, **options) is not None


@pytest.mark.asyncio
async def test_local_triage_callbacks_use_the_worker_claim_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeated local callbacks cannot directly start unclaimed orchestration."""
    from preloop.services.flow_trigger_service import FlowTriggerService

    callbacks = []
    service = FlowTriggerService(MagicMock())
    monkeypatch.setattr(service, "_flows_halted", lambda _: False)
    local_db = MagicMock()
    monkeypatch.setattr(service, "_create_orchestrator_session", lambda: local_db)
    monkeypatch.setattr(
        "preloop.models.crud.crud_issue_lifecycle.has_triage_execution",
        lambda *args, **kwargs: True,
    )
    monkeypatch.setattr(
        "preloop.services.flow_execution_dispatcher.flow_execution_worker_enabled",
        lambda: False,
    )
    claim = AsyncMock(return_value={"status": "completed"})
    direct = AsyncMock()
    monkeypatch.setattr(
        "preloop.services.flow_execution_runner.claim_and_run_execution", claim
    )
    monkeypatch.setattr(
        "preloop.services.flow_execution_runner.run_existing_execution", direct
    )
    scheduled_tasks: list[MagicMock] = []

    def _capture_task(coro: object) -> MagicMock:
        # Keep the coroutine to run below and hand back a task stand-in, since
        # the dispatch site retains the task and attaches a done-callback.
        callbacks.append(coro)
        task = MagicMock()
        scheduled_tasks.append(task)
        return task

    monkeypatch.setattr(
        "preloop.services.flow_trigger_service.asyncio.create_task", _capture_task
    )
    monkeypatch.setattr("preloop.services.flow_trigger_service._LOCAL_RUN_TASKS", set())
    execution = MagicMock(id=uuid.uuid4(), status="PENDING")
    flow = MagicMock(account_id=uuid.uuid4())
    await service._start_flow_execution(flow, {}, None, precreated_execution=execution)
    await service._start_flow_execution(flow, {}, None, precreated_execution=execution)
    assert len(callbacks) == 2
    assert all(task.add_done_callback.call_count == 1 for task in scheduled_tasks)
    await asyncio.gather(*callbacks)
    assert claim.await_count == 2
    assert all(call.args == (str(execution.id),) for call in claim.await_args_list)
    direct.assert_not_awaited()


@pytest.mark.asyncio
async def test_kubernetes_job_retry_requires_current_claim(
    db_session: Session, flow_for_claim: models.Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worker that loses its lease during backoff cannot submit another Job."""
    from kubernetes_asyncio.client.exceptions import ApiException

    from preloop.agents import container
    from preloop.services import flow_orchestrator

    execution = _create_pending_execution(db_session, flow_for_claim.id)
    execution_id = execution.id
    orchestrator = flow_orchestrator.FlowExecutionOrchestrator(
        db_session, flow_for_claim.id, {}, AsyncMock()
    )
    orchestrator.flow = flow_for_claim
    orchestrator.execution_log = crud_flow_execution.claim_execution(
        db_session, execution_id=execution_id, worker_id="worker-a"
    )
    assert orchestrator.execution_log is not None
    orchestrator._orchestrator_worker_id = "worker-a"
    executor = container.ContainerAgentExecutor(
        "codex", {}, "example/agent:latest", use_kubernetes=True
    )
    monkeypatch.setattr(
        flow_orchestrator,
        "create_executor_for_execution",
        MagicMock(return_value=executor),
    )
    monkeypatch.setattr(executor, "_init_kubernetes_clients", AsyncMock())
    batch = AsyncMock()
    executor._k8s_batch_api = batch
    batch.create_namespaced_job.side_effect = [ApiException(status=503), None]

    async def transfer_claim(_delay: float) -> None:
        assert crud_flow_execution.release_claim(
            db_session, execution_id=execution_id, worker_id="worker-a"
        )
        assert crud_flow_execution.claim_execution(
            db_session, execution_id=execution_id, worker_id="worker-b"
        )

    monkeypatch.setattr(container, "_sleep_before_job_create_retry", transfer_claim)
    monkeypatch.setattr(container.settings, "agent_job_create_max_attempts", 2)
    with pytest.raises(asyncio.CancelledError, match="Execution lease changed"):
        await orchestrator._start_agent_session(
            {
                "agent_type": "codex",
                "agent_config": {},
                "execution_id": str(execution_id),
                "flow_id": str(flow_for_claim.id),
                "prompt": "hello",
            }
        )
    batch.create_namespaced_job.assert_awaited_once()
    # Nothing was launched before, so an unreachable second execution cluster
    # must not hold this launch back.
    assert executor.launch_is_first is True


def test_touch_heartbeat_and_release(db_session: Session, flow_for_claim) -> None:
    execution = _create_pending_execution(db_session, flow_for_claim.id)
    claimed = crud_flow_execution.claim_execution(
        db_session,
        execution_id=execution.id,
        worker_id="worker-a",
        stale_after_seconds=120,
    )
    first_hb = claimed.orchestrator_heartbeat_at

    assert crud_flow_execution.touch_heartbeat(
        db_session, execution_id=execution.id, worker_id="worker-a"
    )
    db_session.refresh(claimed)
    assert claimed.orchestrator_heartbeat_at >= first_hb

    assert not crud_flow_execution.touch_heartbeat(
        db_session, execution_id=execution.id, worker_id="worker-other"
    )

    assert crud_flow_execution.release_claim(
        db_session, execution_id=execution.id, worker_id="worker-a"
    )
    db_session.refresh(claimed)
    assert claimed.orchestrator_worker_id is None
    assert claimed.orchestrator_heartbeat_at is None


@pytest.mark.asyncio
async def test_dispatch_execute_publishes_when_flag_on() -> None:
    execution_id = str(uuid.uuid4())
    mock_ack = MagicMock()
    mock_ack.stream = "tasks"
    mock_ack.seq = 1

    with (
        patch(
            "preloop.services.flow_execution_dispatcher.flow_execution_worker_enabled",
            return_value=True,
        ),
        patch(
            "preloop.services.flow_execution_dispatcher.event_bus_service.publish_task",
            new_callable=AsyncMock,
            return_value=mock_ack,
        ) as publish,
    ):
        ok = await dispatch_execute(execution_id)
        assert ok is True
        publish.assert_awaited_once_with(EXECUTE_FLOW_TASK, execution_id=execution_id)


@pytest.mark.asyncio
async def test_dispatch_execute_local_fallback_when_flag_off() -> None:
    called = {"n": 0}

    async def fallback() -> None:
        called["n"] += 1

    with patch(
        "preloop.services.flow_execution_dispatcher.flow_execution_worker_enabled",
        return_value=False,
    ):
        ok = await dispatch_execute(str(uuid.uuid4()), local_fallback=fallback)
        assert ok is True
        assert called["n"] == 1


@pytest.mark.asyncio
async def test_recovery_uses_redispatch_when_flag_on(
    db_session: Session,
) -> None:
    service = ExecutionRecoveryService()
    with (
        patch(
            "preloop.services.flow_execution_dispatcher.flow_execution_worker_enabled",
            return_value=True,
        ),
        patch(
            "preloop.services.flow_execution_dispatcher.claim_stale_after_seconds",
            return_value=120,
        ),
        patch.object(
            service,
            "_redispatch_stale_executions",
            new_callable=AsyncMock,
            return_value=3,
        ) as redisp,
    ):
        count = await service.recover_orphaned_executions(db_session)
        assert count == 3
        redisp.assert_awaited_once()
        assert redisp.await_args.kwargs["stale_after_seconds"] == 120


@pytest.mark.asyncio
async def test_redispatch_calls_execute_and_resume(
    db_session: Session, flow_for_claim
) -> None:
    pending = _create_pending_execution(db_session, flow_for_claim.id)
    running = crud_flow_execution.create(
        db_session,
        obj_in=FlowExecutionCreate(
            flow_id=flow_for_claim.id,
            status="RUNNING",
            trigger_event_details={},
        ),
    )
    running.agent_session_reference = "agent-session-1"
    db_session.add(running)
    db_session.commit()

    service = ExecutionRecoveryService()
    with (
        patch.object(
            crud_flow_execution,
            "list_stale_or_unclaimed_active",
            return_value=[pending, running],
        ),
        patch(
            "preloop.services.flow_execution_dispatcher.dispatch_execute",
            new_callable=AsyncMock,
            return_value=True,
        ) as de,
        patch(
            "preloop.services.flow_execution_dispatcher.dispatch_resume",
            new_callable=AsyncMock,
            return_value=True,
        ) as dr,
    ):
        count = await service._redispatch_stale_executions(
            db_session, stale_after_seconds=120
        )
        assert count == 2
        de.assert_awaited()
        dr.assert_awaited()
        execute_ids = {call.args[0] for call in de.await_args_list}
        resume_ids = {call.args[0] for call in dr.await_args_list}
        assert pending.id in execute_ids
        assert running.id in resume_ids


def test_flow_execution_worker_enabled_reads_settings() -> None:
    with patch("preloop.services.flow_execution_dispatcher.settings") as mock_settings:
        mock_settings.flow_execution_worker_enabled = True
        assert flow_execution_worker_enabled() is True
        mock_settings.flow_execution_worker_enabled = False
        assert flow_execution_worker_enabled() is False


@pytest.mark.asyncio
async def test_execute_upgrades_to_resume_when_session_exists(
    db_session: Session, flow_for_claim
) -> None:
    """execute_flow must not start a second agent if a session ref already exists."""
    from preloop.services import flow_execution_runner as runner

    execution = _create_pending_execution(db_session, flow_for_claim.id)
    execution.status = "RUNNING"
    execution.agent_session_reference = "existing-job"
    db_session.add(execution)
    db_session.commit()

    claimed = crud_flow_execution.claim_execution(
        db_session,
        execution_id=execution.id,
        worker_id="worker-a",
        stale_after_seconds=120,
    )
    assert claimed is not None

    resume_mock = AsyncMock()
    run_mock = AsyncMock()
    with (
        patch.object(runner, "get_orchestrator_worker_id", return_value="worker-a"),
        patch.object(runner, "claim_stale_after_seconds", return_value=120),
        patch.object(runner, "get_nats_client", new_callable=AsyncMock),
        patch.object(runner, "resume_existing_execution", resume_mock),
        patch.object(runner, "run_existing_execution", run_mock),
        patch.object(runner, "get_db_session", return_value=iter([db_session])),
        patch(
            "preloop.services.flow_execution_runner.crud_flow_execution.claim_execution",
            return_value=claimed,
        ),
        patch(
            "preloop.services.flow_execution_runner.crud_flow_execution.release_claim",
            return_value=True,
        ),
    ):
        result = await runner.claim_and_run_execution(str(execution.id), resume=False)

    assert result["status"] == "completed"
    resume_mock.assert_awaited_once()
    run_mock.assert_not_awaited()
    assert resume_mock.await_args.args[1] == "existing-job"


@pytest.mark.asyncio
async def test_evacuate_owned_claims_redispatches(
    db_session: Session, flow_for_claim
) -> None:
    from preloop.services import flow_execution_runner as runner

    running = crud_flow_execution.create(
        db_session,
        obj_in=FlowExecutionCreate(
            flow_id=flow_for_claim.id,
            status="RUNNING",
            trigger_event_details={},
        ),
    )
    running.agent_session_reference = "job-1"
    db_session.add(running)
    db_session.commit()

    claimed = crud_flow_execution.claim_execution(
        db_session,
        execution_id=running.id,
        worker_id="evacuate-worker",
        stale_after_seconds=120,
    )
    assert claimed is not None

    with (
        patch.object(runner, "get_db_session", return_value=iter([db_session])),
        patch.object(db_session, "close"),
        patch(
            "preloop.services.flow_execution_runner.dispatch_resume",
            new_callable=AsyncMock,
            return_value=True,
        ) as dr,
        patch(
            "preloop.services.flow_execution_runner.dispatch_execute",
            new_callable=AsyncMock,
            return_value=True,
        ) as de,
    ):
        count = await runner.evacuate_owned_claims(worker_id="evacuate-worker")

    assert count == 1
    dr.assert_awaited_once()
    de.assert_not_awaited()
    refreshed = crud_flow_execution.get(db_session, id=running.id)
    assert refreshed is not None
    assert refreshed.orchestrator_worker_id is None


@pytest.mark.asyncio
async def test_resume_terminal_merges_pr_binding_into_notify() -> None:
    """A drained resume must keep the MCP-recorded pr_url for success comments."""

    from types import SimpleNamespace

    from preloop.services.flow_execution_runner import resume_existing_execution

    orchestrator = MagicMock()

    orchestrator.settle_commit_status = AsyncMock()

    orchestrator._explain_schema_rejection = lambda result: result
    orchestrator.execution_log = SimpleNamespace(
        id=uuid.uuid4(),
        result={"pr_url": "https://github.com/acme/app/pull/7"},
    )
    orchestrator.flow = SimpleNamespace(agent_type="codex", agent_config={})
    orchestrator.agent_type = "codex"
    orchestrator._get_flow_details = MagicMock()
    orchestrator._monitor_agent_execution = AsyncMock(
        return_value={"status": "SUCCEEDED", "result": {"ok": True}}
    )
    orchestrator._update_execution_log = AsyncMock()
    orchestrator._notify_terminal = AsyncMock()
    orchestrator._sync_runtime_session = MagicMock()
    orchestrator._revoke_execution_runtime_tokens = MagicMock()

    executor = MagicMock()
    executor.aclose = None
    executor.cleanup = None

    with patch(
        "preloop.agents.create_agent_executor",
        return_value=executor,
    ):
        await resume_existing_execution(orchestrator, "agent-session-ref")

    merged = orchestrator._notify_terminal.await_args.kwargs["result"]
    assert merged["pr_url"] == "https://github.com/acme/app/pull/7"
    assert merged["ok"] is True
    assert (
        orchestrator._update_execution_log.await_args.kwargs["result"]["pr_url"]
        == "https://github.com/acme/app/pull/7"
    )


@pytest.mark.asyncio
async def test_missing_flow_preflight_terminates_claimed_execution(
    db_session: Session, flow_for_claim
) -> None:
    """A missing flow cannot leave acknowledged work pending for rediscovery."""
    from preloop.services import flow_execution_runner as runner

    execution = _create_pending_execution(db_session, flow_for_claim.id)
    ack = AsyncMock()
    with (
        patch.object(runner, "get_db_session", return_value=iter([db_session])),
        patch.object(db_session, "close"),
        patch.object(runner.crud_flow, "get", return_value=None),
        patch.object(runner, "run_existing_execution", new_callable=AsyncMock) as run,
    ):
        result = await runner.claim_and_run_execution(str(execution.id), ack=ack)
    assert result["status"] == "missing_flow"
    ack.assert_awaited_once()
    run.assert_not_awaited()
    db_session.refresh(execution)
    assert execution.status == "FAILED"
    assert execution.end_time is not None
    assert execution.failure_category == "runner_error"
    assert execution.orchestrator_worker_id is None
    assert "Flow no longer exists" in execution.error_message


def test_claim_refuses_a_queued_execution_stopped_from_the_console(
    db_session: Session, flow_for_claim
) -> None:
    """A run stopped while queued is never picked up afterwards.

    The console stop writes STOPPED on the row itself, but the dispatch
    message for that run can still be sitting in a worker's queue. The claim
    is what decides whether it starts, and it only claims a row in an active
    orchestrator status, so the stop holds without a runtime ever existing.
    """
    execution = _create_pending_execution(db_session, flow_for_claim.id)

    crud_flow_execution.update(
        db_session,
        db_obj=execution,
        obj_in=FlowExecutionUpdate(
            status="STOPPED",
            error_message="Manually stopped by user",
            end_time=datetime.now(timezone.utc),
        ),
    )
    db_session.commit()

    assert (
        crud_flow_execution.claim_execution(
            db_session,
            execution_id=execution.id,
            worker_id="worker-a",
            stale_after_seconds=120,
        )
        is None
    )


@pytest.mark.asyncio
async def test_redelivery_during_cold_pull_launches_and_comments_once(
    db_session: Session, flow_for_claim: models.Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A broker redelivery before a session reference exists cannot reenter."""
    from aiodocker.exceptions import DockerError
    from preloop.agents.container import ContainerAgentExecutor
    from preloop.services import flow_execution_runner as runner
    from preloop.services.jira_pr_writeback import write_pull_request_to_jira
    from preloop.sync.tasks import execute_flow

    execution = _create_pending_execution(db_session, flow_for_claim.id)
    execution_id = str(execution.id)
    started, release = asyncio.Event(), asyncio.Event()
    docker, tracker = AsyncMock(), AsyncMock()
    docker.system.info.return_value = {"ID": "fixture-daemon"}
    docker.images.inspect.side_effect = DockerError(404, {"message": "cold"})
    docker.containers.create.return_value.id = "fixture-agent"
    docker.containers.create.return_value.show = AsyncMock(
        return_value={"Config": {"User": "root"}}
    )

    async def pull(image: str, *, stream: bool) -> AsyncIterator[dict]:
        assert stream
        yield {"status": "pulling"}
        started.set()
        await release.wait()

    async def run_agent(orchestrator: object) -> None:
        agent = ContainerAgentExecutor("fixture", {}, "example.com/fixture")
        agent._docker_client = docker
        await agent.start(
            {
                "flow_id": str(flow_for_claim.id),
                "execution_id": execution_id,
                "prompt": "fixture",
            }
        )
        await write_pull_request_to_jira(
            jira_client=tracker,
            issue_key="EX-1",
            pr_url="https://example.com/r/pull/1",
            branch="example",
            execution_id=execution_id,
        )

    def sessions() -> Iterator[Session]:
        return iter(
            [
                Session(
                    bind=db_session.connection(),
                    join_transaction_mode="create_savepoint",
                )
            ]
        )

    docker.images.pull = MagicMock(side_effect=pull)
    monkeypatch.setattr(runner, "get_db_session", sessions)
    monkeypatch.setattr(runner, "claim_stale_after_seconds", lambda: 1)
    monkeypatch.setattr(runner, "flows_halted", lambda *args: False)
    monkeypatch.setattr(runner, "get_nats_client", AsyncMock())
    monkeypatch.setattr(runner, "run_existing_execution", run_agent)
    from preloop.sync.services.nats_worker import PreloopSyncNatsWorker

    monkeypatch.setenv("FLOW_EXECUTION_DRAIN_SECONDS", "30")
    worker = PreloopSyncNatsWorker(
        "nats://example.invalid", "flow", tasks_allowlist=["execute_flow"]
    )
    owner = asyncio.create_task(execute_flow(execution_id))
    worker._inflight.add(owner)
    drain = None
    try:
        await asyncio.wait_for(started.wait(), 5)
        drain = asyncio.create_task(worker.begin_drain())
        db_session.expire_all()
        first = crud_flow_execution.get(
            db_session, id=execution_id
        ).orchestrator_heartbeat_at
        await asyncio.sleep(1.1)
        db_session.expire_all()
        renewed = crud_flow_execution.get(
            db_session, id=execution_id
        ).orchestrator_heartbeat_at
        assert renewed > first
        for _ in range(2):
            assert (await execute_flow(execution_id))["status"] == "skipped"
    finally:
        release.set()
        await owner
        if drain is not None:
            await drain
    docker.images.pull.assert_called_once()
    docker.containers.create.assert_awaited_once()
    docker.containers.create.return_value.start.assert_awaited_once()
    tracker.add_comment.assert_awaited_once()


def test_terminal_effects_can_only_be_reserved_once(
    db_session: Session, flow_for_claim: models.Flow
) -> None:
    """A later finalizer cannot acquire an already committed notification."""
    execution = _create_pending_execution(db_session, flow_for_claim.id)
    assert crud_flow_execution.claim_terminal_effects(
        db_session, execution_id=execution.id
    )
    assert not crud_flow_execution.claim_terminal_effects(
        db_session, execution_id=execution.id
    )
