"""Approval and run cases: one scoped read per case, with record and gaps.

All fixtures are synthetic. Each test names the acceptance line it covers.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_approval_workflow,
    crud_flow,
    crud_flow_execution,
    crud_runtime_session,
    crud_user,
    crud_work_case,
)
from preloop.models.db.session import SyncApprovalSession
from preloop.models.models.approval_request import ApprovalRequest
from preloop.models.models.audit_log import AuditLog
from preloop.models.models.review_publication_receipt import ReviewPublicationReceipt
from preloop.models.models.tool_configuration import ToolConfiguration
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.models.schemas.tool_configuration import ApprovalWorkflowCreate
from preloop.plugins import account_hooks
from preloop.services.approval_service import ApprovalService

CASES = "preloop.api.endpoints.work_cases"


@pytest.fixture(autouse=True)
def _no_telemetry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test traffic never reaches adoption telemetry."""
    monkeypatch.setenv("PRELOOP_DISABLE_TELEMETRY", "true")


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _member(db: Session, account_id: Any, name: str = "Jane Doe") -> models.User:
    """Store another member of the same account."""
    handle = uuid.uuid4().hex[:8]
    user = crud_user.create(
        db,
        obj_in={
            "account_id": account_id,
            "email": f"{handle}@example.com",
            "username": handle,
            "full_name": name,
            "is_active": True,
            "email_verified": True,
            "hashed_password": "testpassword",
            "user_source": "local",
        },
    )
    db.flush()
    return user


def _request(
    db: Session,
    account_id: Any,
    *,
    approvers: list[Any] | None = None,
    status: str = "pending",
    responses: list[dict[str, Any]] | None = None,
    rule_context: dict[str, Any] | None = None,
    tool_result: dict[str, Any] | None = None,
) -> ApprovalRequest:
    """Store a held refund call routed to ``approvers``."""
    workflow = crud_approval_workflow.create(
        db,
        obj_in=ApprovalWorkflowCreate.model_validate(
            {
                "name": f"Refund approvers {uuid.uuid4().hex[:8]}",
                "approval_type": "manual",
            }
        ),
        account_id=str(account_id),
    )
    db.flush()
    workflow.approver_user_ids = approvers or []
    tool = ToolConfiguration(
        tool_name=f"create_refund_{uuid.uuid4().hex[:8]}",
        tool_source="mcp",
        account_id=account_id,
        approval_workflow_id=workflow.id,
    )
    db.add(tool)
    db.flush()
    row = ApprovalRequest(
        account_id=account_id,
        tool_configuration_id=tool.id,
        approval_workflow_id=workflow.id,
        tool_name="create_refund",
        server_name="payments",
        tool_args={"amount": 24000, "currency": "gbp", "customer": "cus_example"},
        status=status,
        requested_at=_now() - timedelta(seconds=41),
        expires_at=_now() + timedelta(minutes=4),
        approval_token=f"token-{uuid.uuid4().hex}",
        correlation_id=f"corr-{uuid.uuid4().hex[:12]}",
        responses=responses or [],
        rule_context=rule_context
        if rule_context is not None
        else {
            "source": "tool_rule",
            "decision": "require_approval",
            "rule_name": "Refunds over 100",
            "expression": "args.amount > 10000",
            "explanation": "Refunds over 100 need approval.",
        },
        tool_result=tool_result,
    )
    db.add(row)
    db.flush()
    return row


def _audit(
    db: Session,
    account_id: Any,
    *,
    age_days: int = 0,
    user_id: Any = None,
    **details: Any,
) -> AuditLog:
    """Store one audit row naming a case."""
    row = AuditLog(
        account_id=account_id,
        user_id=user_id,
        action="approval_created",
        status="success",
        details=details,
        timestamp=_now() - timedelta(days=age_days),
    )
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def as_user(app: Any, db_session: Session) -> Iterator[Any]:
    """Switch the authenticated caller; restore afterwards."""
    original = app.dependency_overrides[get_current_active_user]

    def switch(user: Any) -> None:
        app.dependency_overrides[get_current_active_user] = lambda: user

    yield switch
    app.dependency_overrides[get_current_active_user] = original


# -- Approval case -------------------------------------------------------


def test_approval_case_reads_rule_routing_and_record(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Rule, approvers, timeout, receipt, links and record in one read."""
    colleague = _member(db_session, test_user.account_id, "Jane Doe")
    row = _request(
        db_session, test_user.account_id, approvers=[test_user.id, colleague.id]
    )
    audit = _audit(db_session, test_user.account_id, approval_id=str(row.id))

    response = client.get(f"/api/v1/cases/approval/{row.id}")

    assert response.status_code == 200, response.text
    case = response.json()
    assert case["kind"] == "approval"
    assert case["rule"]["source"] == "current"
    assert case["rule"]["rule_name"] == "Refunds over 100"
    assert sorted(case["routing"]["approvers"]) == ["Jane Doe", "Test User"]
    assert case["routing"]["timeout_decision"] in {"deny", "decline", "approve"}
    assert case["receipt"]["state"] == "waiting"
    assert case["can_decide"] is True
    assert case["decided_href"] == "/console/inbox?tab=decided"
    assert [event["id"] for event in case["record"]["events"]] == [str(audit.id)]
    assert case["record"]["events"][0]["href"] == f"/console/audit?entry={audit.id}"
    assert case["record"]["retention_days"] >= 183
    assert case["record"]["href"] == f"/console/audit?approval_id={row.id}"
    kinds = [link["kind"] for link in case["links"]]
    assert "tool" in kinds and "rule" in kinds


def test_approval_case_hides_other_accounts(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A request or audit row of another account never appears."""
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Other", "is_active": True}
    )
    foreign = _request(db_session, other.id)
    assert client.get(f"/api/v1/cases/approval/{foreign.id}").status_code == 404
    assert client.get(f"/api/v1/cases/approval/{foreign.id}/record").status_code == 404

    mine = _request(db_session, test_user.account_id, approvers=[test_user.id])
    _audit(db_session, other.id, approval_id=str(mine.id))
    record = client.get(f"/api/v1/cases/approval/{mine.id}/record").json()
    assert record["events"] == []
    assert record["missing"] is True


