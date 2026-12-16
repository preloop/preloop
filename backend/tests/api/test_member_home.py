"""Personal Home: an invited member's plan reads only their own evidence."""

from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import console_outcomes
from preloop.models import models
from preloop.models.crud import crud_user

PLAN = "/api/v1/console/plan"


@pytest.fixture
def member(
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> models.User:
    """A signed-in member without manage_account."""
    handle = uuid4().hex
    user = crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "username": handle,
            "email": f"{handle}@example.com",
            "is_active": True,
        },
    )
    monkeypatch.setattr(console_outcomes, "has_permission", lambda *_args: False)
    app.dependency_overrides[get_current_active_user] = lambda: user
    return user


def provider(db: Session, account_id: object, name: str) -> models.MCPServer:
    """A provider that needs each member's own sign-in."""
    row = models.MCPServer(
        account_id=account_id,
        name=name,
        url=f"https://{name.lower()}.example.com",
        connection_mode="per_member",
    )
    db.add(row)
    db.flush()
    return row


def test_two_sign_ins_and_a_missing_provider(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    member: models.User,
) -> None:
    """One connected provider is done, the other still asks for a sign-in."""
    first = provider(db_session, test_user.account_id, "Billing")
    provider(db_session, test_user.account_id, "Support")
    db_session.add(
        models.UpstreamConnection(
            server_id=first.id, user_id=member.id, state="connected"
        )
    )
    db_session.flush()
    body = client.get(PLAN).json()
    assert body["kind"] == "personal"
    steps = body["personal"]["steps"]
    assert [s["state"] for s in steps] == ["todo", "done", "todo"]
    assert [s["facts"].get("provider") for s in steps[1:]] == ["Billing", "Support"]
    assert body["personal"]["progress"]["verified"] == 1
    assert body["rails"] == [] and body["team"] is None


def test_no_other_member_evidence_leaks(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    member: models.User,
) -> None:
    """The owner's connection never satisfies the member's sign-in."""
    shared = provider(db_session, test_user.account_id, "Billing")
    db_session.add(
        models.UpstreamConnection(
            server_id=shared.id, user_id=test_user.id, state="connected"
        )
    )
    db_session.add(
        models.OAuthMCPAccessToken(
            token_hash=uuid4().hex,
            client_id="c",
            user_id=test_user.id,
            account_id=test_user.account_id,
            auth_context={},
            scopes=[],
        )
    )
    db_session.flush()
    body = client.get(PLAN).json()
    assert [s["state"] for s in body["personal"]["steps"]] == ["todo", "todo"]
    assert test_user.email not in str(body)


def test_member_sees_no_account_setup(
    client: TestClient,
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    member: models.User,
) -> None:
    """A chosen team plan stays out of a member's view unless assigned."""
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    original = console_outcomes.has_permission
    console_outcomes.has_permission = lambda *_args: True  # type: ignore[assignment]
    try:
        client.put("/api/v1/console/outcomes", json={"choices": ["team"]})
    finally:
        console_outcomes.has_permission = original  # type: ignore[assignment]
    app.dependency_overrides[get_current_active_user] = lambda: member
    body = client.get(PLAN).json()
    assert body["kind"] == "personal"
    assert body["team"]["steps"] == []


def test_invited_editor_still_gets_personal_plan(
    client: TestClient,
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
) -> None:
    """An invited member with edit rights still sees their own connections."""
    from datetime import UTC, datetime, timedelta

    handle = uuid4().hex
    invited = crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "username": handle,
            "email": f"{handle}@example.com",
            "is_active": True,
        },
    )
    db_session.add(
        models.UserInvitation(
            account_id=test_user.account_id,
            email=invited.email,
            invited_by=test_user.id,
            token=uuid4().hex,
            status="accepted",
            expires_at=datetime.now(UTC) + timedelta(days=1),
            accepted_by=invited.id,
            accepted_at=datetime.now(UTC),
        )
    )
    db_session.flush()
    app.dependency_overrides[get_current_active_user] = lambda: invited
    body = client.get(PLAN).json()
    assert body["kind"] == "personal"
    assert [s["key"] for s in body["personal"]["steps"]] == ["connect"]
