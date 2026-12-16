"""Approval writers must enforce the current route, including after a notice."""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import datetime
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import create_access_token
from preloop.api.endpoints import approval_requests, public_approval
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_approval_event,
    crud_approval_request,
    crud_approval_scope_grant,
    crud_approval_workflow,
    crud_chat,
    crud_team,
    crud_user,
    owner_consent,
)
from preloop.models.db.session import SyncApprovalSession, get_db_session
from preloop.services.approval_service import ApprovalService
from tests.endpoints.test_approval_scope import _agent_and_session
from tests.permission_helpers import grant_permission


@pytest.fixture
def api(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    """Run HTTP decisions and the real vote transaction on the fixture database."""
    session = SyncApprovalSession(db_session)

    @asynccontextmanager
    async def shared_session() -> AsyncIterator[SyncApprovalSession]:
        yield session

    for module in (approval_requests, public_approval):
        monkeypatch.setattr(module, "get_async_db_session", shared_session)
    monkeypatch.setattr(ApprovalService, "_broadcast_approval_update", AsyncMock())
    monkeypatch.setattr(ApprovalService, "_release_parked_executions", AsyncMock())
    monkeypatch.setattr(ApprovalService, "_deliver_item_answer", AsyncMock())
    monkeypatch.setattr(ApprovalService, "_enqueue_lifecycle", AsyncMock())
    app = FastAPI()
    app.include_router(approval_requests.router)
    app.include_router(public_approval.router)
    app.dependency_overrides[get_db_session] = lambda: db_session
    app.dependency_overrides[approval_requests._async_db_session] = lambda: session
    with TestClient(app) as client:
        token = create_access_token({"sub": str(test_user.id)})
        client.headers["Authorization"] = f"Bearer {token}"
        yield client


def _pending(
    db: Session,
    user: models.User,
    *,
    users: list[UUID] | None = None,
    teams: list[UUID] | None = None,
    quorum: int = 1,
) -> models.ApprovalRequest:
    """Create a synthetic request on a distinct manual workflow."""
    workflow = crud_approval_workflow.create(
        db,
        account_id=str(user.account_id),
        obj_in={
            "name": uuid4().hex,
            "approval_type": "manual",
            "approver_user_ids": users,
            "approver_team_ids": teams,
            "approvals_required": quorum,
        },
    )
    return crud_approval_request.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "approval_workflow_id": workflow.id,
            "tool_name": "example_write",
            "tool_args": {},
        },
    )


def _untouched(db: Session, row: models.ApprovalRequest) -> None:
    """A refused vote leaves no decision, remembered scope or timeline entry."""
    db.refresh(row)
    assert row.status == "pending"
    assert not row.responses
    assert row.approval_scope is None
    assert row.resolved_at is None
    assert not crud_approval_event.get_by_request(db, approval_request_id=row.id)


@pytest.mark.parametrize(
    "path,approve",
    [("approve", True), ("decline", False), ("decide", True), ("decide", False)],
)
def test_global_decider_outside_route_cannot_vote(
    api: TestClient,
    db_session: Session,
    test_user: models.User,
    path: str,
    approve: bool,
) -> None:
    """A global decision permission cannot substitute for assignment."""
    row = _pending(db_session, test_user, users=[uuid4()])
    assert not crud_chat.eligible_approver(db_session, test_user, row.id)
    response = api.post(
        f"/approval-requests/{row.id}/{path}", json={"approved": approve}
    )
    assert response.status_code == 403
    _untouched(db_session, row)


@pytest.mark.parametrize("approve", [True, False])
def test_batch_checks_each_route(
    api: TestClient, db_session: Session, test_user: models.User, approve: bool
) -> None:
    """One denied row cannot authorize or block its neighbours in the batch."""
    denied = _pending(db_session, test_user, teams=[uuid4()])
    allowed = _pending(db_session, test_user, users=[test_user.id])
    response = api.post(
        "/approval-requests/decide-batch",
        json={"ids": [str(denied.id), str(allowed.id)], "approved": approve},
    )
    assert response.status_code == 200
    blocked, accepted = response.json()["results"]
    assert not blocked["ok"]
    assert blocked["error"] == "Not authorized to decide this request"
    assert accepted["ok"]
    assert accepted["status"] == ("approved" if approve else "declined")
    _untouched(db_session, denied)


