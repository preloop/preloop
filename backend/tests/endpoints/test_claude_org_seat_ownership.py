"""Seat ownership and invitation decisions through the Claude organization API."""

from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_user
from tests.endpoints.claude_org_device_support import (  # noqa: F401
    API,
    _claim,
    _claim_body,
    _ref,
    account_admin,
    org,
)
from tests.endpoints.test_claude_org_plugin_reports import REPORT, _ext, _report


def test_seats_link_claimed_reports_and_invite_on_verification(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    org: dict[str, Any],  # noqa: F811 (fixture)
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Matching and joining members own inventory without verifying their claim."""
    path = f"{API}/{org['id']}"
    settings = client.get(API).json()[0]
    assert settings["auto_invite"] is False
    assert settings["invite_claimed"] is False
    settings = client.patch(
        path, json={"auto_invite": True, "allowed_email_domains": ["example.com"]}
    )
    assert settings.status_code == 200
    delivered = []
    monkeypatch.setattr(
        "preloop.api.endpoints.invitations.send_invitation_email",
        lambda **kw: delivered.append(kw["user_email"]) or True,
    )
    for index, email in enumerate(("TEST@example.com", "new@example.com")):
        body = _claim_body(
            org["id"], seat_email=email, plugin_device_ref=_ref(str(index))
        )
        claim = _claim(client, org["key"], body).json()
        response = client.post(
            REPORT,
            headers={"Authorization": f"Bearer {claim['token']}"},
            json=_report([_ext("skill", "example")]),
        )
        assert response.status_code == 200
    seats = {row["email"]: row for row in client.get(path + "/seats").json()}
    assert client.get(path + "/seats?count_only=true").json() == {
        "matched": 2,
        "total": 2,
    }
    assert all("id" not in row for row in seats.values())
    (first,) = client.get(path + "/seats?limit=1").json()
    (second,) = client.get(
        path + "/seats", params={"limit": 1, "cursor": first["id"]}
    ).json()
    assert {first["email"], second["email"]} == set(seats)
    assert first["id"] != second["id"]
    assert client.get(path + "/seats", params={"cursor": "0" * 64}).json() == []
    assert seats["test@example.com"]["linked_user_id"] == str(test_user.id)
    assert seats["test@example.com"]["identity_state"] == "claimed"
    assert seats["new@example.com"]["linked_user_id"] is None
    assert delivered == []
    assert client.post(f"{path}/devices/{claim['device_id']}/verify").is_success
    assert delivered == ["new@example.com"]
    assert client.post(f"{path}/devices/{claim['device_id']}/verify").is_success
    assert delivered == ["new@example.com"]
    invitation = db_session.scalars(select(models.UserInvitation)).one()
    accepted = client.post(
        "/api/v1/invitations/accept",
        json={
            "token": invitation.token,
            "username": "newmember",
            "password": "test-password1",
        },
    )
    assert accepted.is_success
    member = accepted.json()["user_id"]
    seat = next(
        row
        for row in client.get(path + "/seats").json()
        if row["email"] == invitation.email
    )
    assert seat["linked_user_id"] == member
    assert seat["identity_state"] == "verified"
    for owner in (str(test_user.id), member):
        inventory = client.get(
            "/api/v1/agents/discovery-extensions", params={"person_id": owner}
        )
        assert inventory.is_success
        assert len(inventory.json()["items"]) == 1
    agents = db_session.scalars(select(models.ManagedAgent)).all()
    assert {str(row.owner_user_id) for row in agents} == {str(test_user.id), member}
    reports = db_session.scalars(select(models.DiscoveryObservation)).all()
    assert {str(row.owner_user_id) for row in reports} == {str(test_user.id), member}


def test_invitation_guards_and_revoke(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    org: dict[str, Any],  # noqa: F811 (fixture)
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verified domains override fallback, and revocation survives later sightings."""
    from preloop.models.crud import crud_account_verified_domain
    from preloop.services import claude_seat_invitations

    monkeypatch.setattr(claude_seat_invitations, "INVITATIONS_PER_HOUR", 1)
    sent: list[str] = []
    monkeypatch.setattr(
        "preloop.api.endpoints.invitations.send_invitation_email",
        lambda **kw: sent.append(kw["user_email"]) or True,
    )
    path = f"{API}/{org['id']}"
    invites = path + "/seat-invitations"
    assert client.patch(
        path, json={"auto_invite": True, "invite_claimed": True}
    ).is_success
    body = _claim_body(org["id"], seat_email="SEAT@example.org")
    assert _claim(client, org["key"], body).is_success
    assert sent == []
    assert client.patch(
        path, json={"seat_invitation_domains": ["example.org"]}
    ).is_success
    claim = crud_account_verified_domain.create_claim(
        db_session,
        account_id=test_user.account_id,
        domain="example.com",
        challenge_token="example",
    )
    crud_account_verified_domain.record_check(db_session, claim=claim, verified=True)
    db_session.commit()
    with patch.object(claude_seat_invitations.billing, "lock_account") as lock:
        assert (
            client.post(invites, json={"email": "seat@example.org"}).status_code == 403
        )
        lock.assert_not_called()
    assert (
        client.post(invites, json={"email": "unknown@example.com"}).status_code == 404
    )
    body = _claim_body(
        org["id"], seat_email="SEAT@example.com", plugin_device_ref=_ref("second")
    )
    assert _claim(client, org["key"], body).is_success
    assert sent == ["seat@example.com"]
    pending = client.get(invites).json()
    assert len(pending) == 1 and set(pending[0]) == {"id", "email"}
    assert client.delete("/api/v1/invitations/" + pending[0]["id"]).status_code == 204
    assert _claim(client, org["key"], body).is_success
    assert client.get(invites).json() == []
    assert client.post(invites, json={"email": "seat@example.com"}).status_code == 409
    body = _claim_body(
        org["id"], seat_email="next@example.com", plugin_device_ref=_ref("third")
    )
    assert _claim(client, org["key"], body).is_success
    with patch.object(claude_seat_invitations.billing, "lock_account") as lock:
        assert (
            client.post(invites, json={"email": "next@example.com"}).status_code == 429
        )
        lock.assert_not_called()
    assert sent == ["seat@example.com"]
    events = db_session.scalars(
        select(models.AuditLog).where(
            models.AuditLog.action == "claude_org_seat_invited"
        )
    ).all()
    assert len(events) == 1 and events[0].resource_id == pending[0]["id"]


def test_manual_invitation_validates_claim_and_role(
    client: TestClient,
    org: dict[str, Any],  # noqa: F811 (fixture)
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Manual invitations need an observed identity and a grantable role."""
    from uuid import uuid4

    from preloop.services.claude_seat_invitations import INVITATIONS_PER_HOUR

    path = f"{API}/{org['id']}"
    assert (
        client.patch(path, json={"seat_invitation_role_id": str(uuid4())}).status_code
        == 402
    )
    assert client.patch(
        path, json={"seat_invitation_domains": ["example.com"]}
    ).is_success
    assert _claim(client, org["key"], _claim_body(org["id"])).is_success
    request = {"email": "jane@example.com"}
    assert client.post(path + "/seat-invitations", json=request).status_code == 409
    assert client.patch(path, json={"invite_claimed": True}).is_success
    # Another invitation consumes the last slot while waiting for the account lock.
    with patch(
        "preloop.models.crud.claude_org_seat.invitations_since",
        side_effect=[INVITATIONS_PER_HOUR - 1, INVITATIONS_PER_HOUR],
    ):
        assert client.post(path + "/seat-invitations", json=request).status_code == 429
    assert client.get(path + "/seat-invitations").json() == []
    monkeypatch.setattr(
        "preloop.api.endpoints.invitations.send_invitation_email", lambda **kw: False
    )
    response = client.post(path + "/seat-invitations", json=request)
    assert response.is_success and response.json()["email_sent"] is False
    assert len(client.get(path + "/seat-invitations").json()) == 1


def test_reassigned_seat_follows_reactivated_member(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    org: dict[str, Any],  # noqa: F811
) -> None:
    """Reactivating the new holder of an address transfers existing seat inventory."""
    email = test_user.email
    claim = _claim(client, org["key"], _claim_body(org["id"], seat_email=email)).json()
    assert client.post(
        REPORT,
        headers={"Authorization": f"Bearer {claim['token']}"},
        json=_report([_ext("skill", "example")]),
    ).is_success
    report = db_session.scalars(select(models.DiscoveryObservation)).one()
    assert report.owner_user_id == test_user.id
    crud_user.update(
        db_session, db_obj=test_user, obj_in={"email": "other@example.com"}
    )
    member = crud_user.create(
        db_session,
        obj_in={
            "username": "returning-member",
            "email": email,
            "account_id": test_user.account_id,
            "is_active": False,
        },
    )
    crud_user.update(db_session, db_obj=member, obj_in={"is_active": True})
    db_session.refresh(report)
    assert report.owner_user_id == member.id
    assert db_session.scalar(select(models.ManagedAgent.owner_user_id)) == member.id
    assert db_session.scalar(select(models.ClaudeOrgDevice.member_user_id)) == member.id
    assert (
        db_session.scalar(select(models.DiscoveryDevice.reported_by_user_id))
        == member.id
    )


def test_existing_plugin_inventory_is_backfilled(
    client: TestClient,
    org: dict[str, Any],  # noqa: F811 (fixture)
    db_session: Session,
    test_user: models.User,
) -> None:
    """Upgrading a C3 database links the original candidate and observation."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from tests.models.test_claude_org_device_migration import (
        MIGRATION_PATH,
        _load_migration,
    )

    claim = _claim(
        client, org["key"], _claim_body(org["id"], seat_email=test_user.email)
    ).json()
    assert client.post(
        REPORT,
        headers={"Authorization": f"Bearer {claim['token']}"},
        json=_report([_ext("skill", "example")]),
    ).is_success
    # C3 stored a candidate, a workstation and an observation without a managed agent.
    agent = db_session.scalars(select(models.ManagedAgent)).one()
    db_session.delete(agent)
    db_session.flush()
    migration = _load_migration(
        MIGRATION_PATH.with_name("20270128_claude_seat_ownership.py")
    )
    with Operations.context(MigrationContext.configure(db_session.connection())):
        migration.downgrade()
        migration.upgrade()
    db_session.expire_all()
    candidate = db_session.scalars(select(models.DiscoveredAgentCandidate)).one()
    assert candidate.managed_agent.owner_user_id == test_user.id
    observation = db_session.scalars(select(models.DiscoveryObservation)).one()
    assert observation.owner_user_id == test_user.id
    assert observation.seat_email == test_user.email
    workstation = db_session.scalars(select(models.DiscoveryDevice)).one()
    assert workstation.reported_by_org_device_id == observation.source_ref


def test_report_after_enabling_invitations_uses_selected_role(
    client: TestClient,
    db_session: Session,
    org: dict[str, Any],  # noqa: F811 (fixture)
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A previously observed seat uses the admin's role on its next report."""
    from unittest.mock import Mock
    from uuid import uuid4

    role = uuid4()
    overlay = Mock()
    overlay.validate_invitation_roles.return_value = [role]
    monkeypatch.setattr("preloop.services.multiuser.access_control", lambda: overlay)
    monkeypatch.setattr(
        "preloop.api.endpoints.invitations.send_invitation_email", lambda **kw: True
    )
    claim = _claim(client, org["key"], _claim_body(org["id"])).json()
    path = f"{API}/{org['id']}"
    settings = client.patch(
        path,
        json={
            "auto_invite": True,
            "invite_claimed": True,
            "seat_invitation_role_id": str(role),
            "seat_invitation_domains": ["example.com"],
        },
    )
    assert settings.is_success and settings.json()["seat_invitation_role_id"] == str(
        role
    )
    assert client.post(
        REPORT, headers={"Authorization": f"Bearer {claim['token']}"}, json=_report([])
    ).is_success
    invite = db_session.scalars(select(models.UserInvitation)).one()
    assert invite.role_ids == str(role)
    assert overlay.validate_invitation_roles.call_args.args[-1] == [role]
