"""Reviewed invitation fingerprints at the last gate before a seat is written."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import event
from sqlalchemy.orm import Session

from preloop.api.endpoints import agent_review, invitations
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_mcp_server,
    crud_permission,
    crud_role,
    crud_team,
    crud_team_role,
    crud_user_invitation,
    tool_sets,
)
from preloop.models.crud.billing import billing
from preloop.schemas.invitation import (
    InvitationAccept,
    InvitationCreate,
    InvitationJoin,
    InvitationSsoAccept,
)

EMAIL = "recipient@example.com"


def _selection(
    db: Session, account: UUID, set_id: UUID | None = None, **changes: Any
) -> UUID:
    """Create or edit a team ceiling under the same ID."""
    return tool_sets.save(
        db,
        account,
        None,
        set_id,
        name="Limited",
        slug=changes.pop("slug", "limited"),
        description="",
        enabled=True,
        include_builtins=False,
        members=changes.pop("members", {(None, "read")}),
        **changes,
    ).id


def _plan(
    db: Session, inviter: models.User, roles: list[UUID], teams: list[UUID]
) -> dict[str, object]:
    """Run the actual planner after the overlay's assignment checks."""
    body = InvitationCreate(email=EMAIL, no_tools=True, role_ids=roles, team_ids=teams)
    with patch.object(tool_sets, "can_manage", return_value=True):
        return invitations._plan_exact_scope(db, inviter, body, roles, teams)


def _check_gates(db: Session, row: models.UserInvitation, *, stale: bool) -> None:
    """Exercise all handlers and retry Join, stopping before any membership."""
    person = models.Person(
        id=uuid4(),
        email=EMAIL,
        username="recipient",
        identity_status="active",
        email_verified_at=datetime.now(UTC),
    )
    source = models.User(account_id=uuid4(), person_id=person.id, user_source="sso")
    proof = row.token
    before = row.scope_digest
    if before is not None:
        digest = crud_user_invitation.current_digest(db, row)
        assert (digest != before) == stale

    def join() -> None:
        """Retry the signed-in handler with the same inbox proof."""
        invitations.join_with_existing_account(InvitationJoin(token=proof), source, db)

    with (
        patch.object(invitations, "membership_module") as membership,
        patch.object(invitations, "_sso_available", return_value=True),
        patch.object(invitations, "get_password_hash"),
        patch.object(invitations, "enforce_seat_available"),
        patch.object(
            billing, "accept_invitation_flush", side_effect=HTTPException(418)
        ) as write,
        patch.object(invitations, "apply_invitation_roles") as grant,
        patch.object(db, "commit") as commit,
    ):
        membership.return_value.link_invited_person.return_value = person
        for attempt in (
            lambda: invitations.accept_invitation(
                InvitationAccept(
                    token=proof,
                    username="recipient",
                    password="synthetic",
                    full_name=None,
                ),
                db,
            ),
            lambda: invitations.accept_sso_invitation(
                InvitationSsoAccept(token=proof), db
            ),
            join,
            join,
        ):
            with pytest.raises(HTTPException) as error:
                attempt()
            if stale:
                assert error.value.status_code == 409
                assert isinstance(error.value.detail, dict)
                assert error.value.detail["code"] == "invitation_scope_stale"
            else:
                assert error.value.status_code == 418
        assert write.call_count == (0 if stale else 4)
        grant.assert_not_called()
        commit.assert_not_called()
    assert row.scope_digest == before
    assert row.status == "pending" and row.accepted_by is None


def _pending(
    db: Session,
    user: models.User,
    roles: list[UUID],
    teams: list[UUID],
    *,
    classic: bool = False,
) -> models.UserInvitation:
    """Store a synthetic fixture without issuing or delivering an invitation."""
    plan = _plan(db, user, roles, teams) if not classic else {}
    return crud_user_invitation.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "invited_by": user.id,
            "email": EMAIL,
            "token": "synthetic-proof",
            "role_ids": ",".join(map(str, roles)),
            "team_ids": ",".join(map(str, teams)),
            **plan,
        },
    )


@pytest.fixture
def team(db_session: Session, test_user: models.User) -> models.Team:
    """Give the team a distinct tool ceiling."""
    account = test_user.account_id
    return crud_team.create(
        db_session,
        obj_in={
            "account_id": account,
            "name": "Group",
            "tool_set_id": _selection(db_session, account),
        },
    )