def test_team_membership_is_live_for_each_quorum_vote(
    api: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Removal after delivery blocks a vote until the member is routed again."""
    second = crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "username": "reviewer",
            "email": "reviewer@example.com",
            "email_verified": True,
        },
    )
    grant_permission(db_session, second, "decide_approvals")
    team = crud_team.create(
        db_session, obj_in={"account_id": test_user.account_id, "name": "Review"}
    )
    crud_team.add_member(db_session, team_id=team.id, user_id=second.id)
    row = _pending(
        db_session, test_user, users=[test_user.id], teams=[team.id], quorum=2
    )
    path = f"/approval-requests/{row.id}/approve"
    assert api.post(path).json()["status"] == "pending"
    assert api.post(path).json()["status"] == "pending"
    assert crud_chat.eligible_approver(db_session, second, row.id)
    token = create_access_token({"sub": str(second.id)})
    api.headers["Authorization"] = f"Bearer {token}"
    crud_team.remove_member(db_session, team_id=team.id, user_id=second.id)
    assert api.post(path).status_code == 403
    db_session.refresh(row)
    assert row.responses
    assert [vote["user_id"] for vote in row.responses] == [str(test_user.id)]
    crud_team.add_member(db_session, team_id=team.id, user_id=second.id)
    assert api.post(path).json()["status"] == "approved"


@pytest.mark.parametrize("change", ["assignment", "deactivation", "permission"])
def test_route_rechecked_after_endpoint_read(
    api: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """A change before the vote lock invalidates an otherwise valid decision."""
    row = _pending(db_session, test_user, users=[test_user.id])
    original = ApprovalService.get_approval_request_for_update

    async def changed(
        service: ApprovalService, request_id: UUID
    ) -> models.ApprovalRequest | None:
        if change == "assignment":
            crud_approval_workflow.update(
                db_session,
                db_obj=row.approval_workflow,
                obj_in={"approver_user_ids": [uuid4()]},
            )
        elif change == "deactivation":
            crud_user.update(db_session, db_obj=test_user, obj_in={"is_active": False})
        else:
            monkeypatch.setattr(
                "preloop.utils.permissions.user_holds_permission", lambda *_: False
            )
        return await original(service, request_id)

    monkeypatch.setattr(ApprovalService, "get_approval_request_for_update", changed)
    assert api.post(f"/approval-requests/{row.id}/approve").status_code == 403
    _untouched(db_session, row)


@pytest.mark.parametrize("via_team", [False, True])
def test_escalation_is_an_assignment_only_after_trigger(
    api: TestClient, db_session: Session, test_user: models.User, via_team: bool
) -> None:
    """The escalation notice adds its recipients to the existing route."""
    row = _pending(db_session, test_user, users=[uuid4()])
    if via_team:
        team = crud_team.create(
            db_session,
            obj_in={"account_id": test_user.account_id, "name": "Escalation"},
        )
        crud_team.add_member(db_session, team_id=team.id, user_id=test_user.id)
        route = {"escalation_team_ids": [team.id]}
    else:
        route = {"escalation_user_ids": [test_user.id]}
    crud_approval_workflow.update(
        db_session, db_obj=row.approval_workflow, obj_in=route
    )
    path = f"/approval-requests/{row.id}/decline"
    assert api.post(path).status_code == 403
    crud_approval_request.update(
        db_session, db_obj=row, obj_in={"escalation_triggered_at": datetime.utcnow()}
    )
    assert crud_chat.eligible_approver(db_session, test_user, row.id)
    assert api.post(path).json()["status"] == "declined"


def test_personal_decision_key_needs_a_route(
    api: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A separate scoped key can decide an open workflow but cannot bypass a route."""
    _, key = crud_api_key.issue(
        db_session,
        obj_in={
            "name": "Decision key",
            "account_id": test_user.account_id,
            "user_id": test_user.id,
            "scopes": ["decide_approvals"],
        },
    )
    api.headers["Authorization"] = f"Bearer {key}"
    denied = _pending(db_session, test_user, users=[uuid4()])
    assert api.post(f"/approval-requests/{denied.id}/approve").status_code == 403
    _untouched(db_session, denied)
    open_row = _pending(db_session, test_user)
    assert (
        api.post(f"/approval-requests/{open_row.id}/approve").json()["status"]
        == "approved"
    )


def test_private_consent_keeps_the_bound_owner_route(
    api: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The private owner can decide even without a global permission."""
    _, row, _ = owner_consent.get_or_create(
        db_session,
        account_id=test_user.account_id,
        owner_user_id=test_user.id,
        action="agent_session_start",
        subject_id=uuid4().hex,
        request_key=uuid4().hex,
        details={},
    )

    def deny_global(*args: object, **kwargs: object) -> None:
        raise HTTPException(403)

    monkeypatch.setattr(
        approval_requests, "check_global_approval_permission", deny_global
    )
    monkeypatch.setattr(
        "preloop.utils.permissions.user_holds_permission", lambda *_: False
    )
    assert (
        api.post(f"/approval-requests/{row.id}/approve").json()["status"] == "approved"
    )


@pytest.mark.parametrize("route", ["approve", "decline"])
def test_link_delegation_is_request_specific_and_checks_any_bearer(
    api: TestClient, db_session: Session, test_user: models.User, route: str
) -> None:
    """A link works alone, but a second credential must also be authorized."""
    row = _pending(db_session, test_user, users=[uuid4()])
    path = f"/approval/{row.id}/{route}"
    params = {"token": row.approval_token}
    assert api.post(path, params=params).status_code == 403
    _untouched(db_session, row)
    del api.headers["Authorization"]
    assert api.post(path, params={"token": uuid4().hex}).status_code == 404
    assert api.post(path, params=params).status_code == 200
    db_session.refresh(row)
    assert row.status == ("approved" if route == "approve" else "declined")


def test_link_and_bearer_do_not_supply_two_quorum_votes(
    api: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Including a valid bearer keeps the link's single anonymous vote."""
    row = _pending(db_session, test_user, users=[test_user.id, uuid4()], quorum=2)
    path = f"/approval/{row.id}/approve"
    params = {"token": row.approval_token}
    assert api.post(path, params=params).json()["status"] == "pending"
    del api.headers["Authorization"]
    assert api.post(path, params=params).json()["status"] == "pending"
    db_session.refresh(row)
    assert row.responses
    assert [vote["user_id"] for vote in row.responses] == ["anonymous"]


def test_question_correction_still_needs_the_current_route(
    api: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A default remains correctable by its current recipients."""
    row = _pending(db_session, test_user, users=[uuid4()])
    crud_approval_request.update(
        db_session,
        db_obj=row,
        obj_in={
            "tool_name": "ask_user",
            "item_kind": "decide",
            "status": "approved",
            "answered_via": "default",
            "defaulted_at": datetime.utcnow(),
            "approver_comment": "default answer",
        },
    )
    path = f"/approval-requests/{row.id}/decide"
    body = {"approved": True, "answer_text": "new answer"}
    assert api.post(path, json=body).status_code == 403
    db_session.refresh(row)
    assert row.approver_comment == "default answer"
    assert not row.responses
    crud_approval_workflow.update(
        db_session,
        db_obj=row.approval_workflow,
        obj_in={"approver_user_ids": [test_user.id]},
    )
    assert api.post(path, json=body).status_code == 200
    db_session.refresh(row)
    assert row.approver_comment == "new answer"


def test_foreign_workflow_cannot_delegate_even_to_a_named_member(
    api: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Workflow and request must belong to the same account."""
    row = _pending(db_session, test_user)
    other = crud_account.create(db_session, obj_in={"organization_name": "Other"})
    workflow = crud_approval_workflow.create(
        db_session,
        account_id=str(other.id),
        obj_in={"name": "Other workflow", "approver_user_ids": [test_user.id]},
    )
    crud_approval_request.update(
        db_session, db_obj=row, obj_in={"approval_workflow_id": workflow.id}
    )
    assert api.post(f"/approval-requests/{row.id}/decline").status_code == 403
    _untouched(db_session, row)


def test_unrouted_decision_cannot_create_a_scope_grant(
    api: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Remembering an approval requires authority over the held call."""
    row = _pending(db_session, test_user, users=[uuid4()])
    agent, _ = _agent_and_session(db_session, test_user)
    crud_approval_request.update(
        db_session, db_obj=row, obj_in={"managed_agent_id": agent.id}
    )
    response = api.post(
        f"/approval-requests/{row.id}/approve", json={"scope": "always"}
    )
    assert response.status_code == 403
    _untouched(db_session, row)
    assert not crud_approval_scope_grant.list_active_for_agent(
        db_session, account_id=test_user.account_id, managed_agent_id=agent.id
    )
