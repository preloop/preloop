"""Authenticated access summaries are scoped to one current membership."""

from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_account_sso_connection,
    crud_permission,
    crud_role,
    crud_team,
    crud_team_role,
    crud_user,
    crud_user_role,
    sso_group_grants,
)
from preloop.models.crud.base import CRUDBase
from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_access_token
from preloop.models.models.hierarchy import place_under
from tests.api.test_effective_access import _agent

URL = "/api/v1/auth/users/me/access"


def test_selected_grants_show_only_direct_children(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    parent = db_session.get(models.Account, test_user.account_id)
    assert parent is not None
    child = place_under(models.Account(organization_name="Selected child"), parent)
    unrelated = models.Account(organization_name="Unrelated account")
    db_session.add_all([child, unrelated])
    db_session.flush()
    grant = models.AccountAccessGrant(
        parent_account_id=parent.id,
        subject_type="user",
        subject_id=test_user.id,
        access_level="read",
        target_mode="selected",
    )
    db_session.add(grant)
    db_session.flush()
    db_session.execute(
        models.account_access_grant_target.insert(),
        [
            {"grant_id": grant.id, "subaccount_id": child.id},
            {"grant_id": grant.id, "subaccount_id": unrelated.id},
        ],
    )

    response = client.get(URL)
    assert response.status_code == 200
    assert response.json()["grants"] == [
        {"level": "read", "source": "Direct", "targets": ["Selected child"]}
    ]


def test_personal_access(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Show every source but never follow another user's role or caller."""
    monkeypatch.setattr(
        "preloop.utils.permissions.members_have_full_access", lambda: False
    )
    db = db_session
    account = crud_account.get(db, id=test_user.account_id)
    assert account
    reader = crud_user.create(
        db,
        obj_in=dict(
            username="reader",
            email="reader@example.com",
            account_id=account.id,
            is_active=True,
        ),
    )
    app.dependency_overrides[get_current_active_user] = lambda: reader
    role = crud_role.create(db, obj_in=dict(account_id=account.id, name="Reader"))
    permission = crud_permission.get_by_name(db, name="view_tools")
    assert permission
    crud_role.assign_permission(db, role_id=role.id, permission_id=permission.id)
    crud_user_role.assign_role(db, user_id=reader.id, role_id=role.id)
    team = crud_team.create(db, obj_in=dict(account_id=account.id, name="Operations"))
    crud_team.add_member(db, team_id=team.id, user_id=reader.id)
    crud_team_role.assign_role(db, team_id=team.id, role_id=role.id)
    crud_team.create(db, obj_in=dict(account_id=account.id, name="Private"))
    connection = crud_account_sso_connection.create_for_account(
        db, account_id=account.id, protocol="oidc", fields={"name": "Directory"}
    )
    sso_group_grants.reconcile_grants(
        db,
        account_id=account.id,
        connection_id=connection.id,
        membership_id=reader.id,
        source="scim",
        role_ids={role.id},
        team_ids={team.id},
    )
    grants = CRUDBase(models.AccountAccessGrant)
    for kind, subject, level in (
        ("team", team.id, "read"),
        ("user", reader.id, "operate"),
        ("user", test_user.id, "admin"),
    ):
        grants.create(
            db,
            obj_in=dict(
                parent_account_id=account.id,
                subject_type=kind,
                subject_id=subject,
                access_level=level,
                target_mode="all",
                reason="private",
            ),
        )
    own = _agent(db, account.id, reader.id)
    other = _agent(db, account.id, test_user.id)
    crud_oauth_mcp_access_token.create(
        db,
        account_id=account.id,
        user_id=reader.id,
        client_id="desktop",
        scopes=[],
        token=str(uuid4()),
    )

    def rules(tool: str) -> dict[str, object]:
        """Include non-rule fields that must stay private."""
        return {
            "tool_rules": {
                tool: [
                    {"action": "deny", "description": "private", "source": "builtin"},
                    {"action": "allow", "is_enabled": False},
                ]
            },
            "notes": "private",
        }

    crud_account.update(
        db,
        db_obj=account,
        obj_in={
            "meta_data": {
                "subject_governance": {
                    "members": {
                        str(reader.id): rules("search"),
                        str(test_user.id): rules("private"),
                    },
                    "managed_agents": {
                        str(own.id): rules("read"),
                        str(other.id): rules("private"),
                    },
                    "mcp_clients": {
                        f"{reader.id}:desktop": rules("list"),
                        f"{test_user.id}:desktop": rules("private"),
                    },
                }
            }
        },
    )
    response = client.get(
        URL, params={"user_id": str(test_user.id), "account_id": str(uuid4())}
    )
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    data = response.json()
    assert sorted((g["level"], g["source"]) for g in data["grants"]) == [
        ("operate", "Direct"),
        ("read", "Team · Operations"),
    ]
    assert data["teams"] == [{"name": "Operations", "sources": ["Direct", "SCIM"]}]
    assert data["roles"] == [
        {
            "name": "Reader",
            "system": False,
            "sources": ["Direct", "SCIM", "Team · Operations"],
        }
    ]
    assert [(p["name"], p["roles"]) for p in data["permissions"]] == [
        ("view_tools", ["Reader"])
    ]
    assert sorted(r["tool"] for r in data["rules"]) == ["list", "read", "search"]
    assert "private" not in response.text.lower()
    assert str(test_user.id) not in response.text
    app.dependency_overrides[get_current_active_user] = lambda: test_user
    owner = client.get(URL).json()
    assert any(
        p["name"] == "manage_users" and p["roles"] == ["owner"]
        for p in owner["permissions"]
    )
