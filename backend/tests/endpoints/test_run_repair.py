"""Fix and run again: preview, conditional save and one idempotent retry (#3260).

These run against the real database so the unique request key, the flow
revision lock and the lineage columns are exercised. Starting a run is
replaced by a stub that records one child execution, so no runner, model or
provider is called.
"""

import uuid
from typing import Any
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_flow, crud_flow_execution, run_repair
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.services.issue_triage_controller import TriageControllerError
from tests.bound_session import bound_session_factory

pytestmark = pytest.mark.usefixtures("telemetry_off")


@pytest.fixture
def telemetry_off(monkeypatch):
    monkeypatch.setenv("PRELOOP_DISABLE_TELEMETRY", "true")


@pytest.fixture(autouse=True)
def _module_sessions(db_session, monkeypatch):
    monkeypatch.setattr(
        "preloop.models.db.session.get_session_factory",
        lambda: bound_session_factory(db_session),
    )


@pytest.fixture
def flow(db_session, test_user):
    return crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name=f"Reviewer {uuid.uuid4().hex[:6]}",
            prompt_template="review the pull request",
            agent_type="codex",
            agent_config={},
        ),
        account_id=test_user.account_id,
    )


def _execution(db_session, flow, status="FAILED", details=None):
    execution = crud_flow_execution.create(
        db_session,
        obj_in=FlowExecutionCreate(
            flow_id=flow.id,
            status=status,
            trigger_event_details=details
            or {"source": "github", "payload": {"number": 7}},
        ),
    )
    db_session.flush()
    return execution


class _Starter:
    """Stand-in for FlowTriggerService that records each start."""

    def __init__(self, db_session, error=None):
        self.db = db_session
        self.calls = []
        self.error = error

    def __call__(self, _db: Session, *, dispatch_from_worker: bool) -> MagicMock:
        assert dispatch_from_worker
        service = MagicMock()

        async def trigger_flow(**kwargs):
            self.calls.append(kwargs)
            if self.error is not None:
                raise self.error
            child = crud_flow_execution.create(
                self.db,
                obj_in=FlowExecutionCreate(
                    flow_id=kwargs["flow_id"],
                    status="PENDING",
                    trigger_event_details=kwargs["trigger_event_data"],
                ),
            )
            child.retry_of_execution_id = kwargs["retry_of_execution_id"]
            self.db.flush()
            return {"id": str(child.id), "status": "PENDING"}

        service.trigger_flow = trigger_flow
        return service


@pytest.fixture
def starter(db_session):
    stub = _Starter(db_session)
    with patch("preloop.services.flow_trigger_service.FlowTriggerService", new=stub):
        yield stub


