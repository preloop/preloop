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
from preloop.models.crud.base import CRUDBase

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
    assert [s["facts"]["member_connection_state"] for s in steps[1:]] == [
        "connected",
        "disconnected",
    ]
    assert body["rails"] == [] and body["team"] is None


@pytest.mark.parametrize(
    ("code", "reason"),
    [("access_denied", "access_denied"), ("untrusted detail", "authorization_failed")],
)
def test_member_plan_limits_sign_in_reason(
    client: TestClient,
    db_session: Session,
    member: models.User,
    code: str,
    reason: str,
) -> None:
    """Expose only the affected member's public diagnostic on Home."""
    service = provider(db_session, member.account_id, "Calendar")
    CRUDBase(models.UpstreamConnection).create(
        db_session,
        obj_in=dict(
            server_id=service.id,
            user_id=member.id,
            state="reconnect_required",
            sign_in_error=code,
        ),
    )
    response = client.get(PLAN)
    facts = response.json()["personal"]["steps"][1]["facts"]
    assert facts["member_connection_state"] == "reconnect_required"
    assert facts["member_sign_in_error"] == reason
    assert "untrusted detail" not in response.text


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


def test_personal_preview_uses_live_member_set_and_connections(
    client: TestClient,
    db_session: Session,
    member: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing sign-in is uncertain and no other account resource is exposed."""
    from datetime import UTC, datetime

    from preloop.models.crud import tool_sets
    from preloop.services import multiuser

    monkeypatch.setattr(multiuser, "access_control", lambda: object())
    mine = provider(db_session, member.account_id, "Available")
    hidden = provider(db_session, member.account_id, "Excluded")
    for server in (mine, hidden):
        server.auth_type = "bearer"
        db_session.add(
            models.MCPTool(
                mcp_server_id=server.id,
                name="list_tickets",
                input_schema={},
                discovered_at=datetime.now(UTC).isoformat(),
            )
        )
    db_session.flush()
    scope = tool_sets.save(
        db_session,
        member.account_id,
        member.id,
        None,
        name="Service tools",
        slug="service",
        description="",
        enabled=True,
        include_builtins=False,
        members={(mine.id, None)},
    )
    member.tool_set_id = scope.id
    db_session.flush()
    body = client.get(PLAN).json()["personal"]
    assert body["sets"] == ["Service tools"]
    assert body["role"]["label"] == "member"
    assert hidden.name not in str(body)
    assert len(body["samples"]) == 1
    assert body["samples"][0]["outcome"] == "indeterminate"
    assert body["steps"][1]["facts"]["auth_type"] == "bearer"
    scope.enabled = False
    db_session.flush()
    body = client.get(PLAN).json()["personal"]
    assert body["samples"] == []
    assert [s["key"] for s in body["steps"]] == ["connect"]


def test_more_than_fifty_sign_ins_keep_the_whole_count(
    client: TestClient, db_session: Session, member: models.User
) -> None:
    """The final provider remains reachable and progress counts all providers."""
    for i in range(51):
        provider(db_session, member.account_id, f"Provider-{i:02}")
    first = client.get(PLAN).json()["personal"]
    last = client.get(PLAN, params={"provider_offset": 50}).json()["personal"]
    assert len(first["steps"]) == 51
    assert len(last["steps"]) == 2
    assert (
        first["progress"]
        == last["progress"]
        == {"total": 52, "verified": 0, "skipped": 0}
    )
    assert last["steps"][1]["facts"]["provider"] == "Provider-50"
    assert not last["role"]["enforced"]
