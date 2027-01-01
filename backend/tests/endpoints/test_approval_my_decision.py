"""Approval responses carry the caller's own vote as ``my_decision``.

With several approvers a single Deny (or Dismiss on a question, which is a
decline) is recorded as one vote and the request stays pending for the
others. ``my_decision`` lets the console stop asking the person who already
voted, without hiding the request from anyone else.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import (
    crud_approval_event,
    crud_approval_request,
    crud_approval_workflow,
    crud_user,
)
from preloop.models.db.session import SyncApprovalSession
from preloop.models.models.approval_request import ApprovalRequest
from preloop.models.models.tool_configuration import ToolConfiguration
from preloop.models.schemas.tool_configuration import ApprovalWorkflowCreate
from preloop.services.approval_service import ApprovalService


def _colleague(db: Session, account_id: Any) -> models.User:
    """Store a second user in the same account."""
    user = crud_user.create(
        db,
        obj_in={
            "account_id": account_id,
            "email": "jane.doe@example.com",
            "username": "janedoe",
            "full_name": "Jane Doe",
            "is_active": True,
            "email_verified": True,
            "hashed_password": "testpassword",
            "user_source": "local",
        },
    )
    db.flush()
    return user


def _pending_with_vote(
    db: Session,
    account_id: Any,
    voter_id: Any,
    decision: str,
    *,
    require_reason: bool = False,
) -> ApprovalRequest:
    """Store a pending question that one approver has already voted on."""
    workflow = crud_approval_workflow.create(
        db,
        obj_in=ApprovalWorkflowCreate(
            name=f"Two approvers {uuid4().hex[:8]}",
            approval_type="manual",
            require_reason=require_reason,
        ),
        account_id=str(account_id),
    )
    db.flush()
    tool_config = ToolConfiguration(
        tool_name=f"ask_user_{uuid4().hex[:8]}",
        tool_source="builtin",
        account_id=account_id,
        approval_workflow_id=workflow.id,
    )
    db.add(tool_config)
    db.flush()
    row = ApprovalRequest(
        account_id=account_id,
        tool_configuration_id=tool_config.id,
        approval_workflow_id=workflow.id,
        tool_name="ask_user",
        tool_args={"question": "Ship it?"},
        status="pending",
        requested_at=datetime.now(UTC).replace(tzinfo=None),
        expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1),
        approval_token=f"token-{uuid4().hex}",
        responses=[
            {
                "user_id": str(voter_id),
                "decision": decision,
                "comment": None,
                "timestamp": "2026-01-01T00:00:00",
            }
        ],
    )
    db.add(row)
    db.flush()
    return row


def test_voter_sees_own_decline_and_colleague_does_not(
    app: Any,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
) -> None:
    """The vote is scoped to the voter: others still see an open request."""
    row = _pending_with_vote(db_session, test_user.account_id, test_user.id, "declined")
    colleague = _colleague(db_session, test_user.account_id)

    row.approval_workflow.approver_user_ids = [test_user.id, colleague.id]
    db_session.flush()
    listed = client.get("/api/v1/approval-requests", params={"status": "pending"})
    assert listed.status_code == 200, listed.text
    mine = next(r for r in listed.json() if r["id"] == str(row.id))
    assert mine["status"] == "pending"
    assert mine["my_decision"] == "declined"
    detail = client.get(f"/api/v1/approval-requests/{row.id}")
    assert detail.json()["my_decision"] == "declined"
    assert detail.json()["remaining_approver"] == "Jane Doe"
    assert detail.json()["decline_count"] == 1

    app.dependency_overrides[get_current_active_user] = lambda: crud_user.get(
        db_session, id=colleague.id
    )
    theirs = client.get("/api/v1/approval-requests", params={"status": "pending"})
    other = next(r for r in theirs.json() if r["id"] == str(row.id))
    assert other["status"] == "pending"
    assert other["my_decision"] is None


def test_decline_response_reports_the_recorded_vote(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A decline that only records a vote says so instead of looking ignored."""
    row = _pending_with_vote(
        db_session, test_user.account_id, test_user.id, "declined", require_reason=True
    )
    service = MagicMock()
    service.get_approval_request = AsyncMock(
        return_value=MagicMock(
            account_id=test_user.account_id, status="pending", tool_name="ask_user"
        )
    )
    service.decline_request = AsyncMock(return_value=row)
    base = "preloop.api.endpoints.approval_requests"
    with (
        patch(f"{base}.ApprovalService", return_value=service),
        patch(f"{base}.get_async_db_session") as get_session,
        patch(f"{base}.attributed_async", new=AsyncMock(side_effect=lambda _, r: r)),
        patch(f"{base}._reject_managed_publication_decision"),
        patch(f"{base}._reject_managed_maintenance_decision"),
        patch(f"{base}._advance_security_maintenance", new=AsyncMock()),
    ):
        get_session.return_value.__aenter__.return_value = SyncApprovalSession(
            db_session
        )
        response = client.post(
            f"/api/v1/approval-requests/{row.id}/decline",
            json={"comment": "Check the date"},
        )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "pending"
    assert response.json()["my_decision"] == "declined"
    assert response.json()["require_reason"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("close", [False, True])
async def test_one_of_two_approvers_declining_records_a_vote(close: bool) -> None:
    """Quorum 1 of 2 named approvers: a decline persists and stays pending."""
    voter, other = uuid4(), uuid4()
    workflow = MagicMock(
        close_on_decline=close,
        approvals_required=1,
        approver_user_ids=[voter, other],
        approver_team_ids=None,
    )
    request = MagicMock(
        id=uuid4(),
        account_id=uuid4(),
        status="pending",
        responses=[],
        approval_workflow=workflow,
        # A bare mock answers every attribute; this request carries no plan.
        rule_context={},
    )
    db = MagicMock(
        commit=AsyncMock(),
        refresh=AsyncMock(),
        run_sync=AsyncMock(return_value="approver@example.com"),
    )
    service = ApprovalService(db, "http://localhost")
    with (
        patch.object(
            service,
            "get_approval_request_for_update",
            new=AsyncMock(return_value=request),
        ),
        patch.object(service, "_require_consent_owner", new=AsyncMock()),
        patch.object(
            service, "_reject_if_not_actionable", new=AsyncMock(return_value=None)
        ),
        patch.object(
            service, "_external_decision_fields", new=AsyncMock(return_value={})
        ),
        patch.object(service, "_record_event", new=AsyncMock()) as record_event,
        patch.object(service, "_broadcast_approval_update", new=AsyncMock()),
        patch.object(service, "update_approval_request", new=AsyncMock()) as update,
    ):
        result = await service.decline_request(request.id, None, user_id=voter)

    if close:
        update.assert_awaited_once()
        assert update.await_args.args[1].status == "declined"
        assert request.responses[0]["decision"] == "declined"
        return
    assert record_event.await_args.kwargs["detail"] == (
        "Declined by approver@example.com (1 decline(s))"
    )
    update.assert_not_called()
    db.commit.assert_awaited()
    assert result.status == "pending"
    assert result.responses == [
        {
            "user_id": str(voter),
            "decision": "declined",
            "comment": None,
            "timestamp": result.responses[0]["timestamp"],
        }
    ]


def test_decided_filters_history_and_my_votes_before_paging(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Keep terminal outcomes and my own votes, never a colleague's open work."""
    now = datetime.now(UTC).replace(tzinfo=None)

    def request(voter: Any) -> models.ApprovalRequest:
        return _pending_with_vote(db_session, test_user.account_id, voter, "declined")

    mine = request(test_user.id)
    stale = request(uuid4())
    stale.expires_at = now - timedelta(minutes=5)
    expected = {str(mine.id): "pending", str(stale.id): "expired"}
    for status in ("approved", "declined", "expired", "cancelled"):
        row = request(uuid4())
        row.status = status
        expected[str(row.id)] = status
    request(uuid4())
    other_tool = request(test_user.id)
    other_tool.tool_name = "other"
    other_question = request(test_user.id)
    other_question.tool_args = {"question": "Something else?"}
    db_session.flush()

    found = {}
    for skip in range(0, len(expected), 2):
        response = client.get(
            "/api/v1/approval-requests",
            params={
                "status": "decided",
                "tool_name": "ask_user",
                "q": "Ship it",
                "skip": skip,
                "limit": 2,
            },
        )
        assert response.status_code == 200
        assert response.headers["X-Total-Count"] == str(len(expected))
        found.update({item["id"]: item["status"] for item in response.json()})
    assert found == expected


def test_awaiting_me_filters_voted_rows_before_the_page_limit(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A full page of voted rows cannot hide an older request still for me."""
    voted = [
        _pending_with_vote(db_session, test_user.account_id, test_user.id, "declined")
        for _ in range(2)
    ]
    older = _pending_with_vote(db_session, test_user.account_id, uuid4(), "declined")
    older.requested_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)
    db_session.flush()

    page = client.get(
        "/api/v1/approval-requests",
        params={"status": "pending", "awaiting_me": "true", "limit": 2},
    )
    assert page.status_code == 200, page.text
    assert [r["id"] for r in page.json()] == [str(older.id)]
    assert page.headers["X-Total-Count"] == "1"

    everything = client.get("/api/v1/approval-requests", params={"status": "pending"})
    ids = {r["id"] for r in everything.json()}
    assert {str(v.id) for v in voted} | {str(older.id)} <= ids


@pytest.mark.parametrize(
    ("evidence", "status", "automatic", "ai", "expected"),
    [
        ("none", "approved", None, False, False),
        ("response", "approved", None, False, True),
        ("event", "declined", None, False, True),
        ("viewed", "approved", None, False, False),
        ("response", "pending", None, False, False),
        ("response", "approved", "native_tool_approvals_off", False, False),
        ("event", "approved", None, True, False),
    ],
)
def test_human_attribution_requires_recorded_decision_evidence(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    evidence: str,
    status: str,
    automatic: str | None,
    ai: bool,
    expected: bool,
) -> None:
    """List and detail distinguish votes from absent automatic metadata."""
    row = _pending_with_vote(db_session, test_user.account_id, test_user.id, status)
    row.status = status
    row.auto_approved_reason = automatic
    row.decided_by_ai = ai
    if evidence != "response":
        row.responses = None
    db_session.flush()
    if evidence in {"event", "viewed"}:
        crud_approval_event.record(
            db_session,
            approval_request_id=row.id,
            account_id=row.account_id,
            event_type="vote_received" if evidence == "event" else "viewed",
            detail="Recorded token decision" if evidence == "event" else "Viewed",
        )
    detail = client.get(f"/api/v1/approval-requests/{row.id}")
    assert detail.status_code == 200
    assert detail.json()["human_decision_recorded"] is expected
    page = client.get("/api/v1/approval-requests")
    item = next(item for item in page.json() if item["id"] == str(row.id))
    assert item["human_decision_recorded"] is expected
    assert "responses" not in item
    assert not crud_approval_event.request_ids_with_votes(
        db_session, account_id=uuid4(), request_ids=[row.id]
    )


def test_route_wake_survives_legacy_edits(
    db_session: Session, test_user: models.User
) -> None:
    """A partial route update cannot silently turn waking back on."""
    route = crud_approval_workflow.create(
        db_session,
        account_id=str(test_user.account_id),
        obj_in={"name": "Example review", "wake_after_approval": False},
    )
    crud_approval_workflow.update(
        db_session, db_obj=route, obj_in={"workflow_config": {"stages": []}}
    )
    db_session.refresh(route)
    assert not route.wake_after_approval
    crud_approval_workflow.update(
        db_session, db_obj=route, obj_in={"wake_after_approval": True}
    )
    db_session.refresh(route)
    assert route.wake_after_approval and route.workflow_config["stages"] == []


def test_new_and_existing_workflow_decline_settings(
    db_session: Session, test_user: models.User
) -> None:
    """Omitted settings on creation and on a legacy update have different defaults."""
    workflow = crud_approval_workflow.create(
        db_session,
        account_id=str(test_user.account_id),
        obj_in={"name": "Example review", "workflow_config": {"stages": []}},
    )
    assert workflow.close_on_decline
    assert workflow.workflow_config["stages"] == []
    workflow.workflow_config = {"stages": []}
    db_session.flush()
    crud_approval_workflow.update(
        db_session, db_obj=workflow, obj_in={"name": "Updated"}
    )
    assert not workflow.close_on_decline
    crud_approval_workflow.update(
        db_session, db_obj=workflow, obj_in={"close_on_decline": True}
    )
    assert workflow.close_on_decline and workflow.workflow_config["stages"] == []


@pytest.mark.parametrize("status", ["approved", "declined"])
def test_uncollected_human_items_before_pagination(
    client: TestClient, db_session: Session, test_user: models.User, status: str
) -> None:
    """Irrelevant newer requests cannot hide older answers or inflate totals."""
    rows = [
        _pending_with_vote(db_session, test_user.account_id, test_user.id, status)
        for _ in range(5)
    ]
    now = datetime.now(UTC).replace(tzinfo=None)
    for index, row in enumerate(rows):
        row.requested_at = now - timedelta(minutes=index)
        row.status = status
        row.item_kind = (None, "act", "decide", "provide", "act")[index]
    rows[1].picked_up_at = now
    rows[1].dialog_shown = True
    rows[2].dialog_shown = False
    rows[3].rule_context = {"caller_stopped_at": now.isoformat()}
    rows[4].defaulted_at = now
    db_session.flush()

    url = "/api/v1/approval-requests"
    params = {"status": status, "uncollected_human_items": "true", "limit": 2}
    page = client.get(url, params=params)
    assert page.status_code == 200, page.text
    assert [r["id"] for r in page.json()] == [str(r.id) for r in rows[2:4]]
    assert page.headers["X-Total-Count"] == "3"
    everything = client.get(url, params={"status": status})
    assert {str(r.id) for r in rows} <= {r["id"] for r in everything.json()}


def test_an_answer_after_the_wait_ended_is_awaiting_delivery(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The list follows ``human_items.answer_is_owed`` for a wait that ended."""
    from preloop.services import human_items

    row = _pending_with_vote(db_session, test_user.account_id, test_user.id, "approved")
    row.status = "approved"
    row.item_kind = "decide"
    now = datetime.now(UTC).replace(tzinfo=None)
    row.rule_context = {"wait_ended_at": now.isoformat()}
    db_session.flush()

    assert human_items.answer_is_owed(row)
    page = client.get(
        "/api/v1/approval-requests",
        params={"status": "approved", "uncollected_human_items": "true"},
    )
    assert page.status_code == 200, page.text
    assert [r["id"] for r in page.json()] == [str(row.id)]


def test_in_band_history_cannot_displace_a_resume_answer(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """More than a page of in-band or recorded answers never needs pickup."""
    owed = _pending_with_vote(
        db_session, test_user.account_id, test_user.id, "approved"
    )
    owed.status = "approved"
    owed.item_kind = "decide"
    owed.tool_args = {"continuation": {"mode": "resume"}}
    now = datetime.now(UTC).replace(tzinfo=None)
    owed.requested_at = now - timedelta(hours=1)
    crud_approval_request.create_many(
        db_session,
        rows=[
            {
                "account_id": test_user.account_id,
                "tool_configuration_id": owed.tool_configuration_id,
                "approval_workflow_id": owed.approval_workflow_id,
                "tool_name": "ask_user",
                "tool_args": {"continuation": {"mode": mode}},
                "item_kind": "decide",
                "status": "approved",
                "requested_at": now,
                "expires_at": now + timedelta(hours=1),
                "approval_token": f"token-{uuid4().hex}",
            }
            for mode in ["waiting"] * 101 + ["record"]
        ],
    )
    db_session.flush()
    page = client.get(
        "/api/v1/approval-requests",
        params={"status": "approved", "uncollected_human_items": "true", "limit": 100},
    )
    assert page.status_code == 200, page.text
    assert [r["id"] for r in page.json()] == [str(owed.id)]
    assert page.headers["X-Total-Count"] == "1"