def _preview(client, execution, changes=None):
    response = client.post(
        f"/api/v1/flows/executions/{execution.id}/repair-preview",
        json={"changes": changes or {}},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _apply(client, execution, plan, changes=None, request_id=None):
    return client.post(
        f"/api/v1/flows/executions/{execution.id}/repair",
        json={
            "request_id": str(request_id or uuid.uuid4()),
            "plan_digest": plan["plan_digest"],
            "revision": plan["revision"],
            "changes": changes or {},
        },
    )


def test_preview_is_read_only_and_names_the_diff(client, db_session, flow):
    execution = _execution(db_session, flow)
    revision = flow.config_revision
    plan = _preview(client, execution, {"prompt_template": "review carefully"})

    assert plan["can_retry"] is True
    assert plan["changes"] == [
        {
            "field": "prompt_template",
            "label": "Prompt",
            "before": "review the pull request",
            "after": "review carefully",
        }
    ]
    assert "can post another comment" in plan["effects"][0]
    assert plan["estimated_cost"] is None
    assert plan["cost_basis"].startswith("Estimate unavailable")
    db_session.refresh(flow)
    assert flow.config_revision == revision
    assert db_session.query(models.RunRepair).count() == 0


def test_save_and_retry_links_both_attempts_and_audits(
    client, db_session, flow, starter, test_user
):
    execution = _execution(db_session, flow)
    changes = {"prompt_template": "review carefully"}
    plan = _preview(client, execution, changes)

    response = _apply(client, execution, plan, changes)

    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt["state"] == "started"
    assert receipt["revision_after"] > receipt["revision_before"]
    assert receipt["save_audit_id"] and receipt["retry_audit_id"]
    child = crud_flow_execution.get(
        db_session, id=uuid.UUID(receipt["child_execution_id"])
    )
    assert child.retry_of_execution_id == execution.id
    assert starter.calls[0]["triggered_by"]
    assert starter.calls[0]["trigger_event_data"]["payload"] == {"number": 7}
    db_session.refresh(flow)
    assert flow.prompt_template == "review carefully"
    audits = {
        row.id: row.details
        for row in db_session.query(models.AuditLog).filter(
            models.AuditLog.id.in_(
                [
                    uuid.UUID(receipt["save_audit_id"]),
                    uuid.UUID(receipt["retry_audit_id"]),
                ]
            )
        )
    }
    assert {details["action"] for details in audits.values()} == {
        "updated",
        "retried",
    }
    db_session.refresh(execution)
    assert execution.status == "FAILED"


def test_a_resubmitted_request_returns_the_receipt_without_a_second_run(
    client, db_session, flow, starter
):
    execution = _execution(db_session, flow)
    plan = _preview(client, execution)
    request_id = uuid.uuid4()

    first = _apply(client, execution, plan, request_id=request_id).json()
    # Lost response: the client cannot tell, so it reads and resubmits.
    read = client.get(f"/api/v1/flows/executions/{execution.id}/repairs/{request_id}")
    again = _apply(client, execution, plan, request_id=request_id).json()

    assert read.json()["child_execution_id"] == first["child_execution_id"]
    assert again == first
    assert len(starter.calls) == 1


def test_a_second_claim_of_one_request_id_reads_the_first(
    db_session, flow, starter, test_user
):
    """The unique key gives the plan to the first claim; the next one reads it."""
    execution = _execution(db_session, flow)
    kwargs = dict(
        account_id=test_user.account_id,
        user_id=test_user.id,
        request_id=uuid.uuid4(),
        execution_id=execution.id,
        flow_id=flow.id,
        plan_digest="0" * 64,
        revision_before=flow.config_revision,
        changes={},
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        claims = list(
            pool.map(lambda _: run_repair.claim(db_session, **kwargs), [0, 1])
        )

    assert [created for _, created in claims] == [True, False]
    assert claims[0][0].id == claims[1][0].id


def test_a_request_id_cannot_be_reused_for_another_plan(
    client, db_session, flow, starter
):
    execution = _execution(db_session, flow)
    request_id = uuid.uuid4()
    plan = _preview(client, execution)
    assert _apply(client, execution, plan, request_id=request_id).status_code == 200

    other = _preview(client, execution, {"prompt_template": "different"})
    response = _apply(
        client, execution, other, {"prompt_template": "different"}, request_id
    )

    assert response.status_code == 409
    assert len(starter.calls) == 1


def test_a_stale_revision_saves_nothing_and_starts_nothing(
    client, db_session, flow, starter
):
    execution = _execution(db_session, flow)
    changes = {"prompt_template": "review carefully"}
    plan = _preview(client, execution, changes)
    flow.description = "edited by someone else"
    db_session.add(flow)
    db_session.flush()

    response = _apply(client, execution, plan, changes)

    assert response.status_code == 412
    assert response.json()["detail"] == (
        "This changed since you opened it. Compare again."
    )
    assert starter.calls == []
    db_session.refresh(flow)
    assert flow.prompt_template == "review the pull request"


def test_a_changed_draft_does_not_match_the_confirmed_plan(
    client, db_session, flow, starter
):
    execution = _execution(db_session, flow)
    plan = _preview(client, execution, {"prompt_template": "one"})

    response = _apply(client, execution, plan, {"prompt_template": "two"})

    assert response.status_code == 409
    assert starter.calls == []


def test_access_revoked_after_preview_refuses_the_save(
    client, db_session, flow, starter
):
    execution = _execution(db_session, flow)
    changes = {"prompt_template": "review carefully"}
    plan = _preview(client, execution, changes)

    with patch("preloop.api.auth.permissions.has_permission", return_value=False):
        response = _apply(client, execution, plan, changes)

    assert response.status_code == 403
    assert starter.calls == []
    assert db_session.query(models.RunRepair).count() == 0
    db_session.refresh(flow)
    assert flow.prompt_template == "review the pull request"


def test_preview_without_edit_access_keeps_run_again_only(client, db_session, flow):
    execution = _execution(db_session, flow)
    with patch("preloop.api.auth.permissions.has_permission", return_value=False):
        bare = _preview(client, execution)
        edit = _preview(client, execution, {"prompt_template": "x"})

    assert bare["can_save"] is False and bare["can_retry"] is True
    assert edit["can_retry"] is False
    assert "flow edit access" in edit["blockers"][0]


def test_a_blocked_start_after_a_save_reports_retry_only(
    client, db_session, flow, starter
):
    starter.error = TriageControllerError("Concurrency limit reached")
    execution = _execution(db_session, flow)
    changes = {"prompt_template": "review carefully"}
    plan = _preview(client, execution, changes)

    receipt = _apply(client, execution, plan, changes).json()

    assert receipt["state"] == "retry_failed"
    assert receipt["error"].startswith("Change saved. Run did not start.")
    assert receipt["revision_after"] is not None
    assert receipt["child_execution_id"] is None


@pytest.mark.parametrize(
    "details",
    [
        {"_resume": {"thread_id": "t", "resume_root": str(uuid.uuid4())}},
        {"_answers": {"resumed_from_execution_id": str(uuid.uuid4())}},
    ],
)
def test_parked_continuations_are_routed_to_their_owner(
    client, db_session, flow, starter, details
):
    execution = _execution(db_session, flow, details=details)
    plan = _preview(client, execution)

    assert plan["can_retry"] is False
    response = _apply(client, execution, plan)
    assert response.status_code == 409
    assert starter.calls == []


def test_a_running_original_cannot_be_repaired(client, db_session, flow, starter):
    execution = _execution(db_session, flow, status="RUNNING")
    plan = _preview(client, execution)

    assert plan["can_retry"] is False
    assert _apply(client, execution, plan).status_code == 400


def test_retirement_after_preview_blocks_both_retry_paths(
    client: Any, db_session: Any, flow: models.Flow, starter: Any
) -> None:
    """Retirement wins over a previously confirmed repair and a plain retry."""
    execution = _execution(db_session, flow)
    changes = {"prompt_template": "Revised"}
    plan = _preview(client, execution, changes)
    crud_flow.set_lifecycle(db_session, flow=flow, retired=True)
    assert not _preview(client, execution, changes)["can_retry"]
    assert _apply(client, execution, plan, changes).status_code == 409
    retry = client.post(f"/api/v1/flows/executions/{execution.id}/retry")
    assert retry.status_code == 409
    assert flow.prompt_template != changes["prompt_template"]
    assert not starter.calls


def test_a_changed_target_needs_a_fresh_event(client, db_session, flow, starter):
    project = str(uuid.uuid4())
    execution = _execution(
        db_session, flow, details={"source": "github", "project_id": project}
    )
    flow.trigger_project_ids = [str(uuid.uuid4())]
    db_session.add(flow)
    db_session.flush()

    plan = _preview(client, execution)

    assert plan["can_retry"] is False
    assert "fresh event" in plan["blockers"][0]
    assert _apply(client, execution, plan).status_code == 409


def test_the_simple_retry_keeps_its_guards(client, db_session, flow, starter):
    execution = _execution(
        db_session,
        flow,
        details={"_children": {"resumed_from_execution_id": str(uuid.uuid4())}},
    )
    response = client.post(f"/api/v1/flows/executions/{execution.id}/retry")
    assert response.status_code == 409
    assert starter.calls == []


@pytest.mark.asyncio
async def test_repair_dispatch_returns_to_application_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep synchronous repair work off the loop that owns the message bus."""
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from starlette.concurrency import run_in_threadpool

    from preloop.services import flow_execution_dispatcher as dispatcher
    from preloop.services.flow_trigger_service import FlowTriggerService
    from preloop.tools.utils import run_async

    loop = asyncio.get_running_loop()
    execution = SimpleNamespace(id=uuid.uuid4())
    flow = MagicMock(spec=models.Flow)
    sent: list[uuid.UUID] = []

    async def publish(execution_id: uuid.UUID) -> None:
        assert asyncio.get_running_loop() is loop
        sent.append(execution_id)

    def start() -> None:
        service = FlowTriggerService(MagicMock(spec=Session), dispatch_from_worker=True)
        run_async(
            service._start_flow_execution(
                flow, {}, None, precreated_execution=execution
            )
        )

    def check_halt(self: FlowTriggerService, account_id: uuid.UUID) -> bool:
        assert asyncio.get_running_loop() is not loop
        return False

    monkeypatch.setattr(FlowTriggerService, "_authorize_flow_run", AsyncMock())
    monkeypatch.setattr(FlowTriggerService, "_flows_halted", check_halt)
    monkeypatch.setattr(dispatcher, "flow_execution_worker_enabled", lambda: True)
    monkeypatch.setattr(dispatcher, "dispatch_execute", publish)
    await run_in_threadpool(start)
    assert sent == [execution.id]
