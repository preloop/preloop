# ruff: noqa: F811 (fixtures shared from claude_org_device_support)
"""One Claude organization, two Preloop accounts.

An admin must confirm when adding a connection for an organization already
connected elsewhere. Each account controls its own credentials and devices.

Every test names its card: ``protects`` (the observable), ``fails_when`` (the
wrong result it rejects) and ``no_claim`` (what green does not prove).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_claude_org_connection,
    crud_user,
)
from preloop.services import claude_org_devices as devices_service
from tests.endpoints.claude_org_device_support import (  # noqa: F401
    API,
    ORG,
    _claim,
    _claim_body,
    _connect,
    _enable,
    _ref,
    account_admin,
    real_client,
)


def _elsewhere(db: Session, age: timedelta) -> dict[str, Any]:
    """An enabled connection of ``ORG`` in another account, with its key.

    ``age`` back-dates it: tests share one transaction, so every row would
    otherwise carry the same creation time.
    """
    account = crud_account.create(
        db, obj_in={"organization_name": "Other Example", "is_active": True}
    )
    admin = crud_user.create(
        db,
        obj_in={
            "account_id": account.id,
            "email": "admin@example.org",
            "username": "other-admin",
            "is_active": True,
            "hashed_password": "x",
            "user_source": "local",
        },
    )
    key, _secret = crud_api_key.create_runtime_key(
        db,
        name="Claude organization: Other",
        account_id=account.id,
        user_id=admin.id,
        scopes=[],
        commit=False,
    )
    connection = crud_claude_org_connection.create_for_account(
        db,
        account_id=account.id,
        api_key_id=key.id,
        fields={
            "name": "Other Team",
            "claude_organization_uuid": ORG,
            "discovery_enabled": True,
        },
        commit=False,
    )
    connection.created_at = datetime.now(timezone.utc) - age
    enrollment = devices_service.ensure_enrollment_key(
        db, connection=connection, owner_id=admin.id, actor_id=admin.id
    )
    db.commit()
    return {"connection": connection, "key": enrollment}


def test_connecting_an_org_another_account_holds_needs_transfer(
    client: TestClient, db_session: Session
) -> None:
    """protects=the second account gets a 409 with code
    connected_in_another_account and a warning, and nothing is created or
    changed; fails_when=the connection is created silently or the other
    account's connection is touched; no_claim=the console rendering."""
    other = _elsewhere(db_session, timedelta(days=1))
    response = client.post(
        API, json={"name": "Example Team", "claude_organization_uuid": ORG}
    )
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "connected_in_another_account"
    assert "another Preloop account" in detail["message"]
    assert "admin of the previous account" in detail["message"]
    db_session.refresh(other["connection"])
    assert other["connection"].enabled is True


def test_enrollment_preserves_the_other_accounts_connection_and_devices(
    client: TestClient,
    real_client: TestClient,
    db_session: Session,
) -> None:
    """protects=an account controls retirement of its own credentials and seats;
    fails_when=enrollment through a confirmed connection retires another
    account's device or keys; no_claim=delivery of managed settings.
    """
    other = _elsewhere(db_session, timedelta(days=1))
    earlier = _claim(
        real_client,
        other["key"],
        _claim_body(str(other["connection"].id), user_ref=_ref("other-uid")),
    )
    assert earlier.status_code == 200, earlier.text

    mine = _connect(client, transfer=True)
    db_session.refresh(other["connection"])
    assert other["connection"].enabled is True

    claim = _claim(real_client, _enable(client, mine["id"]), _claim_body(mine["id"]))
    assert claim.status_code == 200, claim.text
    db_session.expire_all()
    assert other["connection"].enabled is True
    device = db_session.get(models.ClaudeOrgDevice, earlier.json()["device_id"])
    assert device is not None and device.offboard_requested_at is None
    token = db_session.get(models.ApiKey, device.api_key_id)
    assert token is not None and token.is_active
    current = crud_claude_org_connection.get(db_session, id=mine["id"])
    assert current is not None and current.enabled is True


def test_older_connection_never_disables_a_newer_one(
    client: TestClient,
    real_client: TestClient,
    db_session: Session,
) -> None:
    """protects=a seat still running a cached copy of the older block cannot
    take the organization back; fails_when=a claim through the older
    connection disables the newer one; no_claim=none beyond protects."""
    other = _elsewhere(db_session, timedelta(days=1))
    mine = _connect(client, transfer=True)
    _enable(client, mine["id"])
    claim = _claim(real_client, other["key"], _claim_body(str(other["connection"].id)))
    assert claim.status_code == 200, claim.text
    db_session.expire_all()
    current = crud_claude_org_connection.get(db_session, id=mine["id"])
    assert current is not None and current.enabled is True
    assert other["connection"].enabled is True
