"""Bringing in a person when the server cannot send email.

The address, tool set, teams and roles that were chosen for the invitation must
reach the new person, whether they open a copied link or an administrator
creates the account for them.
"""

from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_audit_log,
    crud_team,
    crud_user,
    crud_user_invitation,
    tool_sets,
)
from preloop.plugins.account_hooks import ALLOW, Decision, register_authorizer

INVITATIONS = "/api/v1/invitations"
USERS = "/api/v1/users"
EMAIL = "Noor.Haddad@example.com"
PASSWORD = "synthetic-pass-1"


@pytest.fixture
def admin(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> models.User:
    """The account's primary user, in a browser, on a server without email."""
    monkeypatch.setattr("preloop.utils.email.SMTP_HOST", "")
    account = crud_account.get(db_session, id=test_user.account_id)
    account.primary_user_id = test_user.id
    db_session.commit()
    vars(test_user)["_auth_session_digest"] = "browser"
    return test_user


def _set(db: Session, user: models.User, slug: str = "engineers") -> models.ToolSet:
    return tool_sets.save(
        db,
        user.account_id,
        user.id,
        None,
        name=slug.title(),
        slug=slug,
        description="",
        enabled=True,
        include_builtins=True,
        members=set(),
    )


def _invite(client: TestClient, **scope: Any) -> dict[str, Any]:
    response = client.post(INVITATIONS, json={"email": EMAIL, **scope})
    assert response.status_code == 201, response.text
    assert response.json()["email_sent"] is False
    return response.json()


def _person(**extra: Any) -> dict[str, Any]:
    return {"username": "noor_h", "email": EMAIL, "password": PASSWORD, **extra}


def test_direct_creation_applies_and_settles_the_invitation(
    client: TestClient, db_session: Session, admin: models.User
) -> None:
    """The new person has the invited tool set and team; nothing stays pending."""
    tool_set = _set(db_session, admin)
    team = crud_team.create(
        db_session, obj_in={"account_id": admin.account_id, "name": "Platform"}
    )
    db_session.commit()
    invited = _invite(client, tool_set_id=str(tool_set.id), team_ids=[str(team.id)])

    response = client.post(USERS, json=_person(email=EMAIL.lower()))
    assert response.status_code == 201, response.text
    user_id = UUID(response.json()["id"])

    user = crud_user.get(db_session, id=user_id)
    assert user.tool_set_id == tool_set.id
    assert [
        member.id for member in crud_team.get_members(db_session, team_id=team.id)
    ] == [user_id]
    invitation = crud_user_invitation.get(db_session, id=UUID(invited["id"]))
    assert invitation.status == models.UserInvitationStatus.ACCEPTED
    assert invitation.accepted_by == user_id
    # Nobody proved this inbox.
    assert response.json()["email_verified"] is False
    receipt = crud_audit_log.get_by_account(
        db_session, account_id=admin.account_id, action="invitation_accepted"
    )[0]
    assert receipt.user_id == admin.id
    assert receipt.details["created_user_id"] == str(user_id)


@pytest.mark.parametrize("choice", ["set", "none"])
def test_direct_creation_keeps_the_chosen_access(
    client: TestClient, db_session: Session, admin: models.User, choice: str
) -> None:
    """Without an invitation the form's own choice is applied at creation."""
    tool_set = _set(db_session, admin)
    scope = {"tool_set_id": str(tool_set.id)} if choice == "set" else {"no_tools": True}
    response = client.post(USERS, json=_person(**scope))
    assert response.status_code == 201, response.text
    user = crud_user.get(db_session, id=UUID(response.json()["id"]))
    if choice == "set":
        assert user.tool_set_id == tool_set.id
    else:
        saved = tool_sets.get_set(db_session, admin.account_id, user.tool_set_id)
        assert saved is not None
        assert not saved.include_builtins and not saved.members


def test_direct_creation_refuses_a_second_access_choice(
    client: TestClient, db_session: Session, admin: models.User
) -> None:
    """A pending invitation is never silently widened by another choice."""
    tool_set = _set(db_session, admin)
    _invite(client, no_tools=True)
    response = client.post(USERS, json=_person(tool_set_id=str(tool_set.id)))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "invitation_pending"
    assert crud_user.get_by_username(db_session, username="noor_h") is None


@pytest.mark.parametrize(
    "ended",
    ["cancelled", "expired", "accepted", "other_address", "other_account", "unknown"],
)
def test_direct_creation_refuses_when_the_reviewed_invitation_ended(
    client: TestClient, db_session: Session, admin: models.User, ended: str
) -> None:
    """Without the reviewed invitation nobody gets the account's default access."""
    invited = _invite(client, tool_set_id=str(_set(db_session, admin).id))
    invitation_id = UUID(invited["id"])
    invitation = crud_user_invitation.get(db_session, id=invitation_id)
    person = _person(invitation_id=invited["id"])
    if ended == "cancelled":
        cancelled = client.delete(f"{INVITATIONS}/{invitation_id}")
        assert cancelled.status_code in (200, 204), cancelled.text
    elif ended == "expired":
        invitation.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db_session.commit()
    elif ended == "accepted":
        crud_user_invitation.accept(
            db_session, invitation_id=invitation_id, user_id=admin.id
        )
    elif ended == "other_address":
        person["email"] = "someone.else@example.com"
    elif ended == "other_account":
        other = crud_account.create(db_session, obj_in={"organization_name": "Other"})
        foreign = crud_user_invitation.create(
            db_session,
            obj_in={"account_id": other.id, "email": EMAIL, "invited_by": admin.id},
        )
        person["invitation_id"] = str(foreign.id)
    else:
        person["invitation_id"] = str(uuid4())

    response = client.post(USERS, json=person)

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "invitation_not_pending"
    # Another account's invitation is indistinguishable from none.
    hidden = ended in ("other_account", "unknown")
    assert detail["reason"] == ("not_found" if hidden else ended)
    assert crud_user.get_by_username(db_session, username="noor_h") is None


def test_direct_creation_applies_the_reviewed_invitation(
    client: TestClient, db_session: Session, admin: models.User
) -> None:
    """Naming the pending invitation gives its access."""
    tool_set = _set(db_session, admin)
    invited = _invite(client, tool_set_id=str(tool_set.id))
    response = client.post(USERS, json=_person(invitation_id=invited["id"]))
    assert response.status_code == 201, response.text
    user = crud_user.get(db_session, id=UUID(response.json()["id"]))
    assert user.tool_set_id == tool_set.id


@pytest.mark.parametrize("choice", [{}, {"no_tools": True}])
def test_direct_creation_refuses_an_invitation_that_appeared(
    client: TestClient, db_session: Session, admin: models.User, choice: dict[str, Any]
) -> None:
    """Whoever reviewed that there was none is told, whatever they chose."""
    invited = _invite(client, tool_set_id=str(_set(db_session, admin).id))
    response = client.post(USERS, json=_person(invitation_id=None, **choice))
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "invitation_pending"
    assert detail["invitation_id"] == invited["id"]
    assert crud_user.get_by_username(db_session, username="noor_h") is None
    invitation = crud_user_invitation.get(db_session, id=UUID(invited["id"]))
    assert invitation.status == models.UserInvitationStatus.PENDING


def test_direct_creation_without_an_invitation_says_so(
    client: TestClient, admin: models.User
) -> None:
    """Reviewing that none is pending does not get in the way."""
    response = client.post(USERS, json=_person(invitation_id=None))
    assert response.status_code == 201, response.text


def test_direct_creation_needs_authority_over_the_invited_access(
    client: TestClient, db_session: Session, admin: models.User
) -> None:
    """Managing people is not enough to hand yourself an admin's invitation."""
    invited = _invite(client, tool_set_id=str(_set(db_session, admin).id))
    with patch.object(tool_sets, "can_manage", return_value=False):
        response = client.post(USERS, json=_person())
        assert response.status_code == 403
        link = client.post(f"{INVITATIONS}/{invited['id']}/link")
        assert link.status_code == 403
        plain = client.post(USERS, json=_person(email="b@example.com", no_tools=True))
        assert plain.status_code == 403
    assert crud_user.get_by_username(db_session, username="noor_h") is None
    invitation = crud_user_invitation.get(db_session, id=UUID(invited["id"]))
    assert invitation.status == models.UserInvitationStatus.PENDING


def test_link_carries_the_reviewed_access(
    client: TestClient, db_session: Session, admin: models.User
) -> None:
    """The copied link joins with the chosen set, without claiming the inbox."""
    tool_set = _set(db_session, admin)
    invited = _invite(client, tool_set_id=str(tool_set.id))
    response = client.post(f"{INVITATIONS}/{invited['id']}/link")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    url = response.json()["url"]
    assert "/invitations/accept?token=" in url
    token = url.split("token=")[1]
    logs = crud_audit_log.get_by_account(
        db_session, account_id=admin.account_id, action="invitation_link_shown"
    )
    assert [log.resource_id for log in logs] == [invited["id"]]
    assert token not in str(logs[0].details)

    accepted = client.post(
        f"{INVITATIONS}/accept",
        json={"token": token, "username": "noor_h", "password": PASSWORD},
    )
    assert accepted.status_code == 201, accepted.text
    user = crud_user.get(db_session, id=UUID(accepted.json()["user_id"]))
    assert user.tool_set_id == tool_set.id
    assert user.person.email_verified_at is None
    # A used link cannot be shown again.
    again = client.post(f"{INVITATIONS}/{invited['id']}/link")
    assert again.status_code == 409


def test_link_is_refused_where_email_works(
    client: TestClient,
    db_session: Session,
    admin: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Where email works, only the invited inbox receives the link."""
    invited = _invite(client, no_tools=True)
    monkeypatch.setattr("preloop.utils.email.SMTP_HOST", "mail.example.com")
    response = client.post(f"{INVITATIONS}/{invited['id']}/link")
    assert response.status_code == 409
    assert "url" not in response.text


def test_link_needs_a_person_in_a_browser_and_the_account_settings(
    client: TestClient, db_session: Session, admin: models.User
) -> None:
    """An agent, or a role the settings refuse, never sees the link."""
    invited = _invite(client, no_tools=True)
    # The role allows it; the account settings refuse inviting, then assigning.
    for refused in ("invite_users", "manage_account"):
        register_authorizer(
            lambda ctx, action, resource=None, refused=refused: (
                Decision("deny", reason="Refused by the account settings")
                if action == refused
                else ALLOW
            )
        )
        try:
            response = client.post(f"{INVITATIONS}/{invited['id']}/link")
            assert response.status_code == 403, refused
        finally:
            register_authorizer(None)
    del vars(admin)["_auth_session_digest"]
    response = client.post(f"{INVITATIONS}/{invited['id']}/link")
    assert response.status_code == 403


def test_link_of_another_account_is_not_found(
    client: TestClient, db_session: Session, admin: models.User
) -> None:
    """Another account's invitation is indistinguishable from none."""
    other = crud_account.create(db_session, obj_in={"organization_name": "Other"})
    invitation = crud_user_invitation.create(
        db_session,
        obj_in={
            "account_id": other.id,
            "email": "x@example.com",
            "invited_by": admin.id,
        },
    )
    assert client.post(f"{INVITATIONS}/{invitation.id}/link").status_code == 404
