"""Approval and run cases: one scoped read per case, with record and gaps.

All fixtures are synthetic. Each test names the acceptance line it covers.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_approval_workflow,
    crud_flow,
    crud_flow_execution,
    crud_user,
    crud_work_case,
)
from preloop.models.models.approval_request import ApprovalRequest
from preloop.models.models.audit_log import AuditLog
from preloop.models.models.review_publication_receipt import ReviewPublicationReceipt
from preloop.models.models.tool_configuration import ToolConfiguration
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.models.schemas.tool_configuration import ApprovalWorkflowCreate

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
        obj_in=ApprovalWorkflowCreate(
            name=f"Refund approvers {uuid.uuid4().hex[:8]}", approval_type="manual"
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
    }

    declined = _request(db_session, test_user.account_id, status="declined")
    case = client.get(f"/api/v1/cases/approval/{declined.id}").json()
    assert case["receipt"]["state"] == "not_run"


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
            db_session,
            account_id=test_user.account_id,
            request_id=row.id,
            actor_id=actor,
            decision=decision,
            channel="console",
            at=datetime.now(UTC),
        )
        row.rule_context = {"source": "tool_rule", "rule_name": "Edited later"}
        db_session.flush()

    evidence = row.decision_evidence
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
        db_session,
        account_id=test_user.account_id,
        request_id=row.id,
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
    service = MagicMock()
    service.get_approval_request = AsyncMock(
        return_value=MagicMock(
            account_id=test_user.account_id, status="pending", tool_name="create_refund"
        )
    )
    service.decline_request = AsyncMock(return_value=row)
    base = "preloop.api.endpoints.approval_requests"
    with (
        patch(f"{base}.ApprovalService", return_value=service),
        patch(f"{base}.get_async_db_session") as get_session,
        patch(f"{base}.attributed_async", new=AsyncMock(side_effect=lambda _, r: r)),
        patch(f"{base}.require_decision_credential"),
        patch(f"{base}._reject_managed_publication_decision"),
        patch(f"{base}._reject_managed_maintenance_decision"),
        patch(f"{base}._advance_security_maintenance", new=AsyncMock()),
    ):
        get_session.return_value.__aenter__.return_value = MagicMock()
        response = client.post(f"/api/v1/approval-requests/{row.id}/decline")

    assert response.status_code == 200, response.text
    db_session.refresh(row)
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
