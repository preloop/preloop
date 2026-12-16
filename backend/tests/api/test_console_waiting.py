"""Counts and the pending preview share one caller-scoped predicate."""

from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.jwt import create_access_token
from preloop.models import crud, models
from preloop.models.crud.console_preference import scope_key
from preloop.plugins import account_hooks


def test_waiting_count(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Count beyond a full page, excluding votes, expiry and other recipients."""
    account = test_user.account_id
    mine, other = uuid4(), uuid4()
    crud.crud_approval_workflow.create_many(
        db_session,
        rows=[
            dict(
                id=key,
                account_id=account,
                name=str(key),
                approval_type="manual",
                approver_user_ids=[user],
            )
            for key, user in [(mine, test_user.id), (other, uuid4())]
        ],
    )
    now = datetime.utcnow()
    pending = dict(
        account_id=account,
        approval_workflow_id=mine,
        tool_name="example",
        tool_args={},
        expires_at=now + timedelta(hours=1),
        responses=[],
        status="pending",
    )
    crud.crud_approval_request.create_many(
        db_session,
        rows=[
            *[pending.copy() for _ in range(1249)],
            dict(pending, expires_at=None),
            dict(
                pending,
                responses=[{"user_id": str(test_user.id), "decision": "declined"}],
            ),
            dict(pending, approval_workflow_id=other),
            dict(pending, expires_at=now),
            dict(pending, status="approved"),
        ],
    )
    response = client.get("/api/v1/console/inbox/count")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json()["scope"] == scope_key(test_user, None)
    assert response.json()["count"] == 1250
    assert response.json()["next_expiry"] is not None
    page = client.get("/api/v1/approval-requests?status=pending&inbox=true&limit=1")
    assert page.status_code == 200
    assert page.headers["x-total-count"] == "1250"
    assert len(page.json()) == 1


def test_waiting_routing(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Apply membership changes to the count and preview without a new login."""
    account = test_user.account_id
    team, other = uuid4(), uuid4()
    crud.crud_team.create_many(
        db_session, rows=[dict(id=team, name="Reviewers", account_id=account)]
    )
    by_team, by_other, open_group = uuid4(), uuid4(), uuid4()
    crud.crud_approval_workflow.create_many(
        db_session,
        rows=[
            dict(
                id=key,
                account_id=account,
                name=str(key),
                approval_type="manual",
                approver_team_ids=teams,
                approver_user_ids=[],
            )
            for key, teams in [(by_team, [team]), (by_other, [other]), (open_group, [])]
        ],
    )
    crud.crud_approval_request.create_many(
        db_session,
        rows=[
            dict(
                account_id=account,
                approval_workflow_id=key,
                tool_name=name,
                tool_args={},
                expires_at=datetime.utcnow() + timedelta(hours=1),
                status="pending",
            )
            for key, name in [
                (by_team, "team"),
                (by_other, "other"),
                (open_group, "open"),
                (open_group, "desktop_control"),
            ]
        ],
    )
    count = "/api/v1/console/inbox/count"
    preview = "/api/v1/approval-requests?inbox=true"
    assert client.get(count).json()["count"] == 1
    crud.crud_team.add_member(db_session, team_id=team, user_id=test_user.id)
    totals = client.get(count).json()
    assert totals["count"] == 2
    assert totals["waiting"] == totals["by_kind"]["approvals"] == 3
    assert {row["tool_name"] for row in client.get(preview).json()} == {"team", "open"}
    crud.crud_team.remove_member(db_session, team_id=team, user_id=test_user.id)
    assert client.get(count).json()["count"] == 1
    assert [row["tool_name"] for row in client.get(preview).json()] == ["open"]


def test_waiting_scope(
    app: FastAPI,
    client: TestClient,
    test_user: models.User,
    test_viewer_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bind the count to the verified operator and enforce the approval read."""
    path = "/api/v1/console/inbox/count"
    del app.dependency_overrides[get_current_active_user]
    assert client.get(path).status_code == 401
    token = create_access_token(
        data={"sub": str(test_user.id), "impersonated_by": str(test_viewer_user.id)}
    )
    headers = {"Authorization": f"Bearer {token}"}
    response = client.get(path, headers=headers)
    assert response.status_code == 200
    assert {key: response.json()[key] for key in ("scope", "count", "next_expiry")} == {
        "scope": scope_key(test_user, test_viewer_user.id),
        "count": 0,
        "next_expiry": None,
    }
    monkeypatch.setattr(
        account_hooks, "_authorizer", lambda *args: account_hooks.Decision("deny")
    )
    # A member without approval access can still have other Inbox sources.
    denied = client.get(path, headers=headers)
    assert denied.status_code == 200
    assert denied.json()["waiting"] == denied.json()["count"] == 0
    assert (
        client.get("/api/v1/approval-requests?inbox=true", headers=headers).status_code
        == 403
    )
