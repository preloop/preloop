# ruff: noqa: F811 (fixtures shared from test_claude_org_devices)
"""One Claude organization, two Preloop accounts.

The organization UUID alone proves nothing, so a second account connecting
it must confirm a transfer, and the first account's connection keeps
working until a seat actually enrolls through the second one's managed
settings (which only the Claude organization's admin can deliver).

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
from preloop.models.models.audit_log import AuditLog
from preloop.services import claude_org_devices as devices_service
from tests.endpoints.test_claude_org_devices import (  # noqa: F401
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
    return {"connection": connection, "key": enrollment, "account": account}


def _superseded(db: Session, account_id: Any) -> list[AuditLog]:
    return (
        db.query(AuditLog)
        .filter_by(
            account_id=account_id,
            action=devices_service.AUDIT_CONNECTION_SUPERSEDED,
        )
        .all()
    )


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
    db_session.refresh(other["connection"])
    assert other["connection"].enabled is True


def test_transfer_hands_over_once_a_seat_enrolls(
    client: TestClient,
    real_client: TestClient,
    db_session: Session,
) -> None:
    """protects=with transfer confirmed the connection is created, the other
    account's connection keeps working until a seat claims through the new
    one, and is then disabled with its devices told to offboard and an audit
    row in its own account; fails_when=the other connection is disabled at
    creation (anyone knowing the UUID could disconnect the owner) or never;
    no_claim=gateway routing after the handover."""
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
    assert _superseded(db_session, other["account"].id) == []

    claim = _claim(real_client, _enable(client, mine["id"]), _claim_body(mine["id"]))
    assert claim.status_code == 200, claim.text
    db_session.expire_all()
    assert other["connection"].enabled is False
    device = db_session.get(models.ClaudeOrgDevice, earlier.json()["device_id"])
    assert device.offboard_requested_at is not None
    assert len(_superseded(db_session, other["account"].id)) == 1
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
