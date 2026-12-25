"""A run stopped by a ceiling or a loop still delivers what the agent wrote."""

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from starlette.websockets import WebSocketDisconnect

from preloop.agents import remote_runner
from preloop.agents.remote_runner import RemoteRunnerExecutor
from preloop.api.endpoints import runners
from preloop.models import models
from preloop.models.crud import crud_account, crud_flow, crud_flow_execution
from preloop.models.crud.flow_runner import crud_flow_runner
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import (
    FlowExecutionCreate,
    FlowExecutionUpdate,
)
from preloop.services.flow_execution_limits import (
    execution_budget_note,
    mark_execution_budget_exceeded,
    resolve_execution_limits,
)
from preloop.services.flow_orchestrator import FlowExecutionOrchestrator
from preloop.services.review_completion_evidence import (
    result_availability,
    result_is_partial,
)

CEILING = (
    "Execution budget exceeded: execution turn ceiling reached: 120 turns used "
    "(limit agent_config.limits.max_turns=120)"
)
#: The shape a CI triage agent has on disk halfway through its work.
REPORT = {
    "outcome": "founder",
    "diagnosis": (
        "services 6/7 fails in test_review_effect_and_feedback with "
        "KeyError: 'current_effect'. The reviewer fixture lacks approval rights."
    ),
    "jobs": [
        {"name": "services 6/7", "classification": "test", "repaired": False},
        {"name": "unit 6/7", "classification": "test", "repaired": False},
    ],
}
HARNESS_FAILURE = {
    "status": "failure",
    "harness": "codex_cli",
    "session_id": "5f0c9a52-6f0e-4a55-9d3f-0d6f3a1c2b7e",
}

Leased = tuple[models.FlowRunner, models.FlowExecution, models.Flow]


@pytest.fixture
def leased(db_session: Session) -> Leased:
    """A host-profile run held by a connected runner."""
    account = crud_account.create(
        db_session, obj_in={"organization_name": "Interrupted runs"}
    )
    flow = crud_flow.create(
        db_session,
        account_id=account.id,
        flow_in=FlowCreate(
            name="Failure triage",
            account_id=account.id,
            agent_type="codex",
            agent_config={"limits": {"max_turns": 120}},
            prompt_template="Diagnose the failed pipeline",
            trigger_event_source="webhook",
            trigger_event_types=["webhook"],
        ),
    )
    execution = crud_flow_execution.create(
        db_session, obj_in=FlowExecutionCreate(flow_id=flow.id, status="RUNNING")
    )
    runner = crud_flow_runner.create(
        db_session,
        obj_in={
            "account_id": account.id,
            "name": "local runner",
            "token_hash": "test-token",
            "status": "busy",
            "concurrency": 1,
        },
    )
    assignment = crud_flow_runner.create_assignment(
        db_session,
        runner_id=runner.id,
        execution_id=execution.id,
        pending_job={
            "execution_id": str(execution.id),
            "agent_type": "codex",
            "completion_protocol": "host_exec",
            "host_exec_profile": "native",
        },
    )
    assignment.reported_status = "RUNNING"
    db_session.commit()
    return runner, execution, flow


async def report_exit(
    monkeypatch: pytest.MonkeyPatch,
    db: Session,
    runner_id: UUID,
    execution_id: UUID,
    **fields: Any,
) -> None:
    """Deliver one runner completion through the real socket handler."""
    socket = MagicMock()
    socket.accept = AsyncMock()
    socket.send_json = AsyncMock()
    message = {
        "type": "complete",
        "execution_id": str(execution_id),
        "status": "FAILED",
        "exit_code": 1,
        "error": "host execution reported a structured failure",
        "completion_protocol": "host_exec",
        "host_exec_profile": "native",
        "result": dict(HARNESS_FAILURE),
        **fields,
    }
    socket.receive_json = AsyncMock(side_effect=[message, WebSocketDisconnect()])
    runner = crud_flow_runner.get(db, id=runner_id)
    monkeypatch.setattr(runners, "_authenticate_runner", lambda *args: runner)
    monkeypatch.setattr(runners, "emit_runner_updated", MagicMock())
    monkeypatch.setattr(
        runners, "job_for_runner_replay", lambda db, pending_job, **kwargs: pending_job
    )
    monkeypatch.setattr(runners, "prepare_runner_delivery", AsyncMock(return_value={}))
    await runners.runner_ws(socket, runner_id, db)
    db.expire_all()


