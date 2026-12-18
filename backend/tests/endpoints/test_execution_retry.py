"""One direct retry of a stopped repair, with no controller or provider I/O."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, create_autospec
from uuid import UUID

import pytest
from fastapi import HTTPException

from preloop.api.endpoints import console_work, flows, work_cases
from preloop.models import crud, models
from preloop.models.crud.flow_feedback import RepairRetryConflictError
from preloop.services import flow_trigger_service
from preloop.services.execution_visibility import without_result_usage
from tests.conftest import maybe_await

ACCOUNT, FLOW, RUN, PUBLISHER, THREAD, CHILD = (UUID(int=i) for i in range(1, 7))


def repair(status: str = "FAILED") -> models.FlowExecution:
    """Build an unattached controller snapshot."""
    return models.FlowExecution(
        id=RUN,
        flow_id=FLOW,
        status=status,
        start_time=datetime(2026, 1, 1),
        trigger_event_details={
            "type": "implementation_feedback",
            "_resume": {"thread_id": str(THREAD), "resume_root": str(PUBLISHER)},
            "_feedback": {"head_sha": "unchanged"},
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["FAILED", "TIMED_OUT", "SUCCEEDED"])
async def test_direct_retry_contract(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    """The controller owns the decision and the caller owns the audit entry."""
    run = repair(status)
    manual = status != "SUCCEEDED"
    if manual:
        with pytest.raises(HTTPException) as guided:
            flows._retry_trigger_data(run)
        assert guided.value.status_code == 409
    else:
        monkeypatch.setattr(run, "trigger_event_details", {"type": "push"})
    user = models.User(id=UUID(int=7), account_id=ACCOUNT, username="operator")
    db = Mock()
    monkeypatch.setattr(flows, "ensure_permission_in_oss", Mock())
    monkeypatch.setattr(flows.crud_flow_execution, "get", Mock(return_value=run))
    flow = models.Flow(id=FLOW, account_id=ACCOUNT)
    monkeypatch.setattr(flows.crud_flow, "get", Mock(return_value=flow))
    service = create_autospec(flow_trigger_service.FlowTriggerService, instance=True)
    monkeypatch.setattr(
        flow_trigger_service, "FlowTriggerService", Mock(return_value=service)
    )
    audit = Mock()
    monkeypatch.setattr(flows, "log_config_change", audit)
    child = {"id": str(CHILD), "flow_id": str(FLOW)}
    service.trigger_flow.return_value = child
    assert (
        await flows.retry_flow_execution(db=db, execution_id=RUN, current_user=user)
        == child
    )
    service.trigger_flow.assert_awaited_once()
    call = service.trigger_flow.await_args.kwargs
    assert call["manual_repair"] is manual
    assert call["retry_of_execution_id"] == RUN
    assert call["trigger_event_data"] == run.trigger_event_details
    assert call["authorization_context"].user is user
    assert call["triggered_by"] == "operator"
    assert audit.call_args.kwargs["user"] is user
    assert audit.call_args.kwargs["new_value"]["retry_of_execution_id"] == str(RUN)
    if manual:
        for reason in (
            "The pull request closed or its branch or commit changed.",
            "Could not verify the current pull request and feedback.",
            "Cannot retry this repair (no outstanding feedback).",
            "The feedback changed. Refresh the execution.",
        ):
            service.trigger_flow.side_effect = RepairRetryConflictError(reason)
            with pytest.raises(HTTPException) as conflict:
                await flows.retry_flow_execution(
                    db=db, execution_id=RUN, current_user=user
                )
            assert conflict.value.status_code == 409
            assert conflict.value.detail == reason
        for refusal, code in (
            (flows.FlowRetiredError(), 409),
            (flows.ReadOnlyHumanTriggerError("Restricted CI only."), 409),
            (PermissionError("Access changed."), 403),
            (flows.ModelRoutingError("No compatible model."), 422),
        ):
            service.trigger_flow.side_effect = refusal
            with pytest.raises(HTTPException) as error:
                await flows.retry_flow_execution(
                    db=db, execution_id=RUN, current_user=user
                )
            assert error.value.status_code == code
            assert error.value.detail == str(refusal)
        audit.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "condition,code",
    [
        ("foreign", 404),
        ("retired", 409),
        ("running", 400),
        ("denied", 403),
        ("legacy_timeout", 409),
        ("conversation", 409),
        ("other", 409),
        ("_answers", 409),
        ("_children", 409),
        ("unbound", 409),
    ],
)
async def test_retry_refusals(
    monkeypatch: pytest.MonkeyPatch, condition: str, code: int
) -> None:
    """No ordinary replay or dispatch when the captured run is unavailable."""
    run = repair(
        {"running": "RUNNING", "legacy_timeout": "TIMEOUT"}.get(condition, "FAILED")
    )
    details = dict(run.trigger_event_details or {})
    if condition in {"_answers", "_children"}:
        details[condition] = {"resumed_from_execution_id": str(PUBLISHER)}
    if condition == "conversation":
        details = {"_resume": {"resume_root": str(PUBLISHER)}}
    if condition == "other":
        details["type"] = "review"
    if condition == "unbound":
        details.pop("_resume")
    monkeypatch.setattr(run, "trigger_event_details", details)
    flow = models.Flow(
        id=FLOW,
        account_id=ACCOUNT,
        retired_at=datetime(2026, 1, 1) if condition == "retired" else None,
    )
    check = Mock(side_effect=HTTPException(403) if condition == "denied" else None)
    monkeypatch.setattr(flows, "ensure_permission_in_oss", check)
    monkeypatch.setattr(
        flows.crud_flow_execution,
        "get",
        Mock(return_value=None if condition == "foreign" else run),
    )
    monkeypatch.setattr(flows.crud_flow, "get", Mock(return_value=flow))
    service = Mock()
    monkeypatch.setattr(flow_trigger_service, "FlowTriggerService", service)
    with pytest.raises(HTTPException) as error:
        await flows.retry_flow_execution(
            db=Mock(), execution_id=RUN, current_user=models.User(account_id=ACCOUNT)
        )
    assert error.value.status_code == code
    service.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,kind,mode,allowed",
    [
        ("FAILED", "manual_repair", "enabled", True),
        ("TIMED_OUT", "manual_repair", "enabled", True),
        ("TIMED_OUT", "manual_repair", "read_only", False),
        ("FAILED", "manual_repair", "disabled", False),
        ("FAILED", "manual_repair", "viewer", False),
        ("FAILED", "manual_repair", "retired", False),
        ("TIMEOUT", "blocked", "enabled", False),
        ("FAILED", "blocked", "enabled", False),
        ("SUCCEEDED", "ordinary", "enabled", True),
        ("TIMEOUT", "ordinary", "enabled", True),
    ],
)
async def test_retry_readers(
    monkeypatch: pytest.MonkeyPatch, status: str, kind: str, mode: str, allowed: bool
) -> None:
    """A case and grouped member agree for the same cost-restricted reader."""
    run = repair(status)
    flow = models.Flow(
        id=FLOW,
        name="Review",
        is_enabled=mode != "disabled",
        git_clone_config={"publication_mode": mode},
        retired_at=datetime(2026, 1, 1) if mode == "retired" else None,
    )
    run.flow = flow
    flow.publication_mode = mode
    run.resume_of = str(PUBLISHER) if kind != "ordinary" else None
    run.retry_kind = kind
    run.repair_stop_reason = (
        "repair_runtime_failed" if kind == "manual_repair" else None
    )
    monkeypatch.setattr(
        run, "runner", {"kind": "unknown", "name": "Unknown"}, raising=False
    )
    execute = mode != "viewer"
    member = console_work._run_member(run, execute)
    assert member.retry_kind == kind and member.can_retry is allowed
    assert member.repair_stop_reason == run.repair_stop_reason
    assert not member.can_stop
    monkeypatch.setattr(work_cases, "ensure_permission_in_oss", Mock())
    monkeypatch.setattr(work_cases, "ensure_execution_visible", Mock())
    monkeypatch.setattr(work_cases, "_naming", Mock())
    monkeypatch.setattr(work_cases, "_may", Mock(return_value=execute))
    monkeypatch.setattr(
        work_cases.work_selection, "holds_permission", Mock(return_value=False)
    )
    monkeypatch.setattr(work_cases, "_run_approval_evidence", Mock(return_value=[]))
    monkeypatch.setattr(
        work_cases,
        "_record",
        Mock(
            return_value={
                "retention_class": "evidence",
                "retention_days": 1,
                "can_open": False,
            }
        ),
    )
    monkeypatch.setattr(
        crud.crud_review_publication_receipt,
        "list_for_execution",
        Mock(return_value=[]),
    )
    monkeypatch.setattr(
        work_cases.crud_work_case,
        "run",
        Mock(return_value=SimpleNamespace(execution=run, flow=flow, attempts=[])),
    )
    case = await maybe_await(
        work_cases.read_run_case(
            execution_id=RUN, current_user=models.User(account_id=ACCOUNT), db=Mock()
        )
    )
    assert case.can_retry is allowed and case.retry_kind == kind
    assert not case.can_stop and case.cost is None
    assert case.attempts[0].estimated_cost is None


def test_repair_cost_mask() -> None:
    """Keep the stopped reason while withholding the controller's spend."""
    result = {
        "continuation": {
            "thread_id": str(THREAD),
            "state": "stopped",
            "stop_reason": "turn_budget_exhausted",
            "estimated_cost": 7.5,
            "max_turns": 2,
            "repair_turns": 2,
            "pending_feedback": 1,
            "head_sha": "unchanged",
            "expires_at": "2026-01-02T00:00:00",
        }
    }
    snapshot = without_result_usage(result)["continuation"]
    assert snapshot["stop_reason"] == "turn_budget_exhausted"
    assert "estimated_cost" not in snapshot
    assert result["continuation"]["estimated_cost"] == 7.5
