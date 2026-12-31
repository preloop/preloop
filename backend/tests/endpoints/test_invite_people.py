"""Exercise the invitation handoff with the real storage and a test role overlay."""

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    console_preference,
    crud_account,
    crud_account_sso_connection,
    crud_account_verified_domain,
    crud_person,
    crud_role,
    crud_team,
    crud_user,
    crud_user_invitation,
    crud_user_role,
)
from preloop.plugins.base import get_plugin_manager
from preloop.services import multiuser

API = "/api/v1/invitations"
EMAIL = "invitee@example.com"


class TestAccessControl:
    """Stand in for the optional plugin at its two invitation hooks."""

    def validate_invitation_roles(
        self, db: Session, current_user: models.User, role_ids: list[UUID]
    ) -> list[UUID]:
        """Accept only the expected system role."""
        role = crud_role.get_by_name(db, name="executor")
        assert role and role_ids == [role.id]
        return role_ids

    def apply_invitation_roles(
        self, db: Session, user: models.User, invitation: models.UserInvitation
    ) -> None:
        """Grant the persisted role to the new membership."""
        assert user.account_id == invitation.account_id
        assert invitation.role_ids
        crud_user_role.assign_role(
            db, user_id=user.id, role_id=UUID(invitation.role_ids)
        )


@pytest.fixture
def delivery() -> Iterator[MagicMock]:
    """Capture only local mail and isolate optional services."""
    with (
        patch.object(multiuser, "access_control", return_value=TestAccessControl()),
        patch("preloop.api.endpoints.invitations.send_invitation_email") as send,
        patch(
            "preloop.services.account_setup_service.notify_admins_user_joined_organization"
        ),
    ):
        yield send


def _invite(client: TestClient, db: Session, delivery: MagicMock) -> str:
    """Send an invitation and obtain its token through mail alone."""
    role = crud_role.get_by_name(db, name="executor")
    assert role
    response = client.post(API, json={"email": EMAIL, "role_ids": [str(role.id)]})
    assert response.status_code == 201
    assert "token" not in response.json()
    assert response.json()["role_ids"] == str(role.id)
    return delivery.call_args.kwargs["token"]


def _configure_sso(db: Session, account_id: UUID) -> None:
    """Set up a verified destination domain with an enabled connection."""
    claim = crud_account_verified_domain.create_claim(
        db, account_id=account_id, domain="example.com", challenge_token=uuid4().hex
    )
    crud_account_verified_domain.record_check(db, claim=claim, verified=True)
    crud_account_sso_connection.create_for_account(
        db,
        account_id=account_id,
        protocol="oidc",
        fields={"name": "Example", "enabled": True},
    )


def test_invite_sso(
    client: TestClient, db_session: Session, test_user: models.User, delivery: MagicMock
) -> None:
    """SSO acceptance creates no credential or session and consumes the link once."""
    token = _invite(client, db_session, delivery)
    url = f"{API}/public/{token}"
    payload = {"token": token}
    _configure_sso(db_session, test_user.account_id)
    assert not client.get(url).json()["sso_available"]
    with patch.object(
        get_plugin_manager(),
        "get_enabled_features",
        return_value={"features": {"enterprise_sso": True}},
    ):
        assert client.get(url).json()["sso_available"]
        response = client.post(f"{API}/accept/sso", json=payload)
        assert response.status_code == 201
        assert "access_token" not in response.json()
        member = crud_user.get(db_session, id=UUID(response.json()["user_id"]))
        assert member and member.hashed_password is None
        assert member.user_source == "sso"
        frame = console_preference.get(db_session, member).frame
        assert frame and frame.new_console is True
        assert member.email == EMAIL
        assert [
            r.name for r in crud_user_role.get_user_roles(db_session, user_id=member.id)
        ] == ["executor"]
        assert client.post(f"{API}/accept/sso", json=payload).status_code == 400


def test_sso_requires_inviting_account_domain(
    client: TestClient, db_session: Session, delivery: MagicMock
) -> None:
    """Another tenant's SSO must never qualify an invitation."""
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Another account"}
    )
    _configure_sso(db_session, other.id)
    token = _invite(client, db_session, delivery)
    with patch.object(
        get_plugin_manager(),
        "get_enabled_features",
        return_value={"features": {"enterprise_sso": True}},
    ):
        assert not client.get(f"{API}/public/{token}").json()["sso_available"]
        response = client.post(f"{API}/accept/sso", json={"token": token})
        assert response.status_code == 400
        assert client.get(f"{API}/public/{token}").json()["is_valid"]