@pytest.mark.parametrize(
    "change",
    ["direct", "inherited", "remove", "inactive", "system", "deleted", "classic"],
)
def test_role_grants(
    db_session: Session, test_user: models.User, team: models.Team, change: str
) -> None:
    """The same role ID can confer different access at redemption."""
    db = db_session
    role = crud_role.create(
        db, obj_in={"account_id": test_user.account_id, "name": "Local"}
    )
    view = crud_permission.get_by_name(db, name="view_users")
    cost = crud_permission.get_by_name(db, name="view_cost")
    system = crud_role.get_by_name(db, name="viewer")
    assert view and cost and system
    crud_role.assign_permission(db, role_id=role.id, permission_id=view.id)
    if change == "inherited":
        crud_team_role.assign_role(db, team_id=team.id, role_id=role.id)
        direct = []
    else:
        direct = [system.id] if change == "system" else [role.id]
    row = _pending(db, test_user, direct, [team.id], classic=change == "classic")
    if change == "remove":
        assert crud_role.remove_permission(db, role_id=role.id, permission_id=view.id)
    elif change == "inactive":
        crud_permission.update(db, db_obj=view, obj_in={"is_active": False})
    elif change == "deleted":
        crud_role.delete(db, id=role.id)
    else:
        target = system if change == "system" else role
        crud_role.assign_permission(db, role_id=target.id, permission_id=cost.id)
    _check_gates(db, row, stale=change != "classic")


@pytest.mark.parametrize("change", ["add", "remove", "unchanged"])
def test_overlapping_grants(
    db_session: Session, test_user: models.User, team: models.Team, change: str
) -> None:
    """Bind the path of a grant even when the effective union is unchanged."""
    db = db_session
    system = crud_role.get_by_name(db, name="viewer")
    assert system
    local = crud_role.create(
        db, obj_in={"account_id": team.account_id, "name": "Local"}
    )
    if change != "add":
        crud_team_role.assign_role(db, team_id=team.id, role_id=system.id)
    row = _pending(db, test_user, [system.id, local.id], [team.id])
    if change != "add":
        assert crud_team_role.remove_role(db, team_id=team.id, role_id=system.id)
    if change != "remove":
        crud_team_role.assign_role(db, team_id=team.id, role_id=system.id)
    if change == "unchanged":
        crud_team.update(db, db_obj=team, obj_in={"name": "Renamed"})
        repeated = _plan(db, test_user, [local.id, system.id, local.id], [team.id])
        assert row.scope_digest == repeated["scope_digest"]
    _check_gates(db, row, stale=change != "unchanged")


@pytest.mark.parametrize("change", ["rebind", "approval", "rule", "preset", "members"])
def test_team_tools(
    db_session: Session, test_user: models.User, team: models.Team, change: str
) -> None:
    """Follow a team binding and edits made under the same tool set ID."""
    db = db_session
    account, ceiling = team.account_id, team.tool_set_id
    assert ceiling
    if change == "preset":
        _selection(db, account, ceiling, rules={(None, "read"): "allow"})
    row = _pending(db, test_user, [], [team.id])
    if change == "rebind":
        # Keep the original team cached when the other session changes it.
        assert team.tool_set_id == ceiling
        with Session(
            bind=db.connection(), join_transaction_mode="create_savepoint"
        ) as peer:
            copy = crud_team.get(peer, id=team.id)
            assert copy
            crud_team.update(peer, db_obj=copy, obj_in={"tool_set_id": None})
        assert team.tool_set_id == ceiling
        assert crud_user_invitation.current_digest(db, row) != row.scope_digest
        db.commit()
    elif change == "approval":
        _selection(db, account, ceiling, approve_changes=True)
    elif change == "rule":
        _selection(db, account, ceiling, rules={(None, "read"): "deny"})
    elif change == "members":
        _selection(db, account, ceiling, members=set())
    else:
        _selection(
            db,
            account,
            ceiling,
            rules={(None, "read"): "allow"},
            presets={(None, "read"): "code_no_delete"},
        )
    _check_gates(db, row, stale=True)


