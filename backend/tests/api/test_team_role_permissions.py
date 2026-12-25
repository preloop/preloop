"""Permission checks resolve roles the same way (issues #983 and #993).

``has_permission`` and ``get_user_permissions`` (the OSS fallback in
``preloop.api.auth.permissions``) and ``user_holds_permission``
(``preloop.utils.permissions``) must agree on which roles a user holds in
their account, including roles granted through a team.

Roles only exist alongside the RBAC plugin: the core edition has no access
controls and grants every member everything. The role-resolution tests below
therefore install a plugin stand-in; ``test_core_member_holds_everything``
pins the core behaviour.
"""

import uuid

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.api.auth.permissions import get_user_permissions, has_permission
from preloop.models.crud import (
    crud_account,
    crud_permission,
    crud_role,
    crud_team,
    crud_team_role,
    crud_user,
    crud_user_role,
)
from preloop.models import models
from preloop.models.models.user import User
from preloop.utils import permissions
from preloop.utils.permissions import user_holds_permission

PERMISSION = "manage_kill_switch"


def _both(db: Session, user: User, permission: str = PERMISSION) -> tuple:
    return (
        has_permission(user, permission, db),
        user_holds_permission(db, user, permission),
    )


def _make_account(db: Session):
    return crud_account.create(
        db, obj_in={"organization_name": "Perm Org", "is_active": True}
    )


def _make_user(db: Session, account_id, *, is_active: bool = True) -> User:
    suffix = uuid.uuid4().hex[:10]
    user = crud_user.create(
        db,
        obj_in={
            "account_id": account_id,
            "email": f"perm{suffix}@example.com",
            "username": f"perm{suffix}",
            "full_name": "Perm User",
            "is_active": is_active,
            "email_verified": True,
            "hashed_password": "x",
            "user_source": "local",
        },
    )
    db.flush()
    return user


def _make_role(db: Session, account_id, *, name: str, permission: str | None):
    role = crud_role.create(
        db,
        obj_in={"name": name, "account_id": account_id, "is_system_role": False},
    )
    if permission is not None:
        perm = crud_permission.get_by_name(db, name=permission)
        assert perm is not None, f"seeded permission {permission} missing"
        crud_role.assign_permission(db, role_id=role.id, permission_id=perm.id)
    return role


def _make_team_with_role(db: Session, account_id, role, *, name: str = "responders"):
    team = crud_team.create(db, obj_in={"name": name, "account_id": account_id})
    crud_team_role.assign_role(db, team_id=team.id, role_id=role.id)
    return team


@pytest.fixture(autouse=True)
def rbac_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    """Install an RBAC plugin stand-in so role resolution is what is checked."""
    monkeypatch.setattr(
        permissions, "_plugin_require_permission", lambda name: lambda func: func
    )


@pytest.fixture
def roleless_user(db_session: Session) -> User:
    """A user in a fresh account with no roles and no teams."""
    account = _make_account(db_session)
    return _make_user(db_session, account.id)


def test_user_without_roles_holds_nothing(db_session, roleless_user):
    assert _both(db_session, roleless_user) == (False, False)


def test_core_member_holds_everything(db_session, roleless_user, monkeypatch):
    """Without the RBAC plugin a roleless member holds every permission."""
    monkeypatch.setattr(permissions, "_plugin_require_permission", None)
    assert permissions.members_have_full_access()
    assert user_holds_permission(db_session, roleless_user, PERMISSION)
    assert user_holds_permission(db_session, roleless_user, "manage_billing")
    names = set(permissions.user_permission_names(db_session, roleless_user))
    assert {PERMISSION, "manage_billing"} <= names


def test_team_role_is_the_only_path_both_checks_grant(db_session, roleless_user):
    role = _make_role(
        db_session, roleless_user.account_id, name="responder", permission=PERMISSION
    )
    team = _make_team_with_role(db_session, roleless_user.account_id, role)
    crud_team.add_member(db_session, team_id=team.id, user_id=roleless_user.id)

    assert crud_user_role.get_by_user(db_session, user_id=roleless_user.id) == []
    assert _both(db_session, roleless_user) == (True, True)
    # A permission the team role does not carry is still denied.
    assert _both(db_session, roleless_user, "manage_billing") == (False, False)


