"""Rollout plan: hand off, skip and restore are conditional and audited."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import console_outcomes
from preloop.models import models
from preloop.models.crud import console_inbox, console_plan, crud_user
from preloop.models.crud import crud_permission, crud_role, crud_user_role
from tests.permission_helpers import grant_permission

PLAN = "/api/v1/console/plan"
OUTCOMES = "/api/v1/console/outcomes"
EVERYTHING = console_inbox.InboxAccess(view_flows=True)


def member(db: Session, account_id: Any, name: str = "Jane Doe") -> models.User:
    """An active member of the account."""
    handle = uuid4().hex
    return crud_user.create(
        db,
        obj_in={
            "account_id": account_id,
            "username": handle,
            "email": f"{handle}@example.com",
            "full_name": name,
            "is_active": True,
        },
    )


def _invitation_role(
    db: Session, invitation: models.UserInvitation, permission_name: str
) -> models.Role:
    """Give this invitation a local role with only the step's permission."""
    permission = crud_permission.get_by_name(db, name=permission_name)
    assert permission is not None and permission.is_active
    role = crud_role.create(
        db,
        obj_in={
            "account_id": invitation.account_id,
            "name": f"plan-{permission_name}",
            "role_permissions": [models.RolePermission(permission_id=permission.id)],
        },
        commit=False,
    )
    invitation.role_ids = str(role.id)
    return role


def step(body: dict[str, Any], key: str) -> dict[str, Any]:
    """One step of the team plan in a plan read."""
    return next(s for s in body["team"]["steps"] if s["key"] == key)


def change(client: TestClient, key: str, **payload: Any) -> Any:
    """Send one step change."""
    return client.patch(f"{PLAN}/steps/{key}", json=payload)


@pytest.fixture
def plan(client: TestClient) -> dict[str, Any]:
    """A started team plan."""
    client.put(OUTCOMES, json={"choices": ["team"]})
    return dict(client.get(PLAN).json())


def test_hand_off_routes_exactly_one_assignment(
    client: TestClient,
    app: FastAPI,
    db_session: Session,
    test_user: models.User,
    plan: dict[str, Any],
) -> None:
    """The recipient gets one Inbox row, even after a repeated hand-off."""
    colleague = member(db_session, test_user.account_id)
    grant_permission(db_session, colleague, "manage_agents")
    revision = step(plan, "agents")["revision"]
    first = change(
        client,
        "agents",
        action="hand_off",
        revision=revision,
        owner_id=str(colleague.id),
    )
    assert first.status_code == 200, first.text
    moved = step(first.json(), "agents")
    assert moved["owner"] == {"id": str(colleague.id), "name": "Jane Doe"}
    again = change(
        client,
        "agents",
        action="hand_off",
        revision=moved["revision"],
        owner_id=str(colleague.id),
    )
    assert again.status_code == 200
    rows, _ = console_inbox.read_page(
        db_session, colleague, EVERYTHING, kind="assignments"
    )
    assert [row["id"] for row in rows] == ["assignment:agents"]
    assert rows[0]["title"] == "Test User handed you Onboard agents"
    counts = console_inbox.read_counts(db_session, colleague, EVERYTHING)
    assert counts["by_kind"]["assignments"] == 1
    # The editor's own steps are not routed back to them.
    mine, _ = console_inbox.read_page(
        db_session, test_user, EVERYTHING, kind="assignments"
    )
    assert mine == []
    # A member sees only the work assigned to them; access stays the same.
    app.dependency_overrides[get_current_active_user] = lambda: colleague
    original = console_outcomes.has_permission
    console_outcomes.has_permission = lambda *_args: False  # type: ignore[assignment]
    try:
        view = client.get(PLAN).json()
        assert [s["key"] for s in view["team"]["steps"]] == ["agents"]
        assert view["can_edit"] is False
        refused = change(
            client, "agents", action="skip", revision=moved["revision"], reason="Later"
        )
        assert refused.status_code == 403
    finally:
        console_outcomes.has_permission = original  # type: ignore[assignment]


