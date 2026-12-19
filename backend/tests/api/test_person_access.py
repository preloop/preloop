"""Read-only checks for role attribution on the person access summary."""

from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.api.endpoints import access_requests
from preloop.models import crud, models
from preloop.models.crud import people_directory
from preloop.models.crud.identity_directory import identity_directory


def test_person_role_sources(db_session: Session) -> None:
    """Self can see verified sources without management or a team directory read."""
    db = db_session
    user = models.User(id=uuid4(), account_id=uuid4(), is_active=True)
    profile = models.Person(id=uuid4())
    viewer = models.Role(id=uuid4(), name="viewer", is_system_role=True)
    custom = models.Role(
        id=uuid4(), name="viewer", account_id=user.account_id, is_system_role=False
    )
    first, second, other = uuid4(), uuid4(), uuid4()
    teams = [
        {"id": str(other), "name": "Operations"},
        {"id": str(first), "name": "Support"},
        {"id": str(second), "name": "Triage"},
    ]
    direct = {"id": viewer.id, "name": viewer.name}
    inherited = [
        {**direct, "team_name": "Support"},
        {"id": custom.id, "name": custom.name, "team_name": "Operations"},
    ]
    with (
        patch.object(crud.crud_user, "get", return_value=user) as get,
        patch.object(crud.crud_person, "resolve_for_membership", return_value=profile),
        patch.object(
            access_requests.multiuser, "access_control", return_value=object()
        ) as controls,
        patch.object(
            identity_directory, "role_context", return_value=([direct], inherited)
        ) as context,
        patch.object(
            people_directory,
            "member_details",
            return_value={user.id: {"teams": teams, "approver": False}},
        ) as details,
        patch.object(
            crud.crud_team_role,
            "get_roles_for_teams",
            return_value={first: [viewer], second: [viewer], other: [custom]},
        ) as grants,
    ):
        result = access_requests.person(user.id, user, db)
        get.assert_called_once_with(db, id=user.id, account_id=str(user.account_id))
        context.assert_called_once_with(db, membership_id=user.id)
        details.assert_called_once_with(db, user.account_id, [user.id])
        assert result["self"] and not result["can_manage"]
        assert result["roles"] == ["viewer"]
        assert result["inherited"] == ["viewer", "viewer"]
        assert result["teams"] == teams
        assert result["inherited_role_sources"] == [
            {"name": "viewer", "team_ids": [str(first), str(second)]},
            {"name": "viewer", "team_ids": [str(other)]},
        ]
        grants.assert_called_once_with(
            db, account_id=user.account_id, team_ids=[other, first, second]
        )

        teams.append({"id": str(uuid4()), "name": "Support"})
        result = access_requests.person(user.id, user, db)
        assert result["inherited_role_sources"][0]["team_ids"] == []
        teams.pop()

        # A non-team grant, a withheld team and a stale or unrelated assignment
        # must all stay generic even if the same role name is visible elsewhere.
        foreign = models.Role(
            id=uuid4(), name="viewer", account_id=uuid4(), is_system_role=False
        )
        grants.return_value[first].append(foreign)
        grants.return_value[uuid4()] = [viewer]
        inherited[:] = [
            direct,
            {**direct, "team_name": "Hidden"},
            {**direct, "team_name": "Operations"},
            {"id": uuid4(), "name": "viewer", "team_name": "Support"},
            {"id": foreign.id, "name": "viewer", "team_name": "Support"},
            {"name": "viewer", "team_name": "Support"},
        ]
        result = access_requests.person(user.id, user, db)
        assert result["inherited_role_sources"] == [
            {"name": "viewer", "team_ids": []}
        ] * len(inherited)
        assert "Hidden" not in str(result)

        controls.return_value = None
        grants.reset_mock()
        result = access_requests.person(user.id, user, db)
        assert result["roles"] == ["Account default"]
        assert result["inherited"] == []
        assert "inherited_role_sources" not in result
        grants.assert_not_called()


def test_person_missing_team_assignment(db_session: Session) -> None:
    """A manager cannot attribute a stale source after its grant disappears."""
    user = models.User(id=uuid4(), account_id=uuid4())
    manager = models.User(id=uuid4(), account_id=user.account_id, is_superuser=True)
    inherited = [{"id": uuid4(), "name": "viewer", "team_name": "Support"}]
    teams = [{"id": str(uuid4()), "name": "Support"}]
    with (
        patch.object(
            access_requests, "user_holds_permission", return_value=True
        ) as can,
        patch.object(crud.crud_user, "get", return_value=user),
        patch.object(
            crud.crud_person, "resolve_for_membership", return_value=models.Person()
        ),
        patch.object(
            access_requests.multiuser, "access_control", return_value=object()
        ),
        patch.object(identity_directory, "role_context", return_value=([], inherited)),
        patch.object(
            people_directory,
            "member_details",
            return_value={user.id: {"teams": teams, "approver": False}},
        ),
    ):
        result = access_requests.person(user.id, manager, db_session)
        can.assert_called_once_with(db_session, manager, "view_users")
        assert result["can_manage"] and not result["self"]
        assert result["inherited_role_sources"] == [{"name": "viewer", "team_ids": []}]
        teams.clear()
        result = access_requests.person(user.id, manager, db_session)
        assert result["inherited_role_sources"] == [{"name": "viewer", "team_ids": []}]


def test_person_role_sources_respect_member_scope(db_session: Session) -> None:
    """An unauthorized or cross-account lookup stops before reading any roles."""
    viewer = models.User(id=uuid4(), account_id=uuid4())
    member = models.User(id=uuid4(), account_id=uuid4())
    with patch.object(identity_directory, "role_context") as context:
        with pytest.raises(HTTPException) as denied:
            access_requests.person(member.id, viewer, db_session)
        assert denied.value.status_code == 403
        with (
            patch.object(access_requests, "user_holds_permission", return_value=True),
            patch.object(access_requests.tool_sets, "can_manage", return_value=True),
            patch.object(crud.crud_user, "get", return_value=member),
            pytest.raises(HTTPException) as missing,
        ):
            access_requests.person(member.id, viewer, db_session)
        assert missing.value.status_code == 404
        context.assert_not_called()