@pytest.mark.skipif(
    not os.getenv("PRELOOP_INVITE_VITE_URL"), reason="Requires local Vite"
)
@pytest.mark.parametrize("sso", [False, True])
def test_invite_people_browser(
    sso: bool,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    delivery: MagicMock,
) -> None:
    """Load real Lit and acceptance pages, bridge their requests to FastAPI.

    Run with PRELOOP_INVITE_VITE_URL pointing to the local frontend dev server.
    Only the role plugin, mail delivery and the signed-in shell are simulated.
    """
    from playwright.sync_api import Route, sync_playwright

    origin = os.environ["PRELOOP_INVITE_VITE_URL"].rstrip("/")
    assert urlsplit(origin).hostname in {"localhost", "127.0.0.1"}
    if sso:
        _configure_sso(db_session, test_user.account_id)
    role = crud_role.get_by_name(db_session, name="executor")
    assert role
    team = crud_team.create(
        db_session, obj_in={"account_id": test_user.account_id, "name": "Operations"}
    )
    grants = crud_role.get_permissions(db_session, role_id=role.id)
    directory = {
        "/api/v1/features": {
            "features": {"rbac": True, "user_management": True},
            "plugins": [],
        },
        "/api/v1/auth/users/me": {
            "id": str(test_user.id),
            "account_id": str(test_user.account_id),
            "permissions": ["view_users", "invite_users", "view_teams"],
        },
        "/api/v1/roles": {
            "roles": [
                {
                    "name": role.name,
                    "id": str(role.id),
                    "is_system_role": True,
                    "permissions": [p.name for p in grants],
                }
            ]
        },
    }

    def bridge(route: Route) -> None:
        """Pass requests to the test transaction, with no external network."""
        request = route.request
        url = urlsplit(request.url)
        if url.path in directory:
            route.fulfill(json=directory[url.path])
        else:
            result = client.request(
                request.method,
                url.path + "?" + url.query,
                content=request.post_data,
                headers={"content-type": "application/json"},
            )
            route.fulfill(
                status=result.status_code,
                body=result.content,
                content_type=result.headers["content-type"],
            )

    with (
        patch.object(
            get_plugin_manager(),
            "get_enabled_features",
            return_value={"features": {"enterprise_sso": sso}},
        ),
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.route("**/api/v1/**", bridge)
        page.route("**/invitations/accept?*", bridge)
        page.route(
            "**/api/v1/auth/sso/discover",
            lambda route: route.fulfill(
                json={"sso_url": "/api/v1/auth/sso/example/start"}
            ),
        )
        page.route(
            "**/api/v1/auth/sso/example/start",
            lambda route: route.fulfill(
                content_type="text/html", body="<h1>Identity provider</h1>"
            ),
        )
        page.route(
            "**/console/settings/users",
            lambda route: route.fulfill(
                content_type="text/html",
                body="""
            <link rel="stylesheet" href="/node_modules/@shoelace-style/shoelace/dist/themes/light.css">
            <link rel="stylesheet" href="/src/main.css">
            <user-management-view></user-management-view>
            <script type="module">
              localStorage.setItem('accessToken', 'synthetic');
              import('/src/views/authed/settings/user-management-view.ts');
            </script>""",
            ),
        )
        page.goto(origin + "/console/settings/users")
        page.get_by_role("button", name="Invite people").click()
        dialog = page.locator("preloop-invite-dialog")
        dialog.locator("textarea").fill(EMAIL)
        dialog.locator("sl-checkbox").filter(has_text="Member (Executor)").click()
        dialog.locator("sl-select").click()
        page.get_by_role("option", name="Operations").wait_for()
        page.keyboard.press("Enter")
        dialog.locator("sl-select sl-tag").wait_for(timeout=4000)
        dialog.locator("textarea").click()
        with page.expect_response("**/api/v1/invitations") as sent:
            dialog.get_by_role("button", name="Send invitations").click()
        assert sent.value.status == 201
        assert sent.value.json()["team_ids"] == str(team.id)
        token = delivery.call_args.kwargs["token"]
        page.evaluate("localStorage.clear()")
        page.goto(f"{origin}/invitations/accept?token={token}")
        if sso:
            with page.expect_response("**/api/v1/invitations/accept/sso") as accepted:
                page.locator("#accept-sso").click()
            page.get_by_text("Identity provider").wait_for()
        else:
            # Successful sign-in immediately replaces the invitation page.
            page.route(
                origin + "/console",
                lambda route: route.fulfill(content_type="text/html", body=""),
            )
            page.locator("#username").fill("new_member")
            password = uuid4().hex
            page.locator("#password").fill(password)
            page.locator("#password_confirm").fill(password)
            with page.expect_response("**/api/v1/invitations/accept") as accepted:
                page.locator("#accept-button").click()
            page.wait_for_url(origin + "/console")
        assert accepted.value.status == 201
        browser.close()

    member = crud_user.get_by_email(
        db_session, email=EMAIL, account_id=test_user.account_id
    )
    assert member and member.email == EMAIL
    frame = console_preference.get(db_session, member).frame
    assert frame and frame.new_console is True
    if not sso:
        assert member.username == "new_member" and member.hashed_password
    assert [
        r.id for r in crud_user_role.get_user_roles(db_session, user_id=member.id)
    ] == [role.id]
    assert [t.id for t in crud_team.get_user_teams(db_session, user_id=member.id)] == [
        team.id
    ]
    permissions = crud_role.get_effective_permissions(
        db_session, user_id=member.id, account_id=test_user.account_id
    )
    assert {"execute_tools", "decide_approvals"} <= set(permissions)
    assert not {
        "manage_tools",
        "manage_policies",
        "manage_account",
        "create_mcp_servers",
    } & set(permissions)


@pytest.mark.parametrize(
    ("gate", "detail"),
    [
        (
            "enforce_seat_available",
            {
                "code": "seat_limit_reached",
                "plan_id": "free",
                "upgrade_plan_id": "pro",
                "max_users": 1,
            },
        ),
        ("validate_invitation_roles", {"code": "upgrade_required", "feature": "rbac"}),
    ],
)
def test_invitation_plan_refusal(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    delivery: MagicMock,
    gate: str,
    detail: dict[str, object],
) -> None:
    """Both commercial gates identify the first plan that supports a teammate."""
    with patch(
        f"preloop.api.endpoints.invitations.{gate}",
        side_effect=HTTPException(402, detail),
    ):
        response = client.post(API, json={"email": EMAIL, "role_ids": [str(uuid4())]})
    assert response.status_code == 402
    body = response.json()["detail"]
    assert body["code"] == detail["code"]
    assert body["required_plan"] == "team"
    assert body.get("upgrade_plan_id", "team") == "team"
    assert body["message"] == "Inviting teammates needs the Team plan"
    assert not crud_user_invitation.get_by_email(
        db_session, account_id=str(test_user.account_id), email=EMAIL
    )
    delivery.assert_not_called()


@pytest.mark.parametrize("choice", [None, False, True])
def test_existing_person_join(
    choice: bool | None,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    delivery: MagicMock,
) -> None:
    """Only the invited verified identity may redeem a link without credentials."""
    if choice is not None:
        console_preference.update(
            db_session,
            test_user,
            revision=console_preference.get(db_session, test_user).revision,
            changes={"new_console": choice},
        )
    before = console_preference.get(db_session, test_user).revision
    other = crud_account.create(db_session, obj_in={"organization_name": "Example"})
    invitation = crud_user_invitation.create(
        db_session,
        obj_in={
            "account_id": other.id,
            "invited_by": test_user.id,
            "email": test_user.email,
        },
    )
    person = crud_person.resolve_for_membership(db_session, membership_id=test_user.id)
    assert person.email_verified_at
    url = f"{API}/accept/existing"
    payload = {"token": invitation.token}
    with patch("preloop.api.endpoints.invitations.membership_module") as overlay:
        assert client.get(f"{API}/public/{invitation.token}").json()["existing_account"]
        overlay.return_value.link_invited_person.return_value = None
        assert client.post(url, json=payload).status_code == 403
        overlay.return_value.link_invited_person.return_value = models.Person(
            id=uuid4()
        )
        assert client.post(url, json=payload).status_code == 403
        overlay.return_value.link_invited_person.return_value = person
        response = client.post(url, json=payload)
        assert response.status_code == 201
        assert response.json()["account_id"] == str(other.id)
        member = crud_user.get(db_session, id=UUID(response.json()["user_id"]))
        assert member and member.person_id == test_user.person_id
        assert console_preference.get(db_session, test_user).revision == before
        saved = console_preference.get(db_session, member).frame
        assert (saved.new_console if saved else None) is choice
        assert member.hashed_password is None
        assert member.account_id == other.id
        assert client.post(url, json=payload).status_code == 400


def test_invited_person_needs_a_login_membership(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Deleting the last membership leaves no way to sign in to accept."""
    original = crud_account.create(db_session, obj_in={"organization_name": "Example"})
    member = crud_user.create(
        db_session,
        obj_in={
            "account_id": original.id,
            "username": "former-member",
            "email": EMAIL,
            "email_verified": True,
            "is_active": True,
            "user_source": "local",
        },
    )
    invitation = crud_user_invitation.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "invited_by": test_user.id,
            "email": EMAIL,
        },
    )
    url = f"{API}/public/{invitation.token}"
    with patch("preloop.api.endpoints.invitations.membership_module"):
        assert client.get(url).json()["existing_account"]
        crud_user.hard_delete(db_session, user_id=member.id)
        assert crud_person.list_by_email(db_session, email=EMAIL)[0].email_verified_at
        assert not client.get(url).json()["existing_account"]


def test_invitation_proof_is_private(client: TestClient) -> None:
    """Redact paths and unknown request keys even on invalid Join requests."""
    from preloop.api.app import _diagnostic_path

    marker = "synthetic-private-input"
    assert _diagnostic_path(f"{API}/public/{marker}") == API + "/public/{token}"
    assert _diagnostic_path(API) == API
    response = client.post(f"{API}/accept/existing", json={marker: marker})
    assert response.status_code == 422
    assert marker not in response.text


def test_join_checks_identity_before_locked_scope(
    client: TestClient, test_user: models.User
) -> None:
    """Reject an unverified or different person and roll back stale exact access."""
    from preloop.api.endpoints import invitations
    from preloop.models.crud.billing import billing

    row = models.UserInvitation(
        id=uuid4(),
        account_id=uuid4(),
        email=test_user.email,
        status="pending",
        expires_at=datetime.now(UTC) + timedelta(days=1),
        scope_digest="a" * 64,
        tool_set_id=uuid4(),
    )
    person = models.Person(
        id=uuid4(),
        email=test_user.email,
        username="member",
        identity_status="active",
        email_verified_at=datetime.now(UTC),
    )
    path = f"{API}/accept/existing"
    payload = {"token": "synthetic-proof"}
    with (
        patch.object(crud_user_invitation, "get_by_token", return_value=row),
        patch.object(invitations, "membership_module") as membership,
        patch.object(invitations, "enforce_seat_available"),
        patch.object(crud_user_invitation, "lock", return_value=row) as lock,
        patch.object(crud_user_invitation, "current_digest", return_value="b" * 64),
        patch.object(billing, "lock_account"),
        patch.object(billing, "accept_invitation_flush") as write,
        patch.object(invitations, "apply_invitation_roles") as grant,
    ):
        membership.return_value.link_invited_person.return_value = person
        assert client.post(path, json=payload).status_code == 403
        person.id = test_user.person_id
        person.email_verified_at = None
        assert client.post(path, json=payload).status_code == 403
        lock.assert_not_called()
        person.email_verified_at = datetime.now(UTC)
        response = client.post(path, json=payload)
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "invitation_scope_stale"
        lock.assert_called_once()
        write.assert_not_called()
        grant.assert_not_called()


def test_join_rolls_back_the_whole_review_if_audit_fails() -> None:
    """Exercise all writes with inert doubles and fail before the only commit."""
    from preloop.api.endpoints import invitations
    from preloop.models.crud.billing import billing

    db = MagicMock(spec=Session)
    role, team = uuid4(), uuid4()
    person = models.Person(
        id=uuid4(),
        email=EMAIL,
        username="member",
        identity_status="active",
        email_verified_at=datetime.now(UTC),
    )
    source = models.User(id=uuid4(), person_id=person.id, user_source="sso")
    row = models.UserInvitation(
        id=uuid4(),
        account_id=uuid4(),
        invited_by=uuid4(),
        email=EMAIL,
        status="pending",
        expires_at=datetime.now(UTC) + timedelta(days=1),
        role_ids=f"{role},{role}",
        team_ids=str(team),
        scope_digest="a" * 64,
        tool_set_id=uuid4(),
        workflow_id=uuid4(),
    )
    member = models.User(id=uuid4(), account_id=row.account_id, person_id=person.id)
    with (
        patch.object(crud_user_invitation, "get_by_token", return_value=row),
        patch.object(invitations, "membership_module") as membership,
        patch.object(invitations, "enforce_seat_available"),
        patch.object(billing, "lock_account") as account_lock,
        patch.object(crud_user_invitation, "lock", return_value=row) as lock,
        patch.object(
            crud_user_invitation, "current_digest", return_value=row.scope_digest
        ),
        patch.object(crud_user_invitation, "update") as deduplicate,
        patch.object(billing, "accept_invitation_flush", return_value=member) as seat,
        patch.object(invitations, "apply_invitation_roles") as grant,
        patch.object(crud_team, "add_member_flush") as add,
        patch.object(crud_user_invitation, "add_workflow_approver") as approve,
        patch.object(
            invitations.crud_console_plan, "route_accepted_invitation"
        ) as plan,
        patch.object(
            invitations.crud_audit_log,
            "log_action",
            side_effect=RuntimeError("audit refused"),
        ) as audit,
    ):
        membership.return_value.link_invited_person.return_value = person
        with pytest.raises(RuntimeError, match="audit refused"):
            invitations._accept_invitation(
                db, "synthetic-proof", None, current_user=source
            )
        account_lock.assert_called_once_with(db, str(row.account_id))
        lock.assert_called_once_with(
            db, invitation_id=row.id, account_id=row.account_id
        )
        deduplicate.assert_called_once_with(
            db, db_obj=row, obj_in={"role_ids": str(role)}, commit=False
        )
        seat.assert_called_once()
        values = seat.call_args.args[2]
        assert values["person_id"] == person.id
        assert values["tool_set_id"] == row.tool_set_id
        assert values["hashed_password"] is None
        grant.assert_called_once_with(db, member, row)
        add.assert_called_once_with(
            db,
            team_id=team,
            user_id=member.id,
            account_id=row.account_id,
            role="member",
            added_by=row.invited_by,
        )
        approve.assert_called_once_with(
            db,
            workflow_id=row.workflow_id,
            account_id=row.account_id,
            user_id=member.id,
        )
        plan.assert_called_once_with(db, row, member)
        audit.assert_called_once()
        assert audit.call_args.kwargs["commit"] is False
        assert audit.call_args.kwargs["details"] == {
            "role_ids": [str(role)],
            "team_ids": [str(team)],
            "tool_set_id": str(row.tool_set_id),
            "workflow_id": str(row.workflow_id),
            "scope_digest": row.scope_digest,
        }
        db.rollback.assert_called_once_with()
        db.commit.assert_not_called()


def test_redemption_checks_the_locked_invitation(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    delivery: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Redemption must recheck the reservation even after approved issuance."""
    gate = MagicMock(return_value=None)
    monkeypatch.setitem(
        get_plugin_manager()._services, "multiuser_invitation_gate", gate
    )
    token = _invite(client, db_session, delivery)
    pending = crud_user_invitation.get_by_email(
        db_session, account_id=test_user.account_id, email=EMAIL
    )
    assert pending
    gate.reset_mock()
    gate.side_effect = HTTPException(402, "Review again")
    response = client.post(
        API + "/accept",
        json={"token": token, "username": "recipient", "password": "SecureP@ssw0rd123"},
    )
    assert response.status_code == 402
    gate.assert_called_once()
    assert gate.call_args.kwargs["invitation"].id == pending.id
    assert gate.call_args.kwargs["additional_seats"] == 0
    assert gate.call_args.kwargs["include_details"] is False


@pytest.mark.parametrize("restore", [False, True])
def test_reviewed_member_claim_skips_only_one_capacity_check(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    restore: bool,
) -> None:
    """Both direct routes consume one reviewed claim before committing."""
    from preloop.models.crud import capacity

    user = crud_user.create(
        db_session,
        obj_in={
            "username": "inactive",
            "email": "inactive@example.com",
            "account_id": test_user.account_id,
            "is_active": False,
            "hashed_password": "test",
            "user_source": "local",
        },
    )
    gate = MagicMock(return_value={"actor": str(test_user.id)})
    authorizer = MagicMock()
    monkeypatch.setitem(
        get_plugin_manager()._services, "multiuser_invitation_gate", gate
    )
    monkeypatch.setattr(capacity, "_authorizer", authorizer)
    with patch.object(multiuser, "sync_subscription_quantity"):
        if restore:
            response = client.patch(
                f"/api/v1/users/{user.id}",
                json={"is_active": True, "seat_confirmation": "approved"},
            )
        else:
            response = client.post(
                "/api/v1/users",
                json={
                    "email": EMAIL,
                    "username": "recipient",
                    "password": "SecureP@ssw0rd123",
                    "seat_confirmation": "approved",
                },
            )
    assert response.status_code == (200 if restore else 201), response.text
    gate.assert_called_once()
    assert gate.call_args.kwargs["inviter"].id == test_user.id
    assert gate.call_args.kwargs["seat_confirmation"] == "approved"
    assert gate.call_args.kwargs["membership_subject"] == (
        f"reactivate:{user.id}" if restore else f"create:{EMAIL}"
    )
    authorizer.assert_not_called()
    capacity.authorize_capacity(db_session, str(test_user.account_id), "users")
    authorizer.assert_called_once()