@pytest.mark.asyncio
async def test_a_turn_ceiling_keeps_the_report_and_the_reason(
    db_session: Session, leased: Leased, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway fails the row first; the runner's report arrives second."""
    runner, execution, _ = leased
    runner_id, execution_id = runner.id, execution.id
    mark_execution_budget_exceeded(db_session, execution, CEILING)
    db_session.commit()

    await report_exit(
        monkeypatch, db_session, runner_id, execution_id, agent_result=REPORT
    )

    saved = crud_flow_execution.get(db_session, id=execution_id)
    assert (saved.status, saved.failure_category) == ("FAILED", "budget_exceeded")
    assert saved.error_message == CEILING
    assert {key: saved.result[key] for key in REPORT} == REPORT
    assert "status" not in saved.result
    assert result_availability(saved) == "available"
    assert result_is_partial(saved)
    assert crud_flow_runner.get(db_session, id=runner_id).current_execution_id is None


@pytest.mark.asyncio
async def test_a_ceiling_without_a_report_stays_empty(
    db_session: Session, leased: Leased, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Harness facts are not an answer, so they are not delivered as one."""
    runner, execution, _ = leased
    runner_id, execution_id = runner.id, execution.id
    mark_execution_budget_exceeded(db_session, execution, CEILING)
    db_session.commit()

    await report_exit(monkeypatch, db_session, runner_id, execution_id)

    saved = crud_flow_execution.get(db_session, id=execution_id)
    assert saved.result is None
    assert result_availability(saved) == "absent"
    assert not result_is_partial(saved)


@pytest.mark.asyncio
async def test_a_failure_the_runner_reports_first_keeps_the_report(
    db_session: Session, leased: Leased, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, execution, _ = leased
    execution_id = execution.id
    await report_exit(
        monkeypatch, db_session, runner.id, execution_id, agent_result=REPORT
    )
    saved = crud_flow_execution.get(db_session, id=execution_id)
    assert saved.status == "FAILED"
    assert saved.result["diagnosis"] == REPORT["diagnosis"]
    assert saved.result["harness"] == "codex_cli"
    # The agent process failed; nobody cut it off.
    assert not result_is_partial(saved)


@pytest.mark.asyncio
async def test_a_tool_loop_stop_keeps_the_report_and_the_reason(
    db_session: Session, leased: Leased, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The halt acknowledgment must not turn a loop into a plain stop."""
    runner, execution, flow = leased
    runner_id, execution_id = runner.id, execution.id
    executor = RemoteRunnerExecutor.__new__(RemoteRunnerExecutor)
    executor.db = db_session
    orchestrator = FlowExecutionOrchestrator(db_session, flow.id, {}, None)
    orchestrator.execution_log = execution
    loop = "The agent repeated clocksleep, clocksleep, Bash"
    orchestrator._record_stop_before_exit(executor, loop, "agent_tool_loop")
    await executor.stop(f"runner:{runner_id}:{execution_id}")
    assignment = crud_flow_runner.get_assignment(
        db_session, runner_id=runner_id, execution_id=execution_id
    )
    assert assignment is not None and assignment.halt_requested

    sleeps = 0

    async def runner_exits(_: float) -> None:
        nonlocal sleeps
        sleeps += 1
        if sleeps == 2:
            await report_exit(
                monkeypatch,
                db_session,
                runner_id,
                execution_id,
                status="STOPPED",
                exit_code=-1,
                error="",
                result=None,
                agent_result=REPORT,
            )

    monkeypatch.setattr(remote_runner.asyncio, "sleep", runner_exits)
    captured = await executor.get_result_artifact(f"runner:{runner_id}:{execution_id}")

    assert sleeps == 2
    assert captured is not None and captured["jobs"] == REPORT["jobs"]
    saved = crud_flow_execution.get(db_session, id=execution_id)
    assert (saved.status, saved.failure_category) == ("FAILED", "agent_tool_loop")
    assert saved.error_message == loop
    assert result_is_partial(saved)


@pytest.mark.asyncio
async def test_waiting_for_a_report_is_bounded(
    db_session: Session, leased: Leased, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A silent runner delays finalization by the bound; an offline one by nothing."""
    runner, execution, _ = leased
    reference = f"runner:{runner.id}:{execution.id}"
    executor = RemoteRunnerExecutor.__new__(RemoteRunnerExecutor)
    executor.db = db_session
    sleep = AsyncMock()
    monkeypatch.setattr(remote_runner.asyncio, "sleep", sleep)

    # A live run is never waited for: parking reads the result mid-run.
    assert await executor.get_result_artifact(reference) is None
    sleep.assert_not_awaited()

    mark_execution_budget_exceeded(db_session, execution, CEILING)
    assert await executor.get_result_artifact(reference) is None
    assert sleep.await_count == remote_runner.STOPPED_REPORT_WAIT_ATTEMPTS

    sleep.reset_mock()
    crud_flow_runner.get(db_session, id=runner.id).status = "offline"
    db_session.commit()
    assert await executor.get_result_artifact(reference) is None
    sleep.assert_not_awaited()


def test_finalization_without_a_result_keeps_a_late_report(
    db_session: Session, leased: Leased
) -> None:
    """The controller may stop waiting just before the report is stored."""
    _, execution, _ = leased
    mark_execution_budget_exceeded(db_session, execution, CEILING)
    valid = {"valid": True, "errors": [], "error_count": 0}
    assert crud_flow_execution.attach_interrupted_result(
        db_session, db_obj=execution, result=dict(REPORT), validation=valid
    )
    crud_flow_execution.update(
        db_session,
        db_obj=execution,
        obj_in=FlowExecutionUpdate(
            status="FAILED",
            result=None,
            # What the finalizer concludes when it saw no result.
            result_schema_validation={
                "valid": False,
                "errors": [{"path": "$", "message": "no result"}],
                "error_count": 1,
            },
        ),
    )
    assert execution.result["diagnosis"] == REPORT["diagnosis"]
    assert execution.result_schema_validation == valid


def test_a_captured_result_is_never_replaced(
    db_session: Session, leased: Leased
) -> None:
    _, execution, _ = leased
    execution.result = {"diagnosis": "captured first"}
    mark_execution_budget_exceeded(db_session, execution, CEILING)
    assert not crud_flow_execution.attach_interrupted_result(
        db_session, db_obj=execution, result=dict(REPORT)
    )
    assert execution.result == {"diagnosis": "captured first"}


def test_a_controller_stop_never_rewrites_a_finished_run(
    db_session: Session, leased: Leased
) -> None:
    _, execution, _ = leased
    execution.status = "SUCCEEDED"
    db_session.commit()
    assert not crud_flow_execution.record_controller_failure(
        db_session,
        execution_id=execution.id,
        error_message="loop",
        failure_category="agent_tool_loop",
    )
    assert execution.status == "SUCCEEDED"


@pytest.mark.parametrize(
    ("status", "category", "partial"),
    [
        ("FAILED", "budget_exceeded", True),
        ("FAILED", "default_limit_reached", True),
        ("FAILED", "agent_tool_loop", True),
        ("STOPPED", "cancelled", True),
        ("FAILED", "agent_reported_failure", False),
        ("SUCCEEDED", None, False),
    ],
)
def test_partial_means_the_run_was_cut_off(
    status: str, category: str | None, partial: bool
) -> None:
    execution = SimpleNamespace(
        status=status,
        failure_category=category,
        result=dict(REPORT),
        startup_receipt={"_completion": {"capture_state": "captured"}},
    )
    assert result_is_partial(execution) is partial


def test_the_agent_is_told_its_budget() -> None:
    limits = resolve_execution_limits(
        {"limits": {"max_turns": 120, "max_total_tokens": 12_000_000}}
    )
    note = execution_budget_note(limits)
    assert "120 model requests or 12,000,000 total tokens" in note
    assert "/workspace/result.json" in note and "partial" in note
    # A run that answers with its final message has no file to write.
    assert "result.json" not in execution_budget_note(limits, result_file=False)
    assert execution_budget_note(resolve_execution_limits({"limits": {}})) == ""


@pytest.mark.parametrize("limits", [{"max_turns": 120}, {}])
def test_the_resolved_prompt_states_the_budget(
    db_session: Session, leased: Leased, limits: dict[str, int]
) -> None:
    from preloop.services.flow_orchestrator import FLOW_SUCCESS_INSTRUCTION

    _, execution, flow = leased
    flow.agent_config = {"limits": limits}
    orchestrator = FlowExecutionOrchestrator(db_session, flow.id, {}, None)
    orchestrator.flow = flow
    orchestrator.execution_log = execution
    prompt = asyncio.run(orchestrator._resolve_prompt())
    assert ("Run budget:" in prompt) is bool(limits)
    assert prompt.endswith(FLOW_SUCCESS_INSTRUCTION)


@pytest.mark.parametrize("stopped", [True, False], ids=["ceiling", "finished"])
def test_the_result_endpoint_marks_a_stopped_run_partial(
    db_session: Session,
    client: TestClient,
    test_user: models.User,
    stopped: bool,
) -> None:
    """A caller reads the report and learns whether the agent had finished."""
    flow = crud_flow.create(
        db_session,
        account_id=test_user.account_id,
        flow_in=FlowCreate(
            name="Failure triage",
            account_id=test_user.account_id,
            agent_type="codex",
            agent_config={"limits": {"max_turns": 120}},
            prompt_template="Diagnose the failed pipeline",
            trigger_event_source="webhook",
            trigger_event_types=["webhook"],
        ),
    )
    execution = crud_flow_execution.create(
        db_session, obj_in=FlowExecutionCreate(flow_id=flow.id, status="RUNNING")
    )
    if stopped:
        mark_execution_budget_exceeded(db_session, execution, CEILING)
        assert crud_flow_execution.attach_interrupted_result(
            db_session, db_obj=execution, result=REPORT
        )
    else:
        crud_flow_execution.update(
            db_session,
            db_obj=execution,
            obj_in=FlowExecutionUpdate(status="SUCCEEDED", result=REPORT),
        )

    response = client.get(f"/api/v1/flows/executions/{execution.id}/result")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["result"] == REPORT
    assert body["status"] == ("FAILED" if stopped else "SUCCEEDED")
    assert body["partial"] is stopped