def test_approval_record_expires_old_payloads(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A row older than the audit window keeps its id and time, marked expired."""
    row = _request(db_session, test_user.account_id, approvers=[test_user.id])
    _audit(db_session, test_user.account_id, approval_id=str(row.id))
    _audit(db_session, test_user.account_id, age_days=5000, approval_id=str(row.id))

    record = client.get(f"/api/v1/cases/approval/{row.id}/record").json()

    assert [event["expired"] for event in record["events"]] == [False, True]


def test_approval_case_hides_actors_outside_own_work(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A member limited to their own work sees no other person's name."""
    colleague = _member(db_session, test_user.account_id, "Jane Doe")
    row = _request(
        db_session,
        test_user.account_id,
        approvers=[test_user.id, colleague.id],
        responses=[
            {"user_id": str(colleague.id), "decision": "declined", "timestamp": "t1"}
        ],
    )
    _audit(
        db_session, test_user.account_id, user_id=colleague.id, approval_id=str(row.id)
    )
    monkeypatch.setattr(f"{CASES}.own_work_user_id", lambda db, user: user.id)

    case = client.get(f"/api/v1/cases/approval/{row.id}").json()

    assert case["routing"]["approvers"] == ["Test User"]
    assert case["routing"]["hidden_approvers"] == 1
    assert case["routing"]["votes"][0]["actor"] is None
    assert case["routing"]["votes"][0]["actor_hidden"] is True
    assert case["record"]["events"][0]["actor"] is None
    assert case["record"]["events"][0]["actor_hidden"] is True
    assert "Jane Doe" not in str(case)


def test_agent_credential_cannot_decide(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    as_user: Any,
) -> None:
    """A managed agent key reads the case but is told it cannot decide."""
    row = _request(db_session, test_user.account_id, approvers=[test_user.id])
    agent = crud_user.get(db_session, id=test_user.id)
    agent.__dict__["_auth_api_key"] = SimpleNamespace(
        id=uuid.uuid4(), context_data={"managed_agent_id": str(uuid.uuid4())}
    )
    as_user(agent)

    case = client.get(f"/api/v1/cases/approval/{row.id}").json()

    assert case["can_decide"] is False
    assert case["cannot_decide_reason"] == "Agents cannot decide approvals."
    del agent.__dict__["_auth_api_key"]


def test_unrouted_member_and_voter_cannot_decide(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Only routed approvers decide, and only once."""
    colleague = _member(db_session, test_user.account_id)
    unrouted = _request(db_session, test_user.account_id, approvers=[colleague.id])
    case = client.get(f"/api/v1/cases/approval/{unrouted.id}").json()
    assert case["can_decide"] is False
    assert case["cannot_decide_reason"] == "Only routed approvers can decide."

    voted = _request(
        db_session,
        test_user.account_id,
        approvers=[test_user.id, colleague.id],
        responses=[
            {"user_id": str(test_user.id), "decision": "approved", "timestamp": "t1"}
        ],
    )
    case = client.get(f"/api/v1/cases/approval/{voted.id}").json()
    assert case["my_decision"] == "approved"
    assert case["can_decide"] is False
    assert case["cannot_decide_reason"] == "You already voted."


def test_receipt_states_never_claim_a_tool_ran(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Approval without a correlated tool result says the receipt is missing."""
    approved = _request(db_session, test_user.account_id, status="approved")
    case = client.get(f"/api/v1/cases/approval/{approved.id}").json()
    assert case["receipt"]["state"] == "missing"

    ran = _request(
        db_session,
        test_user.account_id,
        status="approved",
        tool_result={"status": "ok", "summary": "Refund created."},
    )
    case = client.get(f"/api/v1/cases/approval/{ran.id}").json()
    assert case["receipt"] == {
        "state": "received",
        "status": "ok",
        "summary": "Refund created.",
        "ran_at": None,
    }

    declined = _request(db_session, test_user.account_id, status="declined")
    case = client.get(f"/api/v1/cases/approval/{declined.id}").json()
    assert case["receipt"]["state"] == "not_run"

    # Approved after the waiting caller had gone: nothing was left to run it.
    late = _request(
        db_session,
        test_user.account_id,
        status="approved",
        rule_context={"caller_stopped_at": "2026-01-01T10:00:00+00:00"},
    )
    case = client.get(f"/api/v1/cases/approval/{late.id}").json()
    assert case["receipt"]["state"] == "not_run"


def test_receipt_follows_a_call_that_runs_when_its_agent_asks_again(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Approved, collected, running and ended are four different answers."""
    row = _request(
        db_session,
        test_user.account_id,
        status="approved",
        rule_context={"mcp_execution": "poll"},
    )

    def read() -> tuple[str, str | None]:
        db_session.flush()
        db_session.expire(row)
        found = client.get(f"/api/v1/cases/approval/{row.id}").json()["receipt"]
        return found["state"], found["status"]

    assert read() == ("awaiting_poll", None)
    listed = client.get(f"/api/v1/approval-requests/{row.id}").json()
    assert listed["awaiting_poll"] is True
    for result, expected in (
        ({"_executing": True}, ("running", None)),
        ({"text": "Refund created."}, ("received", "executed")),
        ({"content": [], "is_error": True}, ("received", "upstream_error")),
        ({"_error": "The tool is gone."}, ("received", "failed")),
    ):
        row.tool_result = result
        assert read() == expected
    listed = client.get(f"/api/v1/approval-requests/{row.id}").json()
    assert listed["awaiting_poll"] is False


@pytest.mark.parametrize("key", ["approval_id", "correlation_id"])
def test_receipt_reads_the_call_from_the_audit_log(
    client: TestClient, db_session: Session, test_user: models.User, key: str
) -> None:
    """A caller that waited keeps the result, so the audit log has the call."""
    approved = _request(db_session, test_user.account_id, status="approved")
    named = {key: str(approved.id if key == "approval_id" else approved.correlation_id)}
    held = _audit(db_session, test_user.account_id, **named)
    held.action, held.status = "tool_call", "pending_approval"
    db_session.flush()

    def receipt() -> dict[str, Any]:
        return client.get(f"/api/v1/cases/approval/{approved.id}").json()["receipt"]

    # Being held is not running.
    assert receipt()["state"] == "missing"
    ran = _audit(db_session, test_user.account_id, **named)
    ran.action, ran.status = "tool_call", "executed"
    db_session.flush()
    found = receipt()
    assert (found["state"], found["status"]) == ("received", "executed")
    assert found["ran_at"] is not None

    if key == "correlation_id":
        # An id that several requests share names none of them.
        _audit(db_session, test_user.account_id, approval_id="another", **named)
        assert receipt()["state"] == "missing"


def test_receipt_obeys_the_account_authorizer(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A role that may read the audit log is not enough on its own."""
    approved = _request(db_session, test_user.account_id, status="approved")
    ran = _audit(db_session, test_user.account_id, approval_id=str(approved.id))
    ran.action, ran.status = "tool_call", "executed"
    db_session.flush()
    denied: set[str] = set()

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        return (
            account_hooks.Decision("deny") if action in denied else account_hooks.ALLOW
        )

    previous = account_hooks.get_authorizer()
    account_hooks.register_authorizer(authorize)
    try:
        path = f"/api/v1/cases/approval/{approved.id}"
        assert client.get(path).json()["receipt"]["state"] == "received"
        denied.add("view_audit_logs")
        case = client.get(path).json()
        assert case["receipt"]["state"] == "missing"
        assert case["receipt"]["ran_at"] is None
        assert case["record"]["can_open"] is False
        assert case["record"]["events"] == []
    finally:
        account_hooks.register_authorizer(previous)


def test_case_and_inbox_name_the_same_asker_and_rule(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A request with only ids reads the same in the Inbox and in its case."""
    flow = _flow(db_session, test_user)
    run = _run(db_session, flow)
    row = _request(
        db_session,
        test_user.account_id,
        approvers=[test_user.id],
        rule_context={"rule_description": "Large refunds wait for a person."},
    )
    row.execution_id = str(run.id)
    db_session.flush()

    items = client.get("/api/v1/console/inbox?limit=50").json()["items"]
    listed = next(i for i in items if i["case_id"] == str(row.id))["evidence"]
    path = f"/api/v1/cases/approval/{row.id}"
    case = client.get(path).json()
    assert listed["agent"] == case["agent_name"] == flow.name
    assert listed["rule"] == case["rule"]["rule_name"]
    assert case["rule"]["source"] == "current"

    def refuse(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        return (
            account_hooks.Decision("deny")
            if action == "view_approvals"
            else account_hooks.ALLOW
        )

    previous = account_hooks.get_authorizer()
    account_hooks.register_authorizer(refuse)
    try:
        refused = client.get(path)
    finally:
        account_hooks.register_authorizer(previous)
    assert refused.status_code == 403
    assert flow.name not in refused.text and "Large refunds" not in refused.text


def test_rule_draft_names_fields_without_values(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The draft seeds the rule editor with field names, never argument values."""
    row = _request(db_session, test_user.account_id, approvers=[test_user.id])

    draft = client.get(f"/api/v1/cases/approval/{row.id}").json()["rule_draft"]

    assert draft["fields"] == ["amount", "currency", "customer"]
    assert draft["href"] == f"/console/rule-editor?from_approval={row.id}"
    assert "cus_example" not in str(draft) and "24000" not in str(draft)


def test_missing_rule_snapshot_is_explicit(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """With neither a snapshot nor a rule context the rule reads as missing."""
    row = _request(db_session, test_user.account_id, rule_context={})

    rule = client.get(f"/api/v1/cases/approval/{row.id}").json()["rule"]

    assert rule == {
        "source": "missing",
        "rule_name": None,
        "expression": None,
        "explanation": None,
        "rule_id": None,
    }


def test_own_refusal_offers_access_request(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The person whose call was refused sees it as their own refusal."""
    row = _request(
        db_session,
        test_user.account_id,
        status="declined",
        rule_context={
            "source": "tool_rule",
            "rule_name": "Refunds over 100",
            "requester_user_id": str(test_user.id),
        },
    )

    case = client.get(f"/api/v1/cases/approval/{row.id}").json()

    assert case["own_refusal"] is True
    assert case["requester"] == "Test User"


# -- Decision evidence ---------------------------------------------------


def test_two_votes_keep_the_first_rule_snapshot(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Concurrent approvers both land; a later rule edit does not rewrite why."""
    colleague = _member(db_session, test_user.account_id)
    row = _request(
        db_session, test_user.account_id, approvers=[test_user.id, colleague.id]
    )
    for actor, decision in ((test_user.id, "approved"), (colleague.id, "declined")):
        crud_work_case.record_decision_evidence(
            row,
            status=row.status,
            actor_id=actor,
            decision=decision,
            channel="console",
            at=datetime.now(UTC),
        )
        row.rule_context = {"source": "tool_rule", "rule_name": "Edited later"}
        db_session.flush()

    evidence = row.decision_evidence
    assert evidence is not None
    assert evidence["version"] == 1
    assert evidence["rule"]["rule_name"] == "Refunds over 100"
    assert [vote["decision"] for vote in evidence["votes"]] == ["approved", "declined"]
    assert "tool_args" not in evidence and "24000" not in str(evidence)

    case = client.get(f"/api/v1/cases/approval/{row.id}").json()
    assert case["rule"] == {
        "source": "snapshot",
        "rule_name": "Refunds over 100",
        "expression": "args.amount > 10000",
        "explanation": "Refunds over 100 need approval.",
        "rule_id": None,
    }


def test_unknown_evidence_version_reads_as_missing(
    db_session: Session, test_user: models.User
) -> None:
    """A future evidence version is replaced, not merged, on the next vote."""
    row = _request(db_session, test_user.account_id)
    row.decision_evidence = {"version": 99, "votes": [{"decision": "approved"}]}
    db_session.flush()

    evidence = crud_work_case.record_decision_evidence(
        row,
        status=row.status,
        actor_id=test_user.id,
        decision="approved",
        channel="console",
        at=datetime.now(UTC),
    )

    assert evidence is not None
    assert evidence["version"] == 1 and len(evidence["votes"]) == 1


def test_decline_endpoint_freezes_evidence(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A vote through the API stores the evidence after the vote lands."""
    row = _request(db_session, test_user.account_id, approvers=[test_user.id])
    with (
        patch(
            "preloop.api.endpoints.approval_requests.get_async_db_session"
        ) as session,
        patch.object(ApprovalService, "_broadcast_approval_update", new=AsyncMock()),
        patch.object(ApprovalService, "_release_parked_executions", new=AsyncMock()),
        patch.object(ApprovalService, "_enqueue_lifecycle", new=AsyncMock()),
    ):
        session.return_value.__aenter__.return_value = SyncApprovalSession(db_session)
        response = client.post(f"/api/v1/approval-requests/{row.id}/decline")

    assert response.status_code == 200, response.text
    db_session.refresh(row)
    assert row.decision_evidence is not None
    assert row.decision_evidence["votes"][0]["decision"] == "declined"
    assert row.decision_evidence["votes"][0]["channel"] == "console"


# -- Run case ------------------------------------------------------------


def _flow(db: Session, user: models.User) -> Any:
    return crud_flow.create(
        db,
        flow_in=FlowCreate(
            name=f"Review every pull request {uuid.uuid4().hex[:6]}",
            prompt_template="Review",
            trigger_event_source="manual",
            trigger_event_types=["test"],
            agent_type="codex",
            agent_config={},
            account_id=user.account_id,
        ),
        account_id=user.account_id,
    )


def _run(db: Session, flow: Any, **fields: Any) -> Any:
    return crud_flow_execution.create(
        db, FlowExecutionCreate(flow_id=flow.id, **{"status": "FAILED", **fields})
    )


def _metrics(**overrides: Any) -> dict[str, Any]:
    return {
        "tool_calls": 4,
        "api_requests": 3,
        "token_usage": {
            "total_tokens": 40100,
            "input_tokens": 38200,
            "output_tokens": 1900,
        },
        "estimated_cost": 0.04,
        "has_pricing": True,
        "cost_is_partial": False,
        "unpriced_requests": 0,
        **overrides,
    }


def _captured_approval(
    db: Session, user: models.User, *, native: bool = False
) -> tuple[Any, ApprovalRequest, models.RuntimeSessionActivity]:
    """Record the gateway or hook identifiers used on the execution timeline."""
    run = _run(db, _flow(db, user))
    session = models.RuntimeSession(
        account_id=user.account_id,
        session_source_type="flow_execution",
        session_source_id=str(run.id),
        runtime_principal_type="flow_execution",
        runtime_principal_id=str(run.id),
        started_at=_now(),
    )
    db.add(session)
    db.flush()
    request = _request(db, user.account_id, status="approved")
    request.execution_id = str(run.id)
    request.runtime_session_id = session.id
    request.correlation_id = None if native else str(uuid.uuid4())
    request.approval_scope = "once"
    request.resolved_at = request.requested_at + timedelta(seconds=20)
    request.rule_context = {
        "source": "rule_evaluation_error",
        "decision": "require_approval",
    }
    request.decision_evidence = {
        "version": 1,
        "status": "approved",
        "rule": {
            "source": "tool_access_rule",
            "decision": "require_approval",
            "rule_name": "private condition",
            "expression": "private expression",
        },
        "votes": [{"actor_id": "private voter"}],
    }
    call = models.RuntimeSessionActivity(
        account_id=user.account_id,
        flow_execution_id=run.id,
        runtime_session_id=session.id,
        activity_type="tool_call",
        tool_name=request.tool_name,
        server_name=request.server_name,
        status="approved" if native else "failed",
        summary="private summary",
        metadata_=(
            {
                "origin": "native_hook",
                "decision": "allow",
                "approval_request_id": str(request.id),
            }
            if native
            else {"correlation_id": request.correlation_id}
        ),
    )
    db.add(call)
    db.flush()
    return run, request, call


def test_run_evidence_snapshot_and_outcome(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A frozen match and approval can precede a failed call."""
    run, request, _ = _captured_approval(db_session, test_user)
    case = client.get(f"/api/v1/cases/run/{run.id}").json()
    (item,) = case["evidence"]
    assert item["source"] == "decision" and item["rule"] == "matched"
    assert item["status"] == "approved" and item["scope"] == "once"
    assert item["outcome"] == "failed" and item["enforcement"] is None
    assert item["approval_id"] == str(request.id)
    assert item["tool_name"] == request.tool_name
    assert item["wait_seconds"] == 20
    assert [link["href"] for link in case["links"] if link["kind"] == "approval"] == [
        f"/console/approvals/{request.id}"
    ]
    assert "private" not in str(case) and "cus_example" not in str(case)
    assert "votes" not in str(case) and "rule_name" not in str(case)


@pytest.mark.parametrize(
    ("reason", "ai", "expected"),
    [
        ("timeout", False, "timeout"),
        ("bypass", False, "unreviewed"),
        (None, True, "ai"),
    ],
)
def test_run_evidence_automatic_decision(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    reason: str | None,
    ai: bool,
    expected: str,
) -> None:
    """Unreviewed approvals and AI decisions never imply a human grant."""
    run, request, _ = _captured_approval(db_session, test_user)
    request.decided_by_ai = ai
    request.auto_approved_reason = reason
    db_session.flush()
    (item,) = client.get(f"/api/v1/cases/run/{run.id}").json()["evidence"]
    assert item["automatic"] == expected
    assert item["scope"] is None


def test_run_evidence_refused_role(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The same global denial as the approval case suppresses even the read."""
    run, request, _ = _captured_approval(db_session, test_user)
    with (
        patch(
            "preloop.api.endpoints.approval_requests.ensure_permission_in_oss",
            side_effect=HTTPException(403, "Restricted"),
        ),
        patch.object(crud_work_case, "run_approvals") as read,
    ):
        assert client.get(f"/api/v1/cases/approval/{request.id}").status_code == 403
        response = client.get(f"/api/v1/cases/run/{run.id}")
        assert response.status_code == 200 and response.json()["evidence"] == []
        assert str(request.id) not in response.text
        assert request.tool_name not in response.text
        read.assert_not_called()


def test_run_evidence_mixed_scope(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An identical execution string or renamed private consent grants no access."""
    run, request, call = _captured_approval(db_session, test_user)
    other = crud_account.create(db_session, obj_in={"organization_name": "Other"})
    foreign = _request(db_session, other.id)
    foreign.correlation_id = request.correlation_id
    private = _request(db_session, test_user.account_id)
    private.correlation_id = str(uuid.uuid4())
    db_session.add(
        models.OwnerConsent(
            account_id=test_user.account_id,
            owner_user_id=_member(db_session, test_user.account_id).id,
            action="control",
            subject_id="device",
            request_key="intent",
            approval_request_id=private.id,
        )
    )
    for row in [foreign, private]:
        row.execution_id = str(run.id)
        row.runtime_session_id = call.runtime_session_id
        db_session.add(
            models.RuntimeSessionActivity(
                account_id=row.account_id,
                runtime_session_id=call.runtime_session_id,
                flow_execution_id=run.id,
                activity_type="tool_call",
                tool_name=row.tool_name,
                status="pending_approval",
                metadata_={"correlation_id": row.correlation_id},
            )
        )
    db_session.flush()
    case = client.get(f"/api/v1/cases/run/{run.id}").json()
    assert [item["approval_id"] for item in case["evidence"]] == [str(request.id)]
    assert str(private.id) not in str(case) and str(foreign.id) not in str(case)
    assert [link["id"] for link in case["links"] if link["kind"] == "approval"] == [
        str(request.id)
    ]


def test_run_evidence_native_enforcement(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Hook permission is not a tool receipt, even with an approval."""
    run, request, call = _captured_approval(db_session, test_user, native=True)
    request.approval_scope = "session"
    db_session.flush()
    path = f"/api/v1/cases/run/{run.id}"
    (item,) = client.get(path).json()["evidence"]
    assert item["enforcement"] == "allowed" and item["outcome"] is None
    assert item["scope"] == "session"
    call.status = "declined"
    assert call.metadata_ is not None
    call.metadata_ = {**call.metadata_, "decision": "deny"}
    db_session.flush()
    (item,) = client.get(path).json()["evidence"]
    assert item["status"] == "approved" and item["enforcement"] == "denied"
    assert item["outcome"] is None


def test_run_evidence_bound_agent_and_key(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A managed requester must match the dispatch and its session principal."""
    run, request, call = _captured_approval(db_session, test_user, native=True)
    session = crud_runtime_session.get_account_session(
        db_session,
        account_id=str(test_user.account_id),
        runtime_session_id=str(call.runtime_session_id),
    )
    assert session
    agent = models.ManagedAgent(
        account_id=test_user.account_id,
        session_source_type="managed",
        session_source_id=str(uuid.uuid4()),
        agent_kind="local",
        display_name="private",
        lifecycle_updated_at=datetime.now(UTC),
        last_seen_at=datetime.now(UTC),
    )
    session.session_source_type = session.runtime_principal_type = (
        agent.session_source_type
    )
    session.session_source_id = session.runtime_principal_id = agent.session_source_id
    db_session.add(agent)
    db_session.flush()
    request.managed_agent_id = agent.id
    key = models.ApiKey(
        account_id=test_user.account_id,
        name="private",
        context_data={
            "managed_agent_id": str(agent.id),
            "runtime_session_id": str(session.id),
            "runtime_principal": {
                "type": agent.session_source_type,
                "id": agent.session_source_id,
            },
        },
    )
    db_session.add(key)
    db_session.flush()
    request.api_key_id = call.api_key_id = key.id
    run.trigger_event_details = {
        "_agent_control": {
            "managed_agent_id": str(agent.id),
            "history_session_id": str(session.id),
        }
    }
    db_session.flush()
    path = f"/api/v1/cases/run/{run.id}"
    case = client.get(path).json()
    assert case["evidence"][0]["approval_id"] == str(request.id)
    assert "private" not in str(case)
    session.runtime_principal_id = str(uuid.uuid4())
    db_session.flush()
    assert client.get(path).json()["evidence"] == []


def test_run_evidence_pending_and_legacy(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An expired deadline, missing snapshot and current context are distinct."""
    run, request, call = _captured_approval(db_session, test_user)
    path = f"/api/v1/cases/run/{run.id}"
    request.status = "pending"
    request.resolved_at = None
    request.expires_at = _now() - timedelta(seconds=1)
    request.decision_evidence = None
    call.status = "pending_approval"
    db_session.flush()
    (item,) = client.get(path).json()["evidence"]
    assert item["status"] == "pending" and item["deadline_passed"]
    assert item["scope"] is None and item["wait_seconds"] is None
    assert item["source"] == "request" and item["rule"] == "error"
    assert item["enforcement"] == "held" and item["outcome"] is None
    request.status = "declined"
    request.rule_context = {
        "source": "tool_access_rule",
        "decision": "require_approval",
    }
    for evidence in (
        None,
        {"version": 99, "rule": request.rule_context},
        {"version": 1, "rule": "[redacted]"},
    ):
        request.decision_evidence = evidence
        db_session.flush()
        (item,) = client.get(path).json()["evidence"]
        assert item["rule"] == "unavailable" and item["source"] is None
        assert item["scope"] is None and item["status"] == "declined"


@pytest.mark.parametrize(
    "mismatch",
    [
        "unlinked",
        "other-run",
        "session",
        "agent",
        "key",
        "flow",
        "principal",
        "wrong-space",
        "ambiguous",
        "mixed-keys",
        "duplicate-request",
        "redacted",
    ],
)
def test_run_evidence_requires_binding(
    client: TestClient, db_session: Session, test_user: models.User, mismatch: str
) -> None:
    """Same labels and timestamps cannot repair a missing or conflicting key."""
    run, request, call = _captured_approval(db_session, test_user)
    if mismatch == "unlinked":
        call.metadata_ = {}
    elif mismatch == "other-run":
        call.flow_execution_id = _run(db_session, _flow(db_session, test_user)).id
    elif mismatch == "session":
        request.runtime_session_id = uuid.uuid4()
    elif mismatch == "agent":
        request.managed_agent_id = uuid.uuid4()
    elif mismatch in ("key", "flow", "principal"):
        context = {
            "flow_execution_id": str(run.id),
            "flow_id": str(uuid.uuid4() if mismatch == "flow" else run.flow_id),
            "runtime_principal": {
                "type": "flow_execution",
                "id": str(uuid.uuid4() if mismatch == "principal" else run.id),
            },
        }
        key = models.ApiKey(
            account_id=test_user.account_id, name="Flow", context_data=context
        )
        db_session.add(key)
        db_session.flush()
        request.api_key_id = key.id
        if mismatch != "key":
            call.api_key_id = key.id
    elif mismatch == "wrong-space":
        call.metadata_ = {"correlation_id": str(request.id)}
    elif mismatch in ("ambiguous", "mixed-keys"):
        metadata = dict(call.metadata_ or {})
        if mismatch == "mixed-keys":
            metadata["approval_request_id"] = str(uuid.uuid4())
        db_session.add(
            models.RuntimeSessionActivity(
                account_id=test_user.account_id,
                flow_execution_id=run.id,
                runtime_session_id=call.runtime_session_id,
                activity_type="tool_call",
                tool_name=call.tool_name,
                metadata_=metadata,
                status="succeeded",
            )
        )
    elif mismatch == "duplicate-request":
        duplicate = _request(db_session, test_user.account_id)
        duplicate.execution_id = request.execution_id
        duplicate.runtime_session_id = request.runtime_session_id
        duplicate.correlation_id = request.correlation_id
    elif mismatch == "redacted":
        request.correlation_id = "[redacted]"
        call.metadata_ = {"correlation_id": request.correlation_id}
    db_session.flush()
    case = client.get(f"/api/v1/cases/run/{run.id}").json()
    assert case["evidence"] == []
    assert not any(link["kind"] == "approval" for link in case["links"])


def test_run_evidence_large_history(
    db_session: Session, test_user: models.User
) -> None:
    """The run read stays at one bounded projection for a long history."""
    run, request, call = _captured_approval(db_session, test_user)
    for index in range(1000):
        correlation = str(uuid.uuid4())
        db_session.add_all(
            [
                models.ApprovalRequest(
                    account_id=test_user.account_id,
                    execution_id=str(run.id),
                    runtime_session_id=request.runtime_session_id,
                    tool_name=request.tool_name,
                    approval_workflow_id=request.approval_workflow_id,
                    correlation_id=correlation,
                    requested_at=request.requested_at - timedelta(seconds=index + 1),
                    status="pending",
                ),
                models.RuntimeSessionActivity(
                    account_id=test_user.account_id,
                    runtime_session_id=call.runtime_session_id,
                    flow_execution_id=run.id,
                    activity_type="tool_call",
                    tool_name=call.tool_name,
                    status="pending_approval",
                    metadata_={"correlation_id": correlation},
                ),
            ]
        )
    db_session.flush()
    with patch.object(db_session, "execute", wraps=db_session.execute) as reads:
        rows = crud_work_case.run_approvals(
            db_session, account_id=test_user.account_id, execution=run
        )
        assert len(rows) == 5 and rows[0].id == request.id
        assert reads.call_count == 1
        for read in reads.call_args_list:
            sql = str(read.args[0])
            assert "LIMIT" in sql and "tool_args" not in sql and "responses" not in sql

    # Older collisions on either side cannot be discarded by either limit.
    old = _now() - timedelta(days=3)
    db_session.add(
        models.ApprovalRequest(
            account_id=test_user.account_id,
            execution_id=str(run.id),
            runtime_session_id=request.runtime_session_id,
            tool_name=request.tool_name,
            approval_workflow_id=request.approval_workflow_id,
            correlation_id=request.correlation_id,
            requested_at=old,
            status="pending",
        )
    )
    db_session.flush()
    rows = crud_work_case.run_approvals(
        db_session, account_id=test_user.account_id, execution=run
    )
    assert len(rows) == 5 and all(row.id != request.id for row in rows)
    first = rows[0]
    db_session.add(
        models.RuntimeSessionActivity(
            account_id=test_user.account_id,
            runtime_session_id=call.runtime_session_id,
            flow_execution_id=run.id,
            activity_type="tool_call",
            tool_name=call.tool_name,
            status="succeeded",
            timestamp=old,
            metadata_={"correlation_id": first.reference},
        )
    )
    db_session.flush()
    rows = crud_work_case.run_approvals(
        db_session, account_id=test_user.account_id, execution=run
    )
    assert len(rows) == 5 and all(row.id != first.id for row in rows)


@pytest.mark.parametrize("binding", ["flow_execution_id", "runtime_session_id"])
def test_run_evidence_managed_caller(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    as_user: Any,
    monkeypatch: pytest.MonkeyPatch,
    binding: str,
) -> None:
    """A runtime credential cannot inherit approval links from its owner."""
    run, request, _ = _captured_approval(db_session, test_user)
    monkeypatch.setattr(
        test_user,
        "_auth_api_key",
        SimpleNamespace(
            id=uuid.uuid4(),
            context_data={
                binding: str(
                    run.id
                    if binding == "flow_execution_id"
                    else request.runtime_session_id
                )
            },
        ),
        raising=False,
    )
    as_user(test_user)
    case = client.get(f"/api/v1/cases/run/{run.id}").json()
    assert case["evidence"] == [] and str(request.id) not in str(case)


def test_run_case_links_attempts_both_ways_and_counts_cost_once(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Each attempt keeps its own cost; this attempt's spend comes from metrics."""
    flow = _flow(db_session, test_user)
    first = _run(db_session, flow, estimated_cost=0.03)
    second = _run(db_session, flow, retry_of_execution_id=first.id, estimated_cost=0.04)
    third = _run(db_session, flow, status="SUCCEEDED", retry_of_execution_id=second.id)
    with patch(
        "preloop.services.execution_metrics.ExecutionMetricsService.get_execution_metrics",
        return_value=_metrics(),
    ):
        case = client.get(f"/api/v1/cases/run/{second.id}").json()

    relations = {item["id"]: item["relation"] for item in case["attempts"]}
    assert relations == {
        str(second.id): "this",
        str(first.id): "retried",
        str(third.id): "retry",
    }
    assert case["cost"]["estimated_cost"] == 0.04
    assert case["cost"]["partial"] is False
    assert case["cost"]["spend_href"] == f"/console/spend?flow_execution_id={second.id}"
    assert case["can_retry"] is True and case["can_stop"] is False
    assert case["links"][0] == {
        "kind": "flow",
        "id": str(flow.id),
        "label": flow.name,
        "href": f"/console/flows/{flow.id}",
    }


def test_run_case_marks_partial_price_and_unmetered(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Unpriced requests flag a partial cost; no requests reads as not metered."""
    flow = _flow(db_session, test_user)
    run = _run(db_session, flow)
    target = "preloop.services.execution_metrics.ExecutionMetricsService.get_execution_metrics"
    with patch(
        target, return_value=_metrics(cost_is_partial=True, unpriced_requests=2)
    ):
        cost = client.get(f"/api/v1/cases/run/{run.id}").json()["cost"]
    assert cost["partial"] is True and cost["unpriced_requests"] == 2

    with patch(
        target,
        return_value=_metrics(api_requests=0, estimated_cost=None, has_pricing=False),
    ):
        cost = client.get(f"/api/v1/cases/run/{run.id}").json()["cost"]
    assert cost["metered"] is False and cost["estimated_cost"] is None

    stored = _run(db_session, flow, estimated_cost=0.25)
    with patch(
        target,
        return_value=_metrics(api_requests=0, estimated_cost=0.0, has_pricing=False),
    ):
        cost = client.get(f"/api/v1/cases/run/{stored.id}").json()["cost"]
    assert cost["metered"] is True and cost["estimated_cost"] == 0.25

    with patch(target, side_effect=RuntimeError("down")):
        cost = client.get(f"/api/v1/cases/run/{run.id}").json()["cost"]
    assert cost["metered"] is False


def test_run_case_without_receipt_is_not_verified(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A finished run without a provider receipt never says posted."""
    flow = _flow(db_session, test_user)
    run = _run(db_session, flow, status="SUCCEEDED")
    case = client.get(f"/api/v1/cases/run/{run.id}").json()
    assert case["publication_verified"] is False
    assert case["publications"] == []

    db_session.add(
        ReviewPublicationReceipt(
            account_id=test_user.account_id,
            execution_id=run.id,
            provider="github",
            repository="example/api",
            pull_request="482",
            review_action="comment",
        )
    )
    db_session.flush()
    case = client.get(f"/api/v1/cases/run/{run.id}").json()
    assert case["publication_verified"] is True
    assert case["publications"][0]["pull_request"] == "482"


def test_run_case_hides_owner_and_other_accounts(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another account's run is missing; a hidden owner is not named."""
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Other", "is_active": True}
    )
    stranger = _member(db_session, other.id)
    foreign_flow = _flow(db_session, stranger)
    foreign = _run(db_session, foreign_flow)
    assert client.get(f"/api/v1/cases/run/{foreign.id}").status_code == 404
    assert client.get(f"/api/v1/cases/run/{foreign.id}/record").status_code == 404

    colleague = _member(db_session, test_user.account_id, "Jane Doe")
    flow = _flow(db_session, colleague)
    flow.created_by_user_id = colleague.id
    db_session.flush()
    run = _run(db_session, flow)
    monkeypatch.setattr(f"{CASES}.own_work_user_id", lambda db, user: None)
    monkeypatch.setattr(f"{CASES}.ensure_execution_visible", lambda *a: None)
    case = client.get(f"/api/v1/cases/run/{run.id}").json()
    assert case["owner"] == "Jane Doe"

    monkeypatch.setattr(f"{CASES}.own_work_user_id", lambda db, user: user.id)
    case = client.get(f"/api/v1/cases/run/{run.id}").json()
    assert case["owner"] is None and case["owner_hidden"] is True
    assert "Jane Doe" not in str(case)


def test_run_record_reads_resource_and_detail_links(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Rows naming the run as resource or in details both count."""
    flow = _flow(db_session, test_user)
    run = _run(db_session, flow)
    by_resource = AuditLog(
        account_id=test_user.account_id,
        action="flow_execution_retry",
        status="success",
        resource_type="flow_execution",
        resource_id=str(run.id),
        timestamp=_now(),
    )
    db_session.add(by_resource)
    by_detail = _audit(db_session, test_user.account_id, flow_execution_id=str(run.id))

    record = client.get(f"/api/v1/cases/run/{run.id}/record").json()

    assert {event["id"] for event in record["events"]} == {
        str(by_resource.id),
        str(by_detail.id),
    }
    assert record["href"] == f"/console/audit?flow_execution_id={run.id}"


def test_trail_access_before_paging(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Neither hidden endpoint nor its existence survives relationship paging."""
    db = db_session
    mine = _flow(db, test_user)
    mine.created_by_user_id = test_user.id
    private = _flow(db, test_user)
    private.created_by_user_id = _member(db, test_user.account_id).id
    other = crud_account.create(db, obj_in={"organization_name": "Other"})
    foreign = _run(db, _flow(db, _member(db, other.id)))
    parent = _run(db, private)
    run = _run(
        db,
        mine,
        parent_execution_id=parent.id,
        root_execution_id=parent.id,
        trigger_event_details={
            "source": "flow_execution",
            "upstream": {"execution_id": str(parent.id), "flow_name": private.name},
        },
    )
    hidden = _run(
        db,
        private,
        retry_of_execution_id=run.id,
        parent_execution_id=run.id,
        root_execution_id=parent.id,
    )
    foreign.parent_execution_id = run.id
    db.flush()
    path = f"/api/v1/cases/run/{run.id}"
    assert client.get(f"/api/v1/cases/run/{foreign.id}/trail").status_code == 404
    assert str(foreign.id) not in client.get(path + "/trail").text
    monkeypatch.setattr(f"{CASES}.own_work_user_id", lambda db, user: user.id)
    monkeypatch.setattr(
        "preloop.services.console_groups.own_work_user_id", lambda db, user: user.id
    )
    response = client.get(path + "/trail")
    assert response.status_code == 200
    assert not response.json()["links"] and not response.json()["next_offset"]
    for secret in (parent.id, private.name, hidden.id, foreign.id):
        assert str(secret) not in response.text
    assert str(hidden.id) not in client.get(path).text
    # Each request in production gets a fresh identity map. Discard the
    # case projection so SQLAlchemy does not reuse its deferred attributes.
    db.expunge(run)
    for suffix in ("", "/tree"):
        detail = client.get(f"/api/v1/flows/executions/{run.id}{suffix}")
        assert detail.status_code == 200
        assert str(parent.id) not in detail.text and private.name not in detail.text
        assert str(hidden.id) not in detail.text
    assert detail.json()["rollup"]["total"] == 0


def test_trail_confirmed_review_and_private_voter(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A receipt belongs to the attempt, and directory access gates the name."""
    run, request, _ = _captured_approval(db_session, test_user)
    voter = _member(db_session, test_user.account_id, "Reviewer")
    request.responses = [{"user_id": str(voter.id), "decision": "approved"}]
    db_session.add(
        ReviewPublicationReceipt(
            account_id=test_user.account_id,
            execution_id=run.id,
            provider="github",
            repository="example/app",
            pull_request="42",
            review_action="comment",
        )
    )
    db_session.flush()
    path = f"/api/v1/cases/run/{run.id}/trail"
    data = client.get(path).json()
    assert data["approvals"][0]["approvers"] == ["Reviewer"]
    assert data["approvals"][0]["outcome"] == "failed"
    (receipt,) = data["receipts"]
    assert receipt["pull_request"] == "42" and "approval_id" not in receipt
    monkeypatch.setattr(f"{CASES}._may", lambda db, user, perm: perm != "view_users")
    response = client.get(path)
    assert response.json()["approvals"][0]["approvers"] == []
    assert "Reviewer" not in response.text and str(voter.id) not in response.text
    monkeypatch.setattr(f"{CASES}._may", lambda db, user, perm: perm != "view_trackers")
    assert client.get(path).json()["receipts"] == []
    monkeypatch.setattr(
        f"{CASES}._may", lambda db, user, perm: perm != "view_runtime_sessions"
    )
    assert client.get(path).json()["approvals"] == []
    monkeypatch.setattr(f"{CASES}._may", lambda db, user, perm: True)
    with patch(
        f"{CASES}.check_global_approval_permission", side_effect=HTTPException(403)
    ):
        response = client.get(path)
        assert not response.json()["approvals"] and str(request.id) not in response.text


def test_trail_direct_edges_and_query_count(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
) -> None:
    """Count all SELECTs at the endpoint with one and fifty direct children."""
    from sqlalchemy import event

    flow = _flow(db_session, test_user)
    parent = _run(db_session, flow, status="SUCCEEDED")
    path = f"/api/v1/cases/run/{parent.id}/trail"
    child = _run(
        db_session,
        flow,
        parent_execution_id=parent.id,
        trigger_event_details={
            "source": "flow_execution",
            "upstream": {
                "execution_id": str(parent.id),
                "status": "SUCCEEDED",
            },
        },
    )
    (link,) = client.get(f"/api/v1/cases/run/{child.id}/trail").json()["links"]
    assert link["direction"] == "parent" and link["id"] == str(parent.id)
    assert link["reason"] == "success"
    connection = db_session.connection()

    def measure() -> tuple[int, dict[str, Any]]:
        """Measure warm reads under the same caller and connection."""
        statements = []

        def count(conn: Any, cursor: Any, sql: str, *args: Any) -> None:
            """Include CTEs in the statement count."""
            if sql.lstrip().upper().startswith(("SELECT", "WITH")):
                statements.append(sql)

        client.get(path)
        event.listen(connection, "before_cursor_execute", count)
        try:
            response = client.get(path)
            assert response.status_code == 200
            return len(statements), response.json()
        finally:
            event.remove(connection, "before_cursor_execute", count)

    first, data = measure()
    assert data["links"][0]["status"] == "FAILED"
    for _ in range(49):
        _run(
            db_session,
            flow,
            parent_execution_id=parent.id,
            trigger_event_details={"source": "flow_delegation"},
        )
    many, data = measure()
    print(f"Trail SELECTs for 1 and 50 children: {first}, {many}")
    assert 0 < first == many
    assert len(data["links"]) == 50 and data["links"][-1]["reason"] == "agent"
    retry = _run(db_session, flow, retry_of_execution_id=parent.id)
    assert client.get(path).json()["next_offset"] == 50
    page = client.get(path + "?offset=50").json()
    assert [(row["id"], row["reason"]) for row in page["links"]] == [
        (str(retry.id), "retry")
    ]
    parked = _run(db_session, flow)
    assert client.get(f"/api/v1/cases/run/{parked.id}/trail").json()["links"] == []
    parent.resume_execution_id = parked.id
    db_session.flush()
    assert (
        client.get(f"/api/v1/cases/run/{parked.id}/trail").json()["links"][0]["reason"]
        == "resume"
    )


def test_trail_similar_calls_never_share_a_result(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Only matching gateway references distinguish these identical requests."""
    run, first, call = _captured_approval(db_session, test_user)
    second = _request(db_session, test_user.account_id, status="declined")
    second.execution_id = first.execution_id
    second.runtime_session_id = first.runtime_session_id
    second.correlation_id = str(uuid.uuid4())
    second.requested_at = first.requested_at
    db_session.add(
        models.RuntimeSessionActivity(
            account_id=test_user.account_id,
            runtime_session_id=call.runtime_session_id,
            flow_execution_id=run.id,
            activity_type="tool_call",
            tool_name=call.tool_name,
            timestamp=call.timestamp,
            status="refused",
            metadata_={"correlation_id": second.correlation_id},
        )
    )
    db_session.flush()
    path = f"/api/v1/cases/run/{run.id}/trail"
    data = client.get(path).json()
    assert {row["approval_id"]: row["outcome"] for row in data["approvals"]} == {
        str(first.id): "failed",
        str(second.id): "refused",
    }
    second.correlation_id = first.correlation_id
    db_session.flush()
    assert client.get(path).json()["approvals"] == []
