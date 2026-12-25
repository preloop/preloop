"""Exact-scope invitations: reviewed set, teams, roles and approver workflow."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from preloop.api.endpoints import invitations as endpoint
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_approval_workflow,
    crud_audit_log,
    crud_permission,
    crud_role,
    crud_team,
    crud_user,
    crud_user_invitation,
    crud_user_role,
    tool_sets,
)
from preloop.models.crud.billing import billing
from preloop.schemas.invitation import InvitationAccept
from preloop.services import multiuser
from sqlalchemy import event
from sqlalchemy.orm import Session

API = "/api/v1/invitations"
EMAIL = "jane.doe@example.com"


class FlushOnlyOverlay:
    """A role overlay that writes inside the caller's transaction."""

    def validate_invitation_roles(
        self, db: Session, current_user: models.User, role_ids: list[UUID]
    ) -> list[UUID]:
        """Accept every requested role."""
        return role_ids

    def apply_invitation_roles(
        self, db: Session, user: models.User, invitation: models.UserInvitation
    ) -> None:
        """Grant each stored role without committing."""
        for role_id in (invitation.role_ids or "").split(","):
            crud_user_role.create(
                db,
                obj_in={"user_id": user.id, "role_id": UUID(role_id)},
                commit=False,
            )


@pytest.fixture
def admin(db_session: Session, test_user: models.User) -> models.User:
    """Make the test user the account's primary user, who may assign sets."""
    account = crud_account.get(db_session, id=test_user.account_id)
    account.primary_user_id = test_user.id
    db_session.commit()
    return test_user


@pytest.fixture
def mail() -> Iterator[MagicMock]:
    """Capture invitation mail and isolate optional services."""
    with (
        patch.object(multiuser, "access_control", return_value=FlushOnlyOverlay()),
        patch("preloop.api.endpoints.invitations.send_invitation_email") as send,
        patch(
            "preloop.services.account_setup_service."
            "notify_admins_user_joined_organization"
        ),
    ):
        send.return_value = True
        yield send


def _set(db: Session, user: models.User, slug: str = "readers") -> models.ToolSet:
    """Create a committed tool set in the user's account."""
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


def _team(db: Session, account_id: UUID, name: str = "Platform") -> models.Team:
    """Create a committed team."""
    team = crud_team.create(db, obj_in={"account_id": account_id, "name": name})
    db.commit()
    return team


def _workflow(db: Session, account_id: UUID, name: str = "Deploys") -> Any:
    """Create a committed approval workflow."""
    workflow = crud_approval_workflow.create(
        db, obj_in={"name": name}, account_id=str(account_id)
    )
    db.commit()
    return workflow


def _role(db: Session, account_id: UUID) -> models.Role:
    """Create a committed custom role in the account."""
    role = crud_role.create(db, obj_in={"account_id": account_id, "name": "Reviewer"})
    db.commit()
    return role


def _other_account(db: Session) -> models.Account:
    """Create a second account."""
    account = crud_account.create(db, obj_in={"organization_name": "Other Org"})
    db.commit()
    return account