def test_stale_revision_and_rejected_recipient(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    plan: dict[str, Any],
) -> None:
    """A concurrent change wins; another account's person is refused."""
    revision = step(plan, "team")["revision"]
    colleague = member(db_session, test_user.account_id)
    grant_permission(db_session, colleague, "invite_users")
    assert (
        change(
            client,
            "team",
            action="hand_off",
            revision=revision,
            owner_id=str(colleague.id),
        ).status_code
        == 200
    )
    stale = change(
        client, "team", action="hand_off", revision=revision, owner_id=str(test_user.id)
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["revision"] == revision + 1
    outsider = change(
        client,
        "team",
        action="hand_off",
        revision=revision + 1,
        owner_id=str(test_viewer_user.id),
    )
    assert outsider.status_code == 422
    inactive = member(db_session, test_user.account_id)
    inactive.is_active = False
    db_session.flush()
    assert (
        change(
            client,
            "team",
            action="hand_off",
            revision=revision + 1,
            owner_id=str(inactive.id),
        ).status_code
        == 422
    )


def test_invitation_keeps_owner_until_accepted_once(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    plan: dict[str, Any],
) -> None:
    """Pending keeps the current owner; acceptance by the invitee routes once."""
    invite = models.UserInvitation(
        account_id=test_user.account_id,
        email="new.person@example.com",
        invited_by=test_user.id,
        token=uuid4().hex,
        status="pending",
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )
    role = _invitation_role(db_session, invite, "manage_policies")
    db_session.add(invite)
    db_session.flush()
    revision = step(plan, "controls")["revision"]
    body = change(
        client,
        "controls",
        action="hand_off",
        revision=revision,
        invitation_id=str(invite.id),
    ).json()
    pending = step(body, "controls")
    assert pending["owner"]["id"] == str(test_user.id)
    assert pending["invitation"]["status"] == "pending"
    newcomer = member(db_session, test_user.account_id, "New Person")
    assert (
        console_plan.route_accepted_invitation(db_session, invite, test_viewer_user)
        == []
    )
    assert console_plan.route_accepted_invitation(db_session, invite, newcomer) == []
    replay = change(
        client,
        "controls",
        action="hand_off",
        revision=revision,
        invitation_id=str(invite.id),
    )
    assert replay.status_code == 200
    assert step(replay.json(), "controls")["revision"] == revision + 1
    invite.status = "accepted"
    invite.accepted_by = newcomer.id
    crud_user_role.create(
        db_session,
        obj_in={"user_id": newcomer.id, "role_id": role.id},
        commit=False,
    )
    db_session.flush()
    assert console_plan.route_accepted_invitation(db_session, invite, test_user) == []
    moved = console_plan.route_accepted_invitation(db_session, invite, newcomer)
    assert [row.step_key for row in moved] == ["controls"]
    assert console_plan.route_accepted_invitation(db_session, invite, newcomer) == []
    db_session.refresh(moved[0])
    assert moved[0].owner_id == newcomer.id
    assert [h["action"] for h in moved[0].history][-2:] == ["invited", "accepted"]


@pytest.mark.parametrize("status", ["pending", "expired", "cancelled"])
def test_expired_or_cancelled_invitation_is_refused(
    status: str,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    plan: dict[str, Any],
) -> None:
    """Only a pending invitation can carry a step."""
    invite = models.UserInvitation(
        account_id=test_user.account_id,
        email="late@example.com",
        invited_by=test_user.id,
        token=uuid4().hex,
        status=status,
        expires_at=datetime.now(UTC) - timedelta(days=1),
    )
    db_session.add(invite)
    db_session.flush()
    response = change(
        client,
        "reports",
        action="hand_off",
        revision=step(plan, "reports")["revision"],
        invitation_id=str(invite.id),
    )
    assert response.status_code == 422


def test_skip_and_restore(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    plan: dict[str, Any],
) -> None:
    """Blank reasons fail, text is kept, skipped never counts as verified."""
    revision = step(plan, "presets")["revision"]
    blank = change(client, "presets", action="skip", revision=revision, reason="   ")
    assert blank.status_code == 422
    assert blank.json()["detail"] == "Enter a reason."
    body = change(
        client,
        "presets",
        action="skip",
        revision=revision,
        reason="  Später — nach dem Pilot  ",
    ).json()
    skipped = step(body, "presets")
    assert skipped["state"] == "skipped"
    assert skipped["skipped"]["reason"] == "Später — nach dem Pilot"
    assert skipped["skipped"]["by"] == "Test User"
    assert body["team"]["progress"] == {"verified": 0, "skipped": 1, "total": 6}
    assert (
        change(client, "presets", action="restore", revision=revision).status_code
        == 409
    )
    restored = change(
        client, "presets", action="restore", revision=skipped["revision"]
    ).json()
    again = step(restored, "presets")
    assert again["state"] == "todo"  # a new evidence read
    assert again["skipped"] is None


def test_skip_while_delegated_keeps_owner(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    plan: dict[str, Any],
) -> None:
    """A delegated step can be skipped; the owner stays and the Inbox row goes."""
    colleague = member(db_session, test_user.account_id)
    grant_permission(db_session, colleague, "create_flows")
    body = change(
        client,
        "review",
        action="hand_off",
        revision=step(plan, "review")["revision"],
        owner_id=str(colleague.id),
    ).json()
    body = change(
        client,
        "review",
        action="skip",
        revision=step(body, "review")["revision"],
        reason="Not using reviews yet",
    ).json()
    assert step(body, "review")["owner"]["id"] == str(colleague.id)
    rows, _ = console_inbox.read_page(
        db_session, colleague, EVERYTHING, kind="assignments"
    )
    assert rows == []


def test_unknown_step_and_plan_not_started(client: TestClient) -> None:
    """Changes need a started plan and a known step."""
    assert change(client, "team", action="restore", revision=1).status_code == 422
    client.put(OUTCOMES, json={"choices": ["team"]})
    assert change(client, "nope", action="restore", revision=1).status_code == 422


def test_people_search_pages_members(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """Only active members of this account are offered."""
    member(db_session, test_user.account_id, "Searchable Person")
    found = client.get(
        f"{PLAN}/people", params={"q": "searchable", "step": "team"}
    ).json()
    assert [p["name"] for p in found["people"]] == ["Searchable Person"]
    assert found["next_offset"] is None
    everyone = client.get(f"{PLAN}/people?step=team").json()["people"]
    assert str(test_viewer_user.id) not in {p["id"] for p in everyone}


def test_invite_binding_rechecks_permission_and_account(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
    plan: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Never bind an invitation across accounts or after the inviter loses access."""
    from preloop.api.endpoints import console_plan as endpoint

    def invitation(user: models.User) -> models.UserInvitation:
        row = models.UserInvitation(
            account_id=user.account_id,
            email="recipient@example.com",
            invited_by=user.id,
            token=uuid4().hex,
            status="pending",
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
        db_session.add(row)
        db_session.flush()
        return row

    revision = step(plan, "agents")["revision"]
    other = invitation(test_viewer_user)
    mine = invitation(test_user)
    db_session.commit()

    def bind(row: models.UserInvitation) -> int:
        return change(
            client,
            "agents",
            action="hand_off",
            revision=revision,
            invitation_id=str(row.id),
        ).status_code

    assert bind(other) == 422
    with monkeypatch.context() as gates:
        gates.setattr(
            endpoint.get_plugin_manager(),
            "get_enabled_features",
            lambda: {"features": {}},
        )
        body = step(client.get(PLAN).json(), "agents")
        assert not body["facts"]["can_invite"] and not body["facts"]["can_search"]
        assert client.get(f"{PLAN}/people?step=team").status_code == 403
        assert bind(mine) == 403
    with monkeypatch.context() as gates:
        gates.setattr(console_plan, "members_have_full_access", lambda: False)
        assert bind(mine) == 422
    with monkeypatch.context() as gates:
        gates.setattr(endpoint, "has_permission", lambda *_: False)
        assert bind(mine) == 403
        assert client.get("/api/v1/console/plan/people?step=team").status_code == 403
    # Keep the invitation roleless through the rejection checks above.
    _invitation_role(db_session, mine, "manage_agents")
    assert bind(mine) == 200
    recipient = member(db_session, test_user.account_id)
    mine.accepted_by = recipient.id
    mine.status = "accepted"
    db_session.flush()
    monkeypatch.setattr(console_plan, "eligible", lambda *_: False)
    assert console_plan.route_accepted_invitation(db_session, mine, recipient) == []
    assert step(client.get("/api/v1/console/plan").json(), "agents")["owner"][
        "id"
    ] == str(test_user.id)