@pytest.mark.parametrize("reference", ["role", "set", "server"])
def test_foreign_team_references(
    db_session: Session, test_user: models.User, team: models.Team, reference: str
) -> None:
    """Refuse an invalid team at planning and redemption without filtering it away."""
    db = db_session
    if reference == "server":
        server = crud_mcp_server.create(
            db,
            obj_in={
                "account_id": team.account_id,
                "name": "Service",
                "tool_prefix": "svc",
                "url": "https://example.com",
            },
        )
        _selection(db, team.account_id, team.tool_set_id, members={(server.id, None)})
    row = _pending(db, test_user, [], [team.id])
    other = crud_account.create(db, obj_in={"organization_name": "Other"})
    if reference == "role":
        foreign = crud_role.create(db, obj_in={"account_id": other.id, "name": "Other"})
        crud_team_role.assign_role(db, team_id=team.id, role_id=foreign.id)
    elif reference == "server":
        crud_mcp_server.update(db, db_obj=server, obj_in={"account_id": other.id})
    else:
        crud_team.update(
            db, db_obj=team, obj_in={"tool_set_id": _selection(db, other.id)}
        )
    with pytest.raises(HTTPException) as unavailable:
        _plan(db, test_user, [], [team.id])
    assert unavailable.value.status_code == 404
    _check_gates(db, row, stale=True)


def test_pending_v1_requires_new_review(
    db_session: Session, test_user: models.User, team: models.Team
) -> None:
    """Even matching IDs cannot prove the grants in an earlier review."""
    db = db_session
    role = crud_role.get_by_name(db, name="viewer")
    assert role
    row = _pending(db, test_user, [role.id], [team.id])
    old = {
        "v": 1,
        "roles": [[str(role.id), True]],
        "teams": [[str(team.id), True, str(team.tool_set_id)]],
        "tool_set": {
            "id": str(row.tool_set_id),
            "present": True,
            "enabled": True,
            "include_builtins": False,
            "read_only": False,
            "members": [],
            "rules": [],
        },
        "workflow": None,
    }
    encoded = json.dumps(old, sort_keys=True, separators=(",", ":")).encode()
    crud_user_invitation.update(
        db, db_obj=row, obj_in={"scope_digest": hashlib.sha256(encoded).hexdigest()}
    )
    _check_gates(db, row, stale=True)


def test_scoped_references(db_session: Session, test_user: models.User) -> None:
    """A missing or foreign role cannot become a reviewed direct grant."""
    db = db_session
    other = crud_account.create(db, obj_in={"organization_name": "Other"})
    foreign = crud_role.create(db, obj_in={"account_id": other.id, "name": "Other"})
    unscoped = crud_role.create(
        db, obj_in={"name": "Unscoped", "is_system_role": False}
    )
    for role_id in (foreign.id, unscoped.id, uuid4()):
        with pytest.raises(HTTPException) as error:
            _plan(db, test_user, [role_id], [])
        assert error.value.status_code == 404


def test_agent_review_tracks_teams_in_batches(
    db_session: Session, test_user: models.User
) -> None:
    """Read-only reviews cover team grants without per-team queries or locks."""
    db = db_session
    account = test_user.account_id
    teams = []
    for i in range(5):
        ceiling = _selection(db, account, slug=f"limited-{i}")
        team = crud_team.create(
            db, obj_in={"name": str(i), "account_id": account, "tool_set_id": ceiling}
        )
        role = crud_role.create(db, obj_in={"name": str(i), "account_id": account})
        crud_team_role.assign_role(db, team_id=team.id, role_id=role.id)
        teams.append(str(team.id))

    def review(ids: list[str]) -> tuple[str, int]:
        """Count statements for a single proposed invitation."""
        statements: list[str] = []

        def record(*args: object) -> None:
            """Record only the SQL statement, omitting parameter values."""
            statements.append(str(args[2]))

        connection = db.connection()
        event.listen(connection, "before_cursor_execute", record)
        try:
            _, digest = agent_review._invitation(
                db, test_user, {"email": EMAIL, "team_ids": ids}
            )
        finally:
            event.remove(connection, "before_cursor_execute", record)
        assert not any("FOR UPDATE" in sql or "FOR SHARE" in sql for sql in statements)
        return digest, len(statements)

    assert test_user.account_id == account
    _, count = review(teams[:1])
    before, many = review(teams)
    assert count == many
    assert review(teams[::-1]) == (before, many)
    cost = crud_permission.get_by_name(db, name="view_cost")
    assert cost
    crud_role.assign_permission(db, role_id=role.id, permission_id=cost.id)
    assert review(teams)[0] != before