def test_removing_team_membership_revokes_on_next_check(db_session, roleless_user):
    role = _make_role(
        db_session, roleless_user.account_id, name="responder", permission=PERMISSION
    )
    team = _make_team_with_role(db_session, roleless_user.account_id, role)
    crud_team.add_member(db_session, team_id=team.id, user_id=roleless_user.id)
    assert _both(db_session, roleless_user) == (True, True)

    assert crud_team.remove_member(
        db_session, team_id=team.id, user_id=roleless_user.id
    )
    assert _both(db_session, roleless_user) == (False, False)


def test_direct_custom_role_grants_in_both_checks(db_session, roleless_user):
    role = _make_role(
        db_session, roleless_user.account_id, name="direct", permission=PERMISSION
    )
    crud_user_role.assign_role(db_session, user_id=roleless_user.id, role_id=role.id)

    assert _both(db_session, roleless_user) == (True, True)
    assert _both(db_session, roleless_user, "manage_billing") == (False, False)


def test_system_owner_role_grants_everything_through_a_team(db_session, roleless_user):
    owner = crud_role.get_by_name(db_session, name="owner")
    assert owner is not None and owner.is_system_role
    _team = _make_team_with_role(db_session, roleless_user.account_id, owner)
    crud_team.add_member(db_session, team_id=_team.id, user_id=roleless_user.id)

    assert _both(db_session, roleless_user, "manage_billing") == (True, True)


def test_custom_role_named_owner_is_not_all_powerful(db_session, roleless_user):
    fake_owner = _make_role(
        db_session, roleless_user.account_id, name="owner", permission=None
    )
    crud_user_role.assign_role(
        db_session, user_id=roleless_user.id, role_id=fake_owner.id
    )

    assert _both(db_session, roleless_user, "manage_billing") == (False, False)


def test_team_in_another_account_grants_nothing(db_session, roleless_user):
    other = _make_account(db_session)
    role = _make_role(db_session, other.id, name="responder", permission=PERMISSION)
    team = _make_team_with_role(db_session, other.id, role)
    crud_team.add_member(db_session, team_id=team.id, user_id=roleless_user.id)

    assert _both(db_session, roleless_user) == (False, False)


def test_inactive_user_fails_has_permission(db_session):
    account = _make_account(db_session)
    user = _make_user(db_session, account.id, is_active=False)
    role = _make_role(db_session, account.id, name="responder", permission=PERMISSION)
    team = _make_team_with_role(db_session, account.id, role)
    crud_team.add_member(db_session, team_id=team.id, user_id=user.id)

    assert has_permission(user, PERMISSION, db_session) is False


