"""People list: members and invitations in one cursor with separate counts."""

from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_role,
    crud_team,
    crud_user,
    crud_user_invitation,
    crud_user_role,
    people_directory,
)
from sqlalchemy.orm import Session

User = models.User


def _member(
    db: Session, account_id: UUID, name: str, *, active: bool = True
) -> models.User:
    slug = name.lower().replace(" ", ".")
    user = crud_user.create(
        db,
        obj_in={
            "account_id": account_id,
            "email": f"{slug}@example.com",
            "username": slug,
            "full_name": name,
            "is_active": active,
            "email_verified": True,
            "hashed_password": "x",
            "user_source": "local",
        },
    )
    db.flush()
    return user


def _invite(
    db: Session, owner: models.User, email: str, **extra: Any
) -> models.UserInvitation:
    invitation = crud_user_invitation.create(
        db,
        obj_in={
            "account_id": owner.account_id,
            "email": email,
            "invited_by": owner.id,
            **extra,
        },
    )
    db.flush()
    return invitation


def _get(client: TestClient, **params: Any) -> dict[str, Any]:
    response = client.get("/api/v1/people", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_members_and_invitations_share_one_sorted_list(
    client: TestClient, test_user: User, db_session: Session
) -> None:
    _member(db_session, test_user.account_id, "Jane Doe")
    _invite(db_session, test_user, "bob@example.com")
    db_session.commit()

    data = _get(client)

    assert [(i["kind"], i["email"]) for i in data["items"]] == [
        ("invitation", "bob@example.com"),
        ("member", "jane.doe@example.com"),
        ("member", "test@example.com"),
    ]
    assert data["items"][0]["key"].startswith("i:")
    assert data["items"][1]["key"].startswith("m:")
    assert data["counts"] == {
        "members": 2,
        "invitations": 1,
        "all_members": 2,
        "open_invitations": 1,
    }


def test_cursor_pages_without_gaps_or_repeats(
    client: TestClient, test_user: User, db_session: Session
) -> None:
    for i in range(5):
        _member(db_session, test_user.account_id, f"Person {i}")
        _invite(db_session, test_user, f"invitee{i}@example.com")
    db_session.commit()

    seen: list[str] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": 3}
        if cursor:
            params["cursor"] = cursor
        data = _get(client, **params)
        # Totals never depend on how many rows a page loaded.
        assert data["counts"]["members"] == 6
        assert data["counts"]["invitations"] == 5
        seen.extend(i["key"] for i in data["items"])
        cursor = data["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 11
    assert len(set(seen)) == 11


def test_pending_becoming_active_mid_scroll_keeps_the_cursor_valid(
    client: TestClient, test_user: User, db_session: Session
) -> None:
    invitation = _invite(db_session, test_user, "aaron@example.com")
    _invite(db_session, test_user, "zed@example.com")
    db_session.commit()
    first = _get(client, limit=1)
    assert first["items"][0]["email"] == "aaron@example.com"

    accepted = _member(db_session, test_user.account_id, "Aaron Example")
    crud_user_invitation.accept(
        db_session, invitation_id=invitation.id, user_id=accepted.id
    )
    db_session.commit()

    rest = _get(client, cursor=first["next_cursor"], limit=10)
    emails = [i["email"] for i in rest["items"]]
    assert "aaron@example.com" not in emails
    assert emails == ["test@example.com", "zed@example.com"]
    # The accepted invitation leaves the default list; the person row is there.
    keys = [i["key"] for i in _get(client)["items"]]
    assert f"i:{invitation.id}" not in keys
    assert f"m:{accepted.id}" in keys


def test_history_filter_keeps_accepted_rows_without_actions(
    client: TestClient, test_user: User, db_session: Session
) -> None:
    accepted = _member(db_session, test_user.account_id, "Jane Doe")
    invitation = _invite(db_session, test_user, "jane.doe@example.com")
    crud_user_invitation.accept(
        db_session, invitation_id=invitation.id, user_id=accepted.id
    )
    db_session.commit()

    data = _get(client, state="history")

    assert [i["state"] for i in data["items"]] == ["accepted"]
    assert data["items"][0]["accepted_user_id"] == str(accepted.id)
    assert data["counts"]["members"] == 0


def test_state_filters_split_pending_and_expired(
    client: TestClient, test_user: User, db_session: Session
) -> None:
    _invite(db_session, test_user, "live@example.com")
    _invite(
        db_session,
        test_user,
        "old@example.com",
        expires_at=datetime.now(timezone.utc) - timedelta(days=1),
    )
    _member(db_session, test_user.account_id, "Gone Person", active=False)
    db_session.commit()

    assert [i["email"] for i in _get(client, state="pending")["items"]] == [
        "live@example.com"
    ]
    expired = _get(client, state="expired")
    assert [(i["email"], i["state"]) for i in expired["items"]] == [
        ("old@example.com", "expired")
    ]
    inactive = _get(client, state="inactive")
    assert [i["state"] for i in inactive["items"]] == ["inactive"]
    assert inactive["counts"]["all_members"] == 2


def test_search_matches_names_and_email(
    client: TestClient, test_user: User, db_session: Session
) -> None:
    _member(db_session, test_user.account_id, "Jane Doe")
    _invite(db_session, test_user, "janet@example.com")
    _invite(db_session, test_user, "other@example.com")
    db_session.commit()

    data = _get(client, q="jane")

    assert sorted(i["email"] for i in data["items"]) == [
        "jane.doe@example.com",
        "janet@example.com",
    ]
    assert data["counts"]["members"] == 1
    assert data["counts"]["invitations"] == 1


def test_team_filter_and_planned_team_labels(
    client: TestClient, test_user: User, db_session: Session
) -> None:
    team = crud_team.create(
        db_session, obj_in={"account_id": test_user.account_id, "name": "Support"}
    )
    db_session.flush()
    jane = _member(db_session, test_user.account_id, "Jane Doe")
    db_session.add(models.TeamMembership(team_id=team.id, user_id=jane.id))
    _invite(db_session, test_user, "new@example.com", team_ids=str(team.id))
    _invite(db_session, test_user, "solo@example.com")
    db_session.commit()

    data = _get(client, team_id=str(team.id))

    assert sorted(i["email"] for i in data["items"]) == [
        "jane.doe@example.com",
        "new@example.com",
    ]
    assert all(
        i["teams"] == [{"id": str(team.id), "name": "Support"}] for i in data["items"]
    )


def test_other_accounts_never_appear(
    client: TestClient, test_user: User, db_session: Session
) -> None:
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Other", "is_active": True}
    )
    db_session.flush()
    stranger = _member(db_session, other.id, "Stranger Example")
    crud_user_invitation.create(
        db_session,
        obj_in={
            "account_id": other.id,
            "email": "elsewhere@example.com",
            "invited_by": stranger.id,
        },
    )
    db_session.commit()

    data = _get(client)

    assert [i["email"] for i in data["items"]] == ["test@example.com"]
    assert data["counts"]["invitations"] == 0


@pytest.mark.parametrize("cursor", ["nonsense", "W10", "WyJhIiwieDoxIl0"])
def test_bad_cursor_is_rejected(client: TestClient, cursor: str) -> None:
    response = client.get("/api/v1/people", params={"cursor": cursor})
    assert response.status_code == 422


def test_unknown_state_or_role_is_rejected(client: TestClient) -> None:
    assert client.get("/api/v1/people", params={"state": "x"}).status_code == 422
    assert client.get("/api/v1/people", params={"role": "boss"}).status_code == 422


def test_role_labels_follow_roles_and_workflow_duty(
    client: TestClient, test_user: User, db_session: Session
) -> None:
    def role(name: str) -> models.Role:
        found = crud_role.get_by_name(db_session, name=name)
        if found is not None:
            return found
        row = models.Role(
            account_id=test_user.account_id, name=name, is_system_role=False
        )
        db_session.add(row)
        db_session.flush()
        return row

    admin_role = role("admin")
    executor = role("executor")
    admin = _member(db_session, test_user.account_id, "Ada Admin")
    crud_user_role.create(
        db_session, obj_in={"user_id": admin.id, "role_id": admin_role.id}
    )
    approver = _member(db_session, test_user.account_id, "Avery Approver")
    crud_user_role.create(
        db_session, obj_in={"user_id": approver.id, "role_id": executor.id}
    )
    member = _member(db_session, test_user.account_id, "Morgan Member")
    crud_user_role.create(
        db_session, obj_in={"user_id": member.id, "role_id": executor.id}
    )
    db_session.add(
        models.ApprovalWorkflow(
            account_id=test_user.account_id,
            name="Support review",
            approval_type="standard",
            approver_user_ids=[approver.id],
        )
    )
    db_session.commit()

    with patch(
        "preloop.api.endpoints.users.multiuser.access_control", return_value=object()
    ):
        items = {i["email"]: i["role"] for i in _get(client)["items"]}
        approvers = _get(client, role="approver")

    assert items["ada.admin@example.com"]["label"] == "admin"
    assert items["test@example.com"] == {
        "label": "admin",
        "owner": True,
        "extra": [],
        "enforced": True,
    }
    assert items["avery.approver@example.com"]["label"] == "approver"
    assert items["morgan.member@example.com"]["label"] == "member"
    assert [i["email"] for i in approvers["items"]] == ["avery.approver@example.com"]


def test_without_role_controls_every_label_states_full_access(
    client: TestClient, test_user: User, db_session: Session
) -> None:
    _member(db_session, test_user.account_id, "Jane Doe")
    db_session.commit()

    with patch(
        "preloop.api.endpoints.users.multiuser.access_control", return_value=None
    ):
        roles = [i["role"] for i in _get(client)["items"]]

    assert all(r["label"] == "admin" and r["enforced"] is False for r in roles)


def test_role_label_lists_extra_grants_separately() -> None:
    label = people_directory.role_label(
        ["executor", "tracker_manager"], approver=False, role_controls=True
    )
    assert label == {
        "label": "member",
        "owner": False,
        "extra": ["tracker_manager"],
        "enforced": True,
    }


def test_descending_people_cursor(
    client: TestClient, test_user: User, db_session: Session
) -> None:
    """Reverse order traverses the same members and invitations exactly once."""
    for name in ("alpha", "omega", "zulu"):
        _invite(db_session, test_user, f"{name}@example.com")
    db_session.commit()
    ascending = _get(client)["items"]
    first = _get(client, descending=True, limit=2)
    rest = _get(client, descending=True, limit=2, cursor=first["next_cursor"])
    assert [r["key"] for r in first["items"] + rest["items"]] == [
        r["key"] for r in reversed(ascending)
    ]