def _exact(
    client: TestClient,
    db: Session,
    user: models.User,
    *,
    agents_step: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    """Issue an exact invitation with a set, team, role and workflow."""
    tool_set = _set(db, user)
    team = _team(db, user.account_id)
    workflow = _workflow(db, user.account_id)
    role = _role(db, user.account_id)
    if agents_step:
        # The reviewed scope includes the recipient role's permissions.
        permission = crud_permission.get_by_name(db, name="manage_agents")
        assert permission is not None and permission.is_active
        crud_role.assign_permission(db, role_id=role.id, permission_id=permission.id)
    body = {
        "email": EMAIL,
        "tool_set_id": str(tool_set.id),
        "team_ids": [str(team.id)],
        "role_ids": [str(role.id)],
        "workflow_id": str(workflow.id),
        **extra,
    }
    response = client.post(API, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _accept(db: Session, mail: MagicMock, username: str = "jane") -> dict[str, Any]:
    """Redeem the last mailed invitation through the password path."""
    token = mail.call_args.kwargs["token"]
    return endpoint._accept_invitation(
        db,
        token,
        InvitationAccept(token=token, username=username, password="Passw0rd!x"),
    )


def _invitation(db: Session, invitation_id: str) -> models.UserInvitation:
    """Read an invitation afresh."""
    row = crud_user_invitation.get(db, id=UUID(invitation_id))
    assert row is not None
    db.refresh(row)
    return row


def test_a_private_agent_selection_cannot_be_planned_for_a_person(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """Its owner is one agent, so every call by the person would be refused."""
    own = _set(db_session, admin)
    db_session.add(
        models.AgentAccess(
            account_id=admin.account_id,
            user_id=admin.id,
            operation_id=uuid4(),
            agent_id=uuid4(),
            tool_set_id=own.id,
        )
    )
    db_session.commit()
    response = client.post(API, json={"email": EMAIL, "tool_set_id": str(own.id)})
    assert response.status_code == 422, response.text
    assert "belongs to one agent" in response.json()["detail"]
    mail.assert_not_called()


def test_create_exact_stores_digest_and_labels(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """The reviewed scope is stored, hashed and labelled; no token leaks."""
    data = _exact(client, db_session, admin)
    assert len(data["scope_digest"]) == 64
    assert data["tool_set_name"] == "Readers"
    assert data["workflow_name"] == "Deploys"
    assert data["team_names"] == ["Platform"]
    assert data["email_sent"] is True
    assert "token" not in data

    listed = client.get(API).json()["invitations"][0]
    assert listed["tool_set_id"] == data["tool_set_id"]
    assert listed["scope_digest"] == data["scope_digest"]

    receipts = crud_audit_log.get_by_account(
        db_session, account_id=str(admin.account_id)
    )
    planned = [r for r in receipts if r.action == "invitation_scope_planned"]
    assert len(planned) == 1
    assert mail.call_args.kwargs["token"] not in str(planned[0].details)


def test_legacy_create_keeps_nulls(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """Without a set the invitation is legacy and acceptance behaves as before."""
    team = _team(db_session, admin.account_id)
    response = client.post(API, json={"email": EMAIL, "team_ids": [str(team.id)]})
    data = response.json()
    assert response.status_code == 201
    assert data["tool_set_id"] is None
    assert data["workflow_id"] is None
    assert data["scope_digest"] is None
    assert data["team_names"] == ["Platform"]

    # A legacy invitation still skips a team deleted before acceptance.
    crud_team.delete(db_session, id=team.id)
    db_session.commit()
    result = _accept(db_session, mail)
    user = crud_user.get(db_session, id=UUID(result["user_id"]))
    assert user.tool_set_id is None


def test_workflow_requires_a_set(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """Approver intent without a reviewed set is rejected."""
    workflow = _workflow(db_session, admin.account_id)
    response = client.post(API, json={"email": EMAIL, "workflow_id": str(workflow.id)})
    assert response.status_code == 422


@pytest.mark.parametrize("field", ["tool_set_id", "workflow_id"])
def test_cross_account_ids_are_not_found(
    client: TestClient,
    db_session: Session,
    admin: models.User,
    mail: MagicMock,
    field: str,
) -> None:
    """A set or workflow from another account is reported as missing."""
    other = _other_account(db_session)
    own_set = _set(db_session, admin)
    if field == "tool_set_id":
        foreign = tool_sets.save(
            db_session,
            other.id,
            None,
            None,
            name="Theirs",
            slug="theirs",
            description="",
            enabled=True,
            include_builtins=True,
            members=set(),
        )
        body = {"email": EMAIL, "tool_set_id": str(foreign.id)}
    else:
        foreign = _workflow(db_session, other.id, name="Theirs")
        body = {
            "email": EMAIL,
            "tool_set_id": str(own_set.id),
            "workflow_id": str(foreign.id),
        }
    assert client.post(API, json=body).status_code == 404
    assert (
        crud_user_invitation.get_by_email(
            db_session, email=EMAIL, account_id=admin.account_id
        )
        is None
    )


def test_cross_account_team_keeps_403(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """Teams keep their existing refusal code."""
    other = _other_account(db_session)
    team = _team(db_session, other.id)
    own_set = _set(db_session, admin)
    response = client.post(
        API,
        json={
            "email": EMAIL,
            "tool_set_id": str(own_set.id),
            "team_ids": [str(team.id)],
        },
    )
    assert response.status_code == 403


def test_assigning_a_set_requires_account_management(
    client: TestClient, db_session: Session, test_user: models.User, mail: MagicMock
) -> None:
    """invite_users alone does not let a member hand out a tool set."""
    own_set = _set(db_session, test_user)
    with patch.object(tool_sets, "can_manage", return_value=False):
        response = client.post(
            API, json={"email": EMAIL, "tool_set_id": str(own_set.id)}
        )
    assert response.status_code == 403


def test_duplicate_email_rejected(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """A second pending invitation for the same address is refused."""
    _exact(client, db_session, admin)
    response = client.post(API, json={"email": EMAIL.upper()})
    assert response.status_code == 400


def test_no_tools_creates_then_reuses_empty_set(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """An explicit "No tools" choice maps to one empty deny-all set."""
    first = client.post(API, json={"email": EMAIL, "no_tools": True}).json()
    second = client.post(
        API, json={"email": "john.doe@example.com", "no_tools": True}
    ).json()
    assert first["tool_set_id"] == second["tool_set_id"]
    row = tool_sets.get_set(db_session, admin.account_id, UUID(first["tool_set_id"]))
    assert not row.members and not row.rules and not row.include_builtins


def test_pending_set_cannot_be_deleted(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """The set is protected while pending and released once cancelled."""
    data = _exact(client, db_session, admin)
    response = client.delete(f"/api/v1/tool-sets/{data['tool_set_id']}")
    assert response.status_code == 409

    assert client.delete(f"{API}/{data['id']}").status_code == 204
    response = client.delete(f"/api/v1/tool-sets/{data['tool_set_id']}")
    assert response.status_code == 204


def test_set_change_makes_acceptance_stale(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """Editing the reviewed set after issue refuses acceptance."""
    data = _exact(client, db_session, admin)
    row = tool_sets.get_set(db_session, admin.account_id, UUID(data["tool_set_id"]))
    row.include_builtins = False
    db_session.commit()
    with pytest.raises(HTTPException) as caught:
        _accept(db_session, mail)
    assert caught.value.status_code == 409
    assert caught.value.detail["code"] == "invitation_scope_stale"
    assert _invitation(db_session, data["id"]).status == "pending"


def test_team_change_makes_acceptance_stale(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """A team deleted after issue refuses acceptance instead of skipping it."""
    data = _exact(client, db_session, admin)
    team_id = UUID(data["team_ids"])
    crud_team.delete(db_session, id=team_id)
    db_session.commit()
    with pytest.raises(HTTPException) as caught:
        _accept(db_session, mail)
    assert caught.value.status_code == 409
    assert crud_user.get_by_username(db_session, username="jane") is None


def test_deleted_workflow_makes_acceptance_stale(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """A deleted approver workflow refuses acceptance as stale."""
    data = _exact(client, db_session, admin)
    workflow = crud_approval_workflow.get(
        db_session, id=UUID(data["workflow_id"]), account_id=str(admin.account_id)
    )
    db_session.delete(workflow)
    db_session.commit()
    with pytest.raises(HTTPException) as caught:
        _accept(db_session, mail)
    assert caught.value.detail["code"] == "invitation_scope_stale"


def test_password_accept_applies_whole_scope_in_one_commit(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """Set at insert, team, role, approver and receipt land in one commit."""
    data = _exact(client, db_session, admin)
    commits = []
    listener = lambda session: commits.append(1)  # noqa: E731
    event.listen(db_session, "before_commit", listener)
    try:
        result = _accept(db_session, mail)
    finally:
        event.remove(db_session, "before_commit", listener)
    assert len(commits) == 1
    assert result["tool_set_id"] == data["tool_set_id"]

    user = crud_user.get(db_session, id=UUID(result["user_id"]))
    assert str(user.tool_set_id) == data["tool_set_id"]
    assert [t.name for t in crud_team.get_user_teams(db_session, user_id=user.id)] == [
        "Platform"
    ]
    assert data["role_ids"] in {
        str(r.role_id)
        for r in db_session.query(models.UserRole).filter_by(user_id=user.id)
    }
    workflow = crud_approval_workflow.get(
        db_session, id=UUID(data["workflow_id"]), account_id=str(admin.account_id)
    )
    assert user.id in workflow.approver_user_ids
    invitation = _invitation(db_session, data["id"])
    assert invitation.status == "accepted"
    assert invitation.tool_set_id is None
    receipts = [
        r
        for r in crud_audit_log.get_by_account(
            db_session, account_id=str(admin.account_id)
        )
        if r.action == "invitation_accepted"
    ]
    assert len(receipts) == 1
    assert receipts[0].details["scope_digest"] == data["scope_digest"]


def test_sso_accept_applies_set_at_insert(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """The SSO redemption path shares the same exact-scope acceptance."""
    data = _exact(client, db_session, admin)
    with patch.object(endpoint, "_sso_available", return_value=True):
        result = endpoint._accept_invitation(
            db_session, mail.call_args.kwargs["token"], None
        )
    user = crud_user.get(db_session, id=UUID(result["user_id"]))
    assert str(user.tool_set_id) == data["tool_set_id"]
    assert user.user_source == "sso"


def test_deactivated_inviter_does_not_block_acceptance(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """Acceptance is judged by the reviewed scope, not the inviter's state."""
    data = _exact(client, db_session, admin)
    admin.is_active = False
    db_session.commit()
    result = _accept(db_session, mail)
    user = crud_user.get(db_session, id=UUID(result["user_id"]))
    assert str(user.tool_set_id) == data["tool_set_id"]


@pytest.mark.parametrize("action", ["cancel", "resend"])
def test_resend_and_cancel_refuse_finished_invitations(
    client: TestClient,
    db_session: Session,
    admin: models.User,
    mail: MagicMock,
    action: str,
) -> None:
    """Accepted invitations stay accepted under both answers.

    The original 400 text answer is the default; with ``conflict_detail`` the
    409 names the member the invitation created.
    """
    data = _exact(client, db_session, admin)
    result = _accept(db_session, mail)
    url = f"{API}/{data['id']}"

    def call(**params: str) -> Any:
        return (
            client.delete(url, params=params)
            if action == "cancel"
            else client.post(f"{url}/resend", params=params)
        )

    response = call()
    assert response.status_code == 400
    assert response.json()["detail"] == f"Cannot {action} an accepted invitation"
    response = call(conflict_detail="true")
    assert response.status_code == 409
    assert response.json()["detail"]["accepted_user_id"] == result["user_id"]
    # Neither refusal changed the invitation or its member.
    invitation = _invitation(db_session, data["id"])
    assert invitation.status == models.UserInvitationStatus.ACCEPTED
    assert str(invitation.accepted_by) == result["user_id"]


def test_cancel_twice_is_a_conflict(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """A cancelled invitation cannot be cancelled or resent again."""
    data = _exact(client, db_session, admin)
    assert client.delete(f"{API}/{data['id']}").status_code == 204
    response = client.delete(f"{API}/{data['id']}")
    assert response.status_code == 400
    assert "cancelled" in response.json()["detail"]
    assert (
        client.delete(
            f"{API}/{data['id']}", params={"conflict_detail": "true"}
        ).status_code
        == 409
    )
    response = client.post(f"{API}/{data['id']}/resend")
    assert response.status_code == 400
    assert "status" in response.json()["detail"]
    response = client.post(
        f"{API}/{data['id']}/resend", params={"conflict_detail": "true"}
    )
    assert response.status_code == 409
    assert response.json()["detail"]["status"] == "cancelled"


def test_cancel_then_accept_fails(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """Cancellation that wins the lock leaves nothing for acceptance."""
    data = _exact(client, db_session, admin)
    client.delete(f"{API}/{data['id']}")
    with pytest.raises(HTTPException) as caught:
        _accept(db_session, mail)
    assert caught.value.status_code == 400
    assert crud_user.get_by_username(db_session, username="jane") is None


def test_second_accept_fails(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """A token redeems once."""
    _exact(client, db_session, admin)
    _accept(db_session, mail)
    with pytest.raises(HTTPException):
        _accept(db_session, mail, username="jane2")
    assert crud_user.get_by_username(db_session, username="jane2") is None


def test_concurrent_cancel_after_token_check_is_detected(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """A cancel landing between the token read and the lock is caught."""
    data = _exact(client, db_session, admin)
    original = crud_user_invitation.lock

    def cancel_first(db: Session, **kwargs: Any) -> Any:
        row = original(db, **kwargs)
        crud_user_invitation.cancel_locked(db, invitation=row)
        return row

    with patch.object(crud_user_invitation, "lock", side_effect=cancel_first):
        with pytest.raises(HTTPException) as caught:
            _accept(db_session, mail)
    assert caught.value.status_code == 409
    assert caught.value.detail["status"] == "cancelled"
    assert crud_user.get_by_username(db_session, username="jane") is None


def _boom(*args: Any, **kwargs: Any) -> None:
    raise RuntimeError("injected")


def _user_then_boom(original: Any) -> Any:
    def insert(*args: Any, **kwargs: Any) -> Any:
        original(*args, **kwargs)
        raise RuntimeError("injected")

    return insert


def _audit_boom(original: Any) -> Any:
    def log(db: Session, **kwargs: Any) -> Any:
        if kwargs.get("action") == "invitation_accepted":
            raise RuntimeError("injected")
        return original(db, **kwargs)

    return log


class _RaisingOverlay(FlushOnlyOverlay):
    def apply_invitation_roles(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("injected")


@pytest.mark.parametrize("step", ["seat", "user", "team", "role", "workflow", "audit"])
def test_failure_at_any_write_rolls_back_everything(
    client: TestClient,
    db_session: Session,
    admin: models.User,
    mail: MagicMock,
    step: str,
) -> None:
    """No user remains and the invitation stays pending after any failure."""
    data = _exact(client, db_session, admin)
    targets = {
        "seat": (billing, "lock_account", _boom),
        "user": (
            billing,
            "accept_invitation_flush",
            _user_then_boom(billing.accept_invitation_flush),
        ),
        "team": (crud_team, "add_member_flush", _boom),
        "role": (multiuser, "access_control", lambda: _RaisingOverlay()),
        "workflow": (crud_user_invitation, "add_workflow_approver", _boom),
        "audit": (crud_audit_log, "log_action", _audit_boom(crud_audit_log.log_action)),
    }
    owner, name, replacement = targets[step]
    with patch.object(owner, name, side_effect=replacement):
        with pytest.raises(RuntimeError):
            _accept(db_session, mail)
    assert crud_user.get_by_username(db_session, username="jane") is None
    invitation = _invitation(db_session, data["id"])
    assert invitation.status == "pending"
    assert str(invitation.tool_set_id) == data["tool_set_id"]


def test_missing_overlay_refuses_restricted_roles(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """Without a role overlay at acceptance, roles are never silently dropped."""
    data = _exact(client, db_session, admin)
    with patch.object(multiuser, "access_control", return_value=None):
        with pytest.raises(HTTPException) as caught:
            _accept(db_session, mail)
    assert caught.value.status_code == 409
    assert _invitation(db_session, data["id"]).status == "pending"


def test_committing_overlay_is_refused(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """An overlay that commits mid-acceptance aborts it."""

    class Committing(FlushOnlyOverlay):
        def apply_invitation_roles(self, db: Session, *args: Any) -> None:
            db.commit()

    _exact(client, db_session, admin)
    with patch.object(multiuser, "access_control", return_value=Committing()):
        with pytest.raises(HTTPException):
            _accept(db_session, mail)
    assert crud_user.get_by_username(db_session, username="jane") is None


def test_delivery_failure_keeps_invitation_and_resend_retries_same_id(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """A failed email keeps the invitation; resend reuses it unchanged."""
    mail.return_value = False
    data = _exact(client, db_session, admin)
    assert data["email_sent"] is False
    token = mail.call_args.kwargs["token"]

    mail.return_value = True
    response = client.post(f"{API}/{data['id']}/resend")
    assert response.status_code == 200
    assert response.json() == {
        "id": data["id"],
        "email_sent": True,
        "email_error": None,
    }
    assert mail.call_args.kwargs["token"] == token
    invitation = _invitation(db_session, data["id"])
    assert invitation.scope_digest == data["scope_digest"]


def test_resend_by_another_admin_after_inviter_left(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """Another admin can resend an invitation whose inviter was deactivated."""
    data = _exact(client, db_session, admin)
    other = crud_user.create(
        db_session,
        obj_in={
            "account_id": admin.account_id,
            "email": "john.doe@example.com",
            "username": f"john-{uuid4().hex[:6]}",
            "is_active": False,
            "user_source": "local",
        },
    )
    invitation = _invitation(db_session, data["id"])
    invitation.invited_by = other.id
    db_session.commit()
    response = client.post(f"{API}/{data['id']}/resend")
    assert response.status_code == 200
    assert response.json()["id"] == data["id"]


def _member(db: Session, account_id: UUID, *, active: bool) -> models.User:
    """Create a committed member of an account."""
    user = crud_user.create(
        db,
        obj_in={
            "account_id": account_id,
            "email": f"{uuid4().hex[:8]}@example.com",
            "username": f"member-{uuid4().hex[:8]}",
            "is_active": active,
            "user_source": "local",
        },
    )
    db.commit()
    return user


def test_new_approvers_must_be_active_account_members(
    client: TestClient, db_session: Session, admin: models.User
) -> None:
    """Workflows refuse outsiders and inactive members as new approvers."""
    other = _other_account(db_session)
    outsider = _member(db_session, other.id, active=True)
    inactive = _member(db_session, admin.account_id, active=False)
    active = _member(db_session, admin.account_id, active=True)
    base = "/api/v1/approval-workflows"
    for user in (outsider, inactive):
        response = client.post(
            base, json={"name": "Refused", "approver_user_ids": [str(user.id)]}
        )
        assert response.status_code == 400, response.text

    created = client.post(
        base, json={"name": "Allowed", "approver_user_ids": [str(active.id)]}
    )
    assert created.status_code == 201, created.text
    workflow_id = created.json()["id"]

    # An approver deactivated later does not block unrelated edits.
    active.is_active = False
    db_session.commit()
    kept = client.put(
        f"{base}/{workflow_id}",
        json={"approver_user_ids": [str(active.id)], "description": "Edited"},
    )
    assert kept.status_code == 200, kept.text
    added = client.put(
        f"{base}/{workflow_id}",
        json={"approver_user_ids": [str(active.id), str(inactive.id)]},
    )
    assert added.status_code == 400


@pytest.mark.parametrize("reviewed", [False, True])
@pytest.mark.parametrize("stored_repeat", [False, True])
def test_repeated_invitation_roles_are_granted_once(
    client: TestClient,
    db_session: Session,
    admin: models.User,
    mail: MagicMock,
    reviewed: bool,
    stored_repeat: bool,
) -> None:
    """New and pending invitations preserve each distinct role in request order."""
    first = _role(db_session, admin.account_id)
    second = crud_role.create(
        db_session, obj_in={"account_id": admin.account_id, "name": "Operator"}
    )
    roles = [str(first.id), str(second.id)]
    repeated = [*roles, roles[0]]
    response = client.post(
        API,
        json={
            "email": EMAIL,
            "role_ids": roles if stored_repeat else repeated,
            "no_tools": reviewed,
        },
    )
    assert response.status_code == 201
    data = response.json()
    assert data["role_ids"] == ",".join(roles)
    assert (data["scope_digest"] is not None) == reviewed
    invitation = _invitation(db_session, data["id"])
    assert invitation.role_ids == data["role_ids"]
    if stored_repeat:
        # Older invitations can have repeated entries with the same scope digest.
        crud_user_invitation.update(
            db_session, db_obj=invitation, obj_in={"role_ids": ",".join(repeated)}
        )

    result = _accept(db_session, mail, username="new_member")
    assert _invitation(db_session, data["id"]).role_ids == ",".join(roles)
    grants = crud_user_role.get_by_user(db_session, user_id=UUID(result["user_id"]))
    assert sorted(str(grant.role_id) for grant in grants) == sorted(roles)
    receipts = crud_audit_log.get_by_account(
        db_session, account_id=admin.account_id, action="invitation_accepted"
    )
    assert len(receipts) == 1
    details = receipts[0].details
    assert details is not None
    assert details["role_ids"] == roles
    assert details["scope_digest"] == data["scope_digest"]


@pytest.mark.parametrize("reviewed", [False, True])
@pytest.mark.parametrize("fail_after_grant", [False, True])
def test_provider_assignment_cannot_publish_partial_membership(
    client: TestClient,
    db_session: Session,
    admin: models.User,
    mail: MagicMock,
    reviewed: bool,
    fail_after_grant: bool,
) -> None:
    """The role CRUD may commit its assignment without publishing an incomplete invite."""

    class RoleProvider(FlushOnlyOverlay):
        def apply_invitation_roles(
            self, db: Session, user: models.User, invitation: models.UserInvitation
        ) -> None:
            """Use the committing role assignment path used by role providers."""
            assert invitation.role_ids
            crud_user_role.assign_role(
                db, user_id=user.id, role_id=UUID(invitation.role_ids)
            )

    if reviewed:
        data = _exact(client, db_session, admin)
    else:
        response = client.post(
            API,
            json={
                "email": EMAIL,
                "role_ids": [str(_role(db_session, admin.account_id).id)],
                "team_ids": [str(_team(db_session, admin.account_id).id)],
            },
        )
        assert response.status_code == 201
        data = response.json()
    public = client.get(f"{API}/public/{mail.call_args.kwargs['token']}").json()
    assert public["tool_set_name"] == data["tool_set_name"]
    assert public["workflow_name"] == data["workflow_name"]
    with (
        patch.object(multiuser, "access_control", return_value=RoleProvider()),
        patch.object(db_session, "commit", wraps=db_session.commit) as commit,
    ):
        if fail_after_grant:
            with patch.object(crud_team, "add_member_flush", side_effect=_boom):
                with pytest.raises(RuntimeError):
                    _accept(db_session, mail, username="new_member")
            commit.assert_not_called()
            assert crud_user.get_by_username(db_session, username="new_member") is None
            assert _invitation(db_session, data["id"]).status == "pending"
            assert not crud_audit_log.get_by_account(
                db_session, account_id=admin.account_id, action="invitation_accepted"
            )
        result = _accept(db_session, mail, username="new_member")
        commit.assert_called_once_with()
        user_id = UUID(result["user_id"])
        roles = crud_user_role.get_by_user(db_session, user_id=user_id)
        assert [str(grant.role_id) for grant in roles] == [data["role_ids"]]
        assert crud_team.get_membership(
            db_session, team_id=UUID(data["team_ids"]), user_id=user_id
        )
        assert _invitation(db_session, data["id"]).status == "accepted"
        receipts = crud_audit_log.get_by_account(
            db_session, account_id=admin.account_id, action="invitation_accepted"
        )
        assert len(receipts) == 1


def test_legacy_writer_cannot_accept_a_reviewed_set(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """An old writer setting only status and recipient cannot discard planned access."""
    from sqlalchemy.exc import IntegrityError

    data = _exact(client, db_session, admin)
    invitation = _invitation(db_session, data["id"])
    with pytest.raises(IntegrityError, match="ck_invitation_reviewed_acceptance"):
        with db_session.begin_nested():
            invitation.accepted_by = admin.id
            invitation.status = "accepted"
            db_session.flush()
    assert _invitation(db_session, data["id"]).status == "pending"


def test_expired_invitation_releases_set_before_background_sweep(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """An expired invite cannot claim a seat or block set removal."""
    from datetime import UTC, datetime, timedelta

    data = _exact(client, db_session, admin)
    invitation = _invitation(db_session, data["id"])
    invitation.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db_session.commit()
    with pytest.raises(HTTPException) as expired:
        _accept(db_session, mail)
    assert expired.value.status_code == 400
    assert client.delete(f"/api/v1/tool-sets/{data['tool_set_id']}").status_code == 204
    assert _invitation(db_session, data["id"]).status == "expired"


@pytest.mark.parametrize(
    ("tool", "amount", "allowed"),
    [("lookup", 1, True), ("refund", 13000, True), ("refund", 1, False)],
)
def test_first_member_call_matches_conditional_invite(
    client: TestClient,
    db_session: Session,
    admin: models.User,
    mail: MagicMock,
    tool: str,
    amount: int,
    allowed: bool,
) -> None:
    """Compare planned access to the accepted identity, runtime rule and revocation."""
    from preloop.models.crud import upstream_connections
    from preloop.services.effective_access import Invitee, preview_access
    from preloop.services.policy_evaluator import evaluate_policy
    from tests.api.test_effective_access import _server, _refund_rule

    db = db_session
    route = _server(db, admin.account_id, mode="per_member", auth="bearer")
    _refund_rule(db, admin.account_id, route)
    selected = tool_sets.save(
        db,
        admin.account_id,
        admin.id,
        None,
        name="Support",
        slug="support",
        description="",
        enabled=True,
        include_builtins=False,
        members={(route.id, tool)} if allowed else set(),
    )
    args = {"amount_minor": amount, "currency": "GBP"}
    planned = preview_access(
        db,
        account_id=admin.account_id,
        subject_kind="invitee",
        subject_id="new",
        tool_id=f"{route.id}/{tool}",
        arguments=args,
        invitee=Invitee(tool_set_id=selected.id),
    )
    issued = client.post(
        API, json={"email": "member@example.com", "tool_set_id": str(selected.id)}
    )
    assert issued.status_code == 201
    accepted = _accept(db, mail, username="new-member")
    uid = UUID(accepted["user_id"])
    grant = upstream_connections.owned(db, route, {"user_id": uid}, create=True)
    assert grant
    upstream_connections.write_token(route, grant, "synthetic-only")
    db.commit()
    surface = tool_sets.resolve(db, admin.account_id, None, None, user_id=uid)
    assert surface
    decision = surface.decision(route.id, tool)[0]
    if decision == "allow":
        decision = evaluate_policy(
            db,
            tool_name=f"pay_{tool}",
            tool_args=args,
            account_id=admin.account_id,
            user_id=uid,
            server_name=route.name,
            tool_source="mcp",
            mcp_server_id=route.id,
            upstream_name=tool,
            subject_context={"managed_agent_id": None},
            record=False,
        ).action
    outcome = {
        "allow": "allowed",
        "require_approval": "approval_required",
        "deny": "blocked",
    }[decision]
    actual = preview_access(
        db,
        account_id=admin.account_id,
        subject_kind="member",
        subject_id=str(uid),
        tool_id=f"{route.id}/{tool}",
        arguments=args,
    )
    assert actual.outcome == outcome == planned.if_signed_in
    person = client.get(f"/api/v1/person-access/{uid}")
    assert person.status_code == 200 and "synthetic-only" not in person.text
    assert person.json()["servers"][0]["state"] == "connected"
    assert (
        client.get("/api/v1/me/effective-access").json()["servers"][0]["state"]
        == "disconnected"
    )
    change = {"kind": "users", "subject_id": str(uid), "action": "revoke"}
    revision = client.post("/api/v1/access-bindings/preview", json=change).json()[
        "revision"
    ]
    assert (
        client.put(
            "/api/v1/access-bindings", json={**change, "revision": revision}
        ).status_code
        == 200
    )
    revoked = tool_sets.resolve(db, admin.account_id, None, None, user_id=uid)
    assert (
        revoked
        and not revoked.allows(route.id, tool)
        and not revoked.allows(None, "read")
    )


def test_handoff_binds_returned_invitation_once_across_interruption(
    client: TestClient, db_session: Session, admin: models.User, mail: MagicMock
) -> None:
    """The confirmed invitation alone moves the step, with no second email."""
    base = "/api/v1/console"
    assert client.put(f"{base}/outcomes", json={"choices": ["team"]}).is_success
    step_url = f"{base}/plan/steps/agents"

    def agents() -> dict[str, Any]:
        steps = client.get(f"{base}/plan").json()["team"]["steps"]
        return next(s for s in steps if s["key"] == "agents")

    revision = agents()["revision"]
    rejected = client.post(API, json={"email": admin.email, "no_tools": True})
    assert rejected.status_code == 400
    assert agents()["invitation"] is None
    mail.assert_not_called()
    issued = _exact(client, db_session, admin, agents_step=True)
    assert agents()["invitation"] is None
    binding = {
        "action": "hand_off",
        "revision": revision,
        "invitation_id": issued["id"],
    }
    for _ in range(2):
        assert client.patch(step_url, json=binding).status_code == 200
    mail.assert_called_once()
    assert agents()["invitation"]["id"] == issued["id"]
    assert agents()["owner"]["id"] == str(admin.id)
    result = _accept(db_session, mail, username="new-member")
    assert agents()["invitation"] is None
    assert agents()["owner"]["id"] == str(result["user_id"])
    assert agents()["revision"] == revision + 2
    assert client.patch(step_url, json=binding).status_code == 409
    mail.assert_called_once()