def test_has_permission_resolves_in_one_query(db_session, roleless_user):
    """The fallback runs per decorated request, so it stays a single query."""
    role = _make_role(
        db_session, roleless_user.account_id, name="responder", permission=PERMISSION
    )
    for index in range(3):
        team = _make_team_with_role(
            db_session, roleless_user.account_id, role, name=f"team{index}"
        )
        crud_team.add_member(db_session, team_id=team.id, user_id=roleless_user.id)
    db_session.flush()
    # Load attributes up front so lazy refreshes are not counted.
    _ = (roleless_user.id, roleless_user.account_id, roleless_user.is_active)

    statements: list[str] = []
    bind = db_session.get_bind()

    def _count(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(bind, "before_cursor_execute", _count)
    try:
        granted = has_permission(roleless_user, "manage_billing", db_session)
    finally:
        event.remove(bind, "before_cursor_execute", _count)

    assert granted is False
    assert len(statements) == 1, statements


def test_get_user_permissions_returns_team_only_grant(db_session, roleless_user):
    """A permission that exists only through a team is part of the listing."""
    role = _make_role(
        db_session, roleless_user.account_id, name="responder", permission=PERMISSION
    )
    team = _make_team_with_role(db_session, roleless_user.account_id, role)
    crud_team.add_member(db_session, team_id=team.id, user_id=roleless_user.id)

    assert crud_user_role.get_by_user(db_session, user_id=roleless_user.id) == []
    names = set(get_user_permissions(roleless_user, db_session))
    assert PERMISSION in names
    assert "manage_billing" not in names


def test_get_user_permissions_direct_custom_role_does_not_raise(
    db_session, roleless_user
):
    """A direct custom role is read through role_permissions, not role.permissions."""
    role = _make_role(
        db_session, roleless_user.account_id, name="direct", permission=PERMISSION
    )
    crud_user_role.assign_role(db_session, user_id=roleless_user.id, role_id=role.id)

    assert set(get_user_permissions(roleless_user, db_session)) == {PERMISSION}


def test_reading_what_a_role_allows_does_not_ask_per_permission(
    db_session, roleless_user
):
    """Permission checks walk the grants of a role, on every request."""
    rows = crud_permission.get_multi(db_session, limit=30)
    granted = [(row.id, row.name) for row in rows]
    assert len(granted) == 30

    def statements(count: int) -> int:
        role = _make_role(
            db_session,
            roleless_user.account_id,
            name=f"holds-{count}",
            permission=None,
        )
        for permission_id, _ in granted[:count]:
            db_session.add(
                models.RolePermission(role_id=role.id, permission_id=permission_id)
            )
        db_session.flush()
        db_session.expire_all()
        seen: list[str] = []

        def capture(_: object, __: object, sql: str, *rest: object) -> None:
            seen.append(sql)

        connection = db_session.connection()
        event.listen(connection, "before_cursor_execute", capture)
        try:
            names = {grant.permission.name for grant in role.role_permissions}
        finally:
            event.remove(connection, "before_cursor_execute", capture)
        assert names == {name for _, name in granted[:count]}
        return len(seen)

    assert statements(30) == statements(2)


def test_get_user_permissions_unions_direct_and_team_roles(db_session, roleless_user):
    direct = _make_role(
        db_session, roleless_user.account_id, name="direct", permission=PERMISSION
    )
    billing = _make_role(
        db_session,
        roleless_user.account_id,
        name="billing",
        permission="manage_billing",
    )
    crud_user_role.assign_role(db_session, user_id=roleless_user.id, role_id=direct.id)
    team = _make_team_with_role(db_session, roleless_user.account_id, billing)
    crud_team.add_member(db_session, team_id=team.id, user_id=roleless_user.id)

    assert set(get_user_permissions(roleless_user, db_session)) == {
        PERMISSION,
        "manage_billing",
    }


def test_get_user_permissions_ignores_team_in_another_account(
    db_session, roleless_user
):
    other = _make_account(db_session)
    role = _make_role(db_session, other.id, name="responder", permission=PERMISSION)
    team = _make_team_with_role(db_session, other.id, role)
    crud_team.add_member(db_session, team_id=team.id, user_id=roleless_user.id)

    assert get_user_permissions(roleless_user, db_session) == []


def test_get_user_permissions_inactive_user_is_empty(db_session):
    account = _make_account(db_session)
    user = _make_user(db_session, account.id, is_active=False)
    role = _make_role(db_session, account.id, name="direct", permission=PERMISSION)
    crud_user_role.assign_role(db_session, user_id=user.id, role_id=role.id)

    assert get_user_permissions(user, db_session) == []


def test_get_user_permissions_system_owner_via_team_lists_permissions(
    db_session, roleless_user
):
    owner = crud_role.get_by_name(db_session, name="owner")
    assert owner is not None and owner.is_system_role
    team = _make_team_with_role(db_session, roleless_user.account_id, owner)
    crud_team.add_member(db_session, team_id=team.id, user_id=roleless_user.id)

    names = set(get_user_permissions(roleless_user, db_session))
    assert "manage_billing" in names
    assert "close_account" in names


def test_get_user_permissions_custom_role_named_owner_is_not_all_powerful(
    db_session, roleless_user
):
    fake_owner = _make_role(
        db_session, roleless_user.account_id, name="owner", permission=None
    )
    crud_user_role.assign_role(
        db_session, user_id=roleless_user.id, role_id=fake_owner.id
    )

    assert get_user_permissions(roleless_user, db_session) == []


def test_unowned_custom_role_cannot_grant_access(
    db_session: Session, roleless_user: User
) -> None:
    """Only real system roles may grant access without an account."""
    role = _make_role(db_session, None, name="unscoped", permission=PERMISSION)
    crud_user_role.assign_role(db_session, user_id=roleless_user.id, role_id=role.id)
    assert _both(db_session, roleless_user) == (False, False)
