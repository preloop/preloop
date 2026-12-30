"""Org enrollment key and device identity (issue #2864), through production routers.

Every test names its card: ``protects`` (the observable), ``fails_when`` (the
wrong result it rejects) and ``no_claim`` (what green does not prove).

Most cases mount only the connection and device routers. Device routes
authenticate their own bearer. Admin routes run as the account's primary
user. Full application checks cover middleware and route registration with
``full_client`` and bearer confinement without auth overrides with ``real_client``.
"""

from __future__ import annotations

import hashlib
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from typing import Any, Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from preloop.api.app import create_app
from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import claude_org_connections, claude_org_devices
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_claude_org_connection,
    crud_claude_org_device,
    crud_user,
)
from preloop.models.db.session import get_db_session
from preloop.models.models.audit_log import AuditLog
from preloop.schemas.claude_org_device import ClaudeOrgDeviceClaim
from preloop.services import claude_org_devices as devices_service
from preloop.services import rate_limit
from tests.route_paths import collect_route_paths

API = "/api/v1/account/claude-org-connections"
CLAIM = "/api/v1/claude-org/devices/claim"
STATUS = "/api/v1/claude-org/devices/status"
ORG = "11111111-2222-4333-8444-555555555555"
OTHER_ORG = "99999999-2222-4333-8444-555555555555"


@pytest.fixture(autouse=True)
def account_admin(db_session: Session, test_user: models.User) -> None:
    """The test user is the account's primary user, so an account admin."""
    account = crud_account.get(db_session, id=test_user.account_id)
    account.primary_user_id = test_user.id
    db_session.commit()


def _ref(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()


def _connect(client: TestClient, **extra: Any) -> dict[str, Any]:
    payload = {"name": "Example Team", "claude_organization_uuid": ORG, **extra}
    response = client.post(API, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _enable(client: TestClient, connection_id: str) -> str:
    response = client.patch(f"{API}/{connection_id}", json={"discovery_enabled": True})
    assert response.status_code == 200, response.text
    key = response.json()["enrollment_key"]
    assert key.startswith("enro_")
    return key


@pytest.fixture(name="client")
def device_client(db_session: Session, test_user: models.User) -> Iterator[TestClient]:
    """Exercise both routers with real device auth and a fresh admin session."""
    routes = FastAPI()
    routes.include_router(claude_org_connections.router, prefix="/api/v1")
    routes.include_router(claude_org_devices.router, prefix="/api/v1")
    routes.dependency_overrides[get_db_session] = lambda: db_session
    user_id = test_user.id
    routes.dependency_overrides[get_current_active_user] = lambda: crud_user.get(
        db_session, id=user_id
    )
    with TestClient(routes) as http:
        yield http


@pytest.fixture
def full_client(app: FastAPI) -> Iterator[TestClient]:
    """Keep representative admin and device requests on the full application."""
    with TestClient(app) as http:
        yield http


@pytest.fixture
def org(client: TestClient) -> dict[str, Any]:
    """Use the requesting module's client, including in sibling suites."""
    return _create_org(client)


def _create_org(client: TestClient) -> dict[str, Any]:
    connection = _connect(client)
    return {"id": connection["id"], "key": _enable(client, connection["id"])}


def _claim_body(org_id: str, **overrides: Any) -> dict[str, Any]:
    body = {
        "org": org_id,
        "plugin_device_ref": _ref("machine-1"),
        "user_ref": _ref("uid-501"),
        "seat_email": "jane@example.com",
        "claude_org_id": ORG,
        "session_id": "5f0c2a8e-0000-4000-8000-000000000001",
        "os": "darwin",
        "arch": "arm64",
        "plugin_version": "1.0.0",
    }
    body.update(overrides)
    return body


def _claim(client: TestClient, key: str, body: dict[str, Any]) -> Any:
    return client.post(CLAIM, json=body, headers={"Authorization": f"Bearer {key}"})


def _status(client: TestClient, token: str, state: str, **extra: Any) -> Any:
    return client.post(
        STATUS,
        json={"bootstrap": {"state": state, **extra}},
        headers={"Authorization": f"Bearer {token}"},
    )


def _refusals(db: Session, account_id: Any, reason: str) -> list[AuditLog]:
    rows = db.execute(
        select(AuditLog).where(
            AuditLog.account_id == account_id,
            AuditLog.action == devices_service.AUDIT_CLAIM_REFUSED,
        )
    ).scalars()
    return [row for row in rows if (row.details or {}).get("reason") == reason]


@pytest.fixture
def real_client(db_session: Session) -> Iterator[TestClient]:
    """The app with only the database overridden: real bearer auth everywhere."""
    app: FastAPI = create_app()
    app.dependency_overrides[get_db_session] = lambda: db_session
    with TestClient(app) as client:
        yield client


# --------------------------------------------------------------------------
# Claim
# --------------------------------------------------------------------------


def test_claim_returns_device_token_and_one_row(
    full_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=a valid claim yields a cod_ token, a claimed row and an audit row;
    fails_when=the token lacks the prefix, the row is verified at claim, or no
    audit row is written; no_claim=the plugin's own derivation of the refs."""
    client = full_client
    org = _create_org(client)
    response = _claim(client, org["key"], _claim_body(org["id"]))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["token"].startswith("cod_")
    assert body["identity_state"] == "claimed"
    assert body["member"] is False
    assert response.headers["cache-control"] == "no-store"
    device = crud_claude_org_device.get(db_session, id=body["device_id"])
    assert device.seat_email == "jane@example.com"
    assert device.last_session_id.endswith("0001")
    claimed = (
        db_session.execute(
            select(AuditLog).where(AuditLog.action == devices_service.AUDIT_CLAIMED)
        )
        .scalars()
        .all()
    )
    assert len(claimed) == 1
    assert body["token"] not in str(claimed[0].details)


def test_claim_links_existing_member_by_email(
    client: TestClient, db_session: Session, test_user: models.User, org: dict
) -> None:
    """protects=a seat whose email is an account member is linked to it;
    fails_when=the member lookup is skipped or case-sensitive;
    no_claim=membership through SSO groups (covered by find_member_by_email)."""
    response = _claim(
        client, org["key"], _claim_body(org["id"], seat_email="TEST@example.com")
    )
    assert response.status_code == 200, response.text
    assert response.json()["member"] is True
    device = crud_claude_org_device.get(db_session, id=response.json()["device_id"])
    assert device.member_user_id == test_user.id


def test_claim_without_email_stores_device_without_seat(
    client: TestClient, db_session: Session, org: dict
) -> None:
    """protects=a hook that could not read the email still enrolls the device;
    fails_when=a missing email is refused or stored as an empty string;
    no_claim=how the console labels such a row (issue #2868)."""
    body = _claim_body(org["id"])
    del body["seat_email"]
    response = _claim(client, org["key"], body)
    assert response.status_code == 200, response.text
    device = crud_claude_org_device.get(db_session, id=response.json()["device_id"])
    assert device.seat_email is None
    assert device.member_user_id is None


@pytest.mark.parametrize(
    ("setup", "overrides", "status_code", "code"),
    [
        (None, {"org": str(uuid.uuid4())}, 403, "org_mismatch"),
        (None, {"claude_org_id": OTHER_ORG}, 403, "org_mismatch"),
        ({"discovery_enabled": False}, {}, 403, "discovery_disabled"),
        (
            {"allowed_email_domains": ["example.org"]},
            {},
            403,
            "domain_not_allowed",
        ),
    ],
    ids=["key-other-connection", "claude-org", "discovery-off", "domain"],
)
def test_claim_refusals_have_code_and_audit_row(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    org: dict,
    setup: dict | None,
    overrides: dict,
    status_code: int,
    code: str,
) -> None:
    """protects=each refused claim returns its status, its reason code and exactly
    one audit row naming it; fails_when=a check is skipped, reordered into a
    different code, or leaves no audit trail; no_claim=none beyond protects."""
    if setup:
        assert client.patch(f"{API}/{org['id']}", json=setup).status_code == 200
    response = _claim(client, org["key"], _claim_body(org["id"], **overrides))
    assert response.status_code == status_code, response.text
    assert response.json()["detail"]["code"] == code
    assert len(_refusals(db_session, test_user.account_id, code)) == 1
    assert (
        crud_claude_org_device.list_for_connection(db_session, connection_id=org["id"])[
            1
        ]
        == 0
    )


def test_claim_refused_for_inactive_member(
    client: TestClient, db_session: Session, test_user: models.User, org: dict
) -> None:
    """protects=a seat whose member was deactivated cannot enroll;
    fails_when=the claim succeeds for a deactivated member;
    no_claim=deactivation through SCIM (same is_active flag)."""
    member = crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "email": "gone@example.com",
            "username": "gone",
            "is_active": False,
            "email_verified": True,
            "hashed_password": "x",
            "user_source": "local",
        },
    )
    db_session.commit()
    response = _claim(
        client, org["key"], _claim_body(org["id"], seat_email=member.email)
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "member_inactive"
    assert len(_refusals(db_session, test_user.account_id, "member_inactive")) == 1


def test_claim_refused_for_rejected_device(
    client: TestClient, db_session: Session, test_user: models.User, org: dict
) -> None:
    """protects=a device an admin rejected cannot claim a new token;
    fails_when=re-claiming revives a rejected device;
    no_claim=how an admin un-rejects (not offered in this issue)."""
    first = _claim(client, org["key"], _claim_body(org["id"])).json()
    rejected = client.post(f"{API}/{org['id']}/devices/{first['device_id']}/reject")
    assert rejected.status_code == 200
    assert rejected.json()["identity_state"] == "rejected"
    again = _claim(client, org["key"], _claim_body(org["id"]))
    assert again.status_code == 403
    assert again.json()["detail"]["code"] == "rejected"
    assert len(_refusals(db_session, test_user.account_id, "rejected")) == 1


def test_claim_body_rejects_bad_refs_and_unknown_fields(
    full_client: TestClient,
) -> None:
    """protects=the claim body is strict; fails_when=a non-hex ref, an unknown
    field or a malformed email is accepted; no_claim=none beyond protects."""
    client = full_client
    org = _create_org(client)
    for override in (
        {"plugin_device_ref": "not-hex"},
        {"user_ref": "A" * 64},
        {"seat_email": "no-at-sign"},
        {"extra": "x"},
    ):
        response = _claim(client, org["key"], _claim_body(org["id"], **override))
        assert response.status_code == 422, override


def test_invalid_enrollment_key_is_401(full_client: TestClient) -> None:
    """protects=an unknown key is refused as unauthenticated;
    fails_when=it is accepted or answered with a reason code that leaks state;
    no_claim=none beyond protects."""
    client = full_client
    org = _create_org(client)
    response = _claim(client, "enro_not-a-real-key", _claim_body(org["id"]))
    assert response.status_code == 401


def test_repeat_claim_rotates_token_and_kills_the_first(
    client: TestClient, db_session: Session, org: dict
) -> None:
    """protects=criterion 4: a second claim for the same (device, user) returns a
    new token on the same row and the first token then gets 401;
    fails_when=two rows exist, or the old token still works;
    no_claim=what the plugin does with the new token."""
    first = _claim(client, org["key"], _claim_body(org["id"])).json()
    assert _status(client, first["token"], "running").status_code == 200
    second = _claim(client, org["key"], _claim_body(org["id"])).json()
    assert second["device_id"] == first["device_id"]
    assert second["token"] != first["token"]
    assert _status(client, first["token"], "running").status_code == 401
    assert _status(client, second["token"], "running").status_code == 200


def test_sixth_device_for_one_email_is_409(
    client: TestClient, db_session: Session, test_user: models.User, org: dict
) -> None:
    """protects=criterion 5: at most five devices per seat email;
    fails_when=the sixth is admitted, or a re-claim of an existing one counts
    against the cap; no_claim=none beyond protects."""
    for index in range(5):
        body = _claim_body(org["id"], plugin_device_ref=_ref(f"machine-{index}"))
        assert _claim(client, org["key"], body).status_code == 200
    again = _claim_body(org["id"], plugin_device_ref=_ref("machine-0"))
    assert _claim(client, org["key"], again).status_code == 200
    sixth = _claim_body(org["id"], plugin_device_ref=_ref("machine-5"))
    response = _claim(client, org["key"], sixth)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "device_limit"
    assert len(_refusals(db_session, test_user.account_id, "device_limit")) == 1


def test_connection_device_cap_and_raising_it(
    client: TestClient, db_session: Session, org: dict
) -> None:
    """protects=criterion 5: device max_devices+1 is refused with 409 and raising
    max_devices admits it; fails_when=the cap is ignored or not adjustable;
    no_claim=the default of 1000 is exercised with a lowered cap (the count
    query is the same); see the CRUD test for the default value."""
    assert (
        client.patch(f"{API}/{org['id']}", json={"max_devices": 3}).status_code == 200
    )
    for index in range(3):
        body = _claim_body(
            org["id"],
            plugin_device_ref=_ref(f"m{index}"),
            seat_email=f"dev{index}@example.com",
        )
        assert _claim(client, org["key"], body).status_code == 200
    fourth = _claim_body(
        org["id"], plugin_device_ref=_ref("m3"), seat_email="dev3@example.com"
    )
    assert _claim(client, org["key"], fourth).status_code == 409
    assert (
        client.patch(f"{API}/{org['id']}", json={"max_devices": 4}).status_code == 200
    )
    assert _claim(client, org["key"], fourth).status_code == 200


@pytest.mark.parametrize(
    ("limit", "slots"), [(1, 1), (9, 1), (19, 1), (20, 2), (100_000, 10_000)]
)
def test_capacity_bounds(
    client: TestClient, org: dict[str, str], limit: int, slots: int
) -> None:
    """protects=The allowance rounds down but never disables small organizations;
    fails_when=the unidentified limit is rounded up or zero; no_claim=admin API
    only.
    """
    path = f"{API}/{org['id']}"
    assert client.patch(path, json={"max_devices": limit}).status_code == 200
    assert (
        client.get(f"{path}/devices").json()["capacity"]["unidentified_limit"] == slots
    )


def test_identified_seat_can_use_reserved_capacity(
    client: TestClient, org: dict[str, str]
) -> None:
    """protects=The subset cap reserves space but never expands the overall cap;
    fails_when=unidentified claims crowd out a seat or the total exceeds
    capacity; no_claim=synthetic claims.
    """
    path = f"{API}/{org['id']}"
    assert client.patch(path, json={"max_devices": 2}).status_code == 200
    for invalid in (0, 100_001):
        assert client.patch(path, json={"max_devices": invalid}).status_code == 422
    first = _claim_body(org["id"], seat_email=None)
    second = _claim_body(org["id"], plugin_device_ref=_ref("second"))
    assert _claim(client, org["key"], first).status_code == 200
    assert _claim(client, org["key"], second).status_code == 200
    first["seat_email"] = "seat@example.com"
    assert _claim(client, org["key"], first).status_code == 200
    third = _claim_body(org["id"], plugin_device_ref=_ref("third"), seat_email=None)
    assert _claim(client, org["key"], third).status_code == 409


def test_concurrent_unidentified_claims(db_engine: Engine) -> None:
    """protects=Two independent transactions competing for one slot admit one device;
    fails_when=both independent claims succeed or both fail; no_claim=two test
    transactions.
    """
    unique = uuid.uuid4().hex
    with Session(db_engine) as db:
        account_id = crud_account.create(db, obj_in={"organization_name": unique}).id
    try:
        with Session(db_engine) as db:
            user = crud_user.create(
                db,
                obj_in={
                    "account_id": account_id,
                    "username": unique,
                    "email": f"{unique}@example.com",
                    "hashed_password": "unused",
                },
            )
            key, _ = crud_api_key.create_runtime_key(
                db, name=unique, account_id=account_id, user_id=user.id
            )
            org_id = uuid.uuid4()
            connection = crud_claude_org_connection.create_for_account(
                db,
                account_id=account_id,
                api_key_id=key.id,
                fields={
                    "name": "Example",
                    "claude_organization_uuid": str(org_id),
                    "discovery_enabled": True,
                    "max_devices": 2,
                },
            )
            connection_id = connection.id
            devices_service.ensure_enrollment_key(
                db, connection=connection, owner_id=user.id, actor_id=user.id
            )
            enrollment_id = devices_service.active_enrollment_keys(
                db, connection=connection
            )[0].id
            db.commit()
        barrier = Barrier(2, timeout=10)

        def claim(label: str) -> str:
            with Session(db_engine) as session:
                enrollment = crud_api_key.get(session, id=enrollment_id)
                assert enrollment is not None
                payload = ClaudeOrgDeviceClaim(
                    org=connection_id,
                    claude_org_id=org_id,
                    plugin_device_ref=_ref(label),
                    user_ref=_ref("user"),
                )
                barrier.wait()
                try:
                    devices_service.claim_device(
                        session, enrollment_key=enrollment, payload=payload
                    )
                except devices_service.DeviceRefusedError as exc:
                    return exc.code
                session.commit()
                return "accepted"

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(claim, ["one", "two"])) == [
                "accepted",
                "device_limit",
            ]
        with Session(db_engine) as db:
            assert crud_claude_org_device.capacity_counts(
                db, account_id=uuid.uuid4(), connection_id=connection_id
            ) == (0, 0)
    finally:
        with Session(db_engine) as db:
            crud_account.delete_where_in(db, column="id", values=[account_id])
            db.commit()


def test_unidentified_capacity(client: TestClient, org: dict[str, str]) -> None:
    """protects=Lower limits preserve active devices and identification releases a
    slot; fails_when=a lower cap evicts devices or identifying one keeps its
    slot occupied; no_claim=synthetic claims.
    """
    path = f"{API}/{org['id']}"
    first = _claim_body(org["id"], seat_email=None)
    second = _claim_body(org["id"], plugin_device_ref=_ref("second"), seat_email=" ")
    third = _claim_body(org["id"], plugin_device_ref=_ref("third"), seat_email=None)
    assert client.patch(path, json={"max_devices": 20}).status_code == 200
    for body in (first, second):
        assert _claim(client, org["key"], body).status_code == 200
    assert client.patch(path, json={"max_devices": 1}).status_code == 200
    assert _claim(client, org["key"], first).status_code == 200
    assert _claim(client, org["key"], _claim_body(org["id"])).status_code == 200
    assert _claim(client, org["key"], first).status_code == 200
    assert client.patch(path, json={"max_devices": 3}).status_code == 200
    page = client.get(f"{path}/devices?limit=1").json()
    assert page["capacity"] == {
        "active": 2,
        "limit": 3,
        "unidentified": 1,
        "unidentified_limit": 1,
    }
    assert _claim(client, org["key"], third).status_code == 409
    second["seat_email"] = "other@example.com"
    assert _claim(client, org["key"], second).status_code == 200
    assert _claim(client, org["key"], third).status_code == 200
    fourth = _claim_body(org["id"], plugin_device_ref=_ref("fourth"))
    assert _claim(client, org["key"], fourth).status_code == 409


def test_offboarded_claim_needs_capacity(
    client: TestClient, org: dict[str, str]
) -> None:
    """protects=A retired device may return only when an unidentified slot is free;
    fails_when=a returning device bypasses the unidentified cap;
    no_claim=synthetic claims.
    """
    path = f"{API}/{org['id']}"
    assert client.patch(path, json={"max_devices": 2}).status_code == 200
    first = _claim_body(org["id"], seat_email=None)
    token = _claim(client, org["key"], first).json()["token"]
    assert _status(client, token, "offboarded").status_code == 200
    second = _claim_body(org["id"], plugin_device_ref=_ref("second"), seat_email=None)
    assert _claim(client, org["key"], second).status_code == 200
    assert _claim(client, org["key"], first).status_code == 409
    first["seat_email"] = "seat@example.com"
    assert _claim(client, org["key"], first).status_code == 200


def test_claim_rate_limited_per_address(
    full_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects=claims are rate limited per client address (10/min by default);
    fails_when=the eleventh claim from one address is served;
    no_claim=the per-key budget (same enforce call, different identity)."""
    client = full_client
    org = _create_org(client)
    monkeypatch.setattr(rate_limit, "_enabled", lambda: True)
    codes = [
        _claim(
            client,
            org["key"],
            _claim_body(
                org["id"],
                plugin_device_ref=_ref(str(i)),
                seat_email=f"r{i}@example.com",
            ),
        ).status_code
        for i in range(11)
    ]
    assert codes[:10] == [200] * 10
    assert codes[10] == 429


# --------------------------------------------------------------------------
# Key rotation and revocation
# --------------------------------------------------------------------------


def test_rotation_keeps_previous_key_for_seven_days(
    client: TestClient, db_session: Session, org: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects=criterion 6: after rotation both keys claim until the previous
    key's expires_at, and only the new one after it (time frozen);
    fails_when=the old key dies at once or never; no_claim=none beyond protects."""
    rotated = client.post(f"{API}/{org['id']}/enrollment-key/rotate")
    assert rotated.status_code == 200, rotated.text
    new_key = rotated.json()["enrollment_key"]
    assert new_key.startswith("enro_") and new_key != org["key"]
    assert rotated.headers["cache-control"] == "no-store"
    assert _claim(client, org["key"], _claim_body(org["id"])).status_code == 200

    old = crud_api_key.get_by_key(db_session, key=org["key"])
    later = old.expires_at.replace(tzinfo=timezone.utc) + timedelta(seconds=1)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> "Frozen":
            return cls.fromtimestamp(later.timestamp(), tz)

    monkeypatch.setattr("preloop.models.models.api_key.datetime", Frozen)
    monkeypatch.setattr("preloop.api.auth.jwt.datetime", Frozen)
    body = _claim_body(org["id"], plugin_device_ref=_ref("other"))
    assert _claim(client, org["key"], body).status_code == 401
    assert _claim(client, new_key, body).status_code == 200


def test_second_rotation_deactivates_the_oldest_key(
    client: TestClient, db_session: Session, org: dict
) -> None:
    """protects=at most two enrollment keys are active per connection;
    fails_when=a third rotation leaves three working keys;
    no_claim=none beyond protects."""
    second = client.post(f"{API}/{org['id']}/enrollment-key/rotate").json()
    third = client.post(f"{API}/{org['id']}/enrollment-key/rotate").json()
    assert _claim(client, org["key"], _claim_body(org["id"])).status_code == 401
    assert (
        _claim(client, second["enrollment_key"], _claim_body(org["id"])).status_code
        == 200
    )
    assert (
        _claim(client, third["enrollment_key"], _claim_body(org["id"])).status_code
        == 200
    )


def test_revoke_kills_current_and_previous_at_once(
    client: TestClient, org: dict
) -> None:
    """protects=criterion 6: revoke deactivates both keys together, while device
    tokens already issued keep working; fails_when=one key survives, or
    existing devices are cut off; no_claim=none beyond protects."""
    token = _claim(client, org["key"], _claim_body(org["id"])).json()["token"]
    new_key = client.post(f"{API}/{org['id']}/enrollment-key/rotate").json()[
        "enrollment_key"
    ]
    revoked = client.post(f"{API}/{org['id']}/enrollment-key/revoke")
    assert revoked.json() == {"revoked": 2}
    body = _claim_body(org["id"], plugin_device_ref=_ref("late"))
    assert _claim(client, org["key"], body).status_code == 401
    assert _claim(client, new_key, body).status_code == 401
    assert _status(client, token, "running").status_code == 200


def test_enabling_discovery_twice_does_not_mint_again(
    client: TestClient, org: dict
) -> None:
    """protects=the enrollment key is minted once, lazily; fails_when=every PATCH
    with discovery_enabled returns a fresh key (the pasted block would go stale);
    no_claim=none beyond protects."""
    again = client.patch(f"{API}/{org['id']}", json={"discovery_enabled": True})
    assert again.status_code == 200
    assert again.json()["enrollment_key"] is None
    listed = client.get(API).json()
    assert listed[0]["discovery_enabled"] is True
    assert listed[0]["enrollment_key"] is None


# --------------------------------------------------------------------------
# Confinement
# --------------------------------------------------------------------------

#: Authenticated routes outside the device surface. Existence is checked in
#: the test, so a renamed route cannot turn a 404 into a pass.
SAMPLED_ROUTES = [
    ("GET", "/api/v1/account/claude-org-connections"),
    ("POST", "/api/v1/account/claude-org-connections"),
    ("GET", "/api/v1/auth/api-keys"),
    ("POST", "/api/v1/auth/api-keys"),
    ("GET", "/api/v1/agents/discovery-extensions"),
    ("GET", "/api/v1/agents/discovery-salt"),
    ("POST", "/api/v1/agents/discovery-reports"),
    ("POST", "/api/v1/agents/enrollment/exchange"),
    ("POST", "/api/v1/agents/enrollment/authorities"),
    ("GET", "/api/v1/agents/agent-inventory"),
    ("POST", "/api/v1/agents/extension-content/missing"),
    ("GET", "/api/v1/flows"),
    ("GET", "/api/v1/projects"),
    ("GET", "/api/v1/trackers"),
    ("GET", "/api/v1/teams"),
    ("GET", "/api/v1/approval-requests"),
    ("POST", "/api/v1/tool-configurations"),
    ("GET", "/api/v1/runners"),
    ("GET", "/api/v1/auth/users/me"),
    ("POST", "/api/v1/telemetry/otlp/v1/logs"),
]


def _route_paths(app: FastAPI) -> set[str]:
    # A wrong method on an existing path answers 405, which fails the
    # status assertion, so path existence is enough here.
    return collect_route_paths(app.routes)


def test_enrollment_key_reaches_only_the_claim_route(
    real_client: TestClient, client: TestClient, org: dict
) -> None:
    """protects=criterion 1: an enro_ key gets 401 or 403 on 20 sampled /api/v1
    routes and on the device routes other than claim; fails_when=any sampled
    route serves it; no_claim=routes not in the sample (the confinement is a
    single allow rule in key_scopes, which the sample exercises)."""
    paths = _route_paths(real_client.app)
    headers = {"Authorization": f"Bearer {org['key']}"}
    for method, path in SAMPLED_ROUTES + [("POST", STATUS)]:
        assert path in paths, path
        response = real_client.request(method, path, headers=headers, json={})
        assert response.status_code in (401, 403), (path, response.status_code)


def test_device_token_reaches_only_device_routes(
    real_client: TestClient, client: TestClient, org: dict
) -> None:
    """protects=criterion 2: a cod_ token reaches device routes but never the
    claim route or any sampled route; fails_when=it is accepted at claim (a
    device could mint siblings) or elsewhere; no_claim=MCP and the model gateway
    (they refuse single-purpose keys through is_single_purpose_api_key, tested
    below)."""
    token = _claim(client, org["key"], _claim_body(org["id"])).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    paths = _route_paths(real_client.app)
    for method, path in SAMPLED_ROUTES:
        assert path in paths, path
        response = real_client.request(method, path, headers=headers, json={})
        assert response.status_code in (401, 403), (path, response.status_code)
    claim = real_client.post(CLAIM, headers=headers, json=_claim_body(org["id"]))
    assert claim.status_code == 403
    ok = real_client.post(
        STATUS, headers=headers, json={"bootstrap": {"state": "running"}}
    )
    assert ok.status_code == 200, ok.text


def test_both_kinds_are_single_purpose_for_mcp_and_gateway(
    client: TestClient, db_session: Session, org: dict
) -> None:
    """protects=surfaces outside the REST dependency (MCP, model gateway) refuse
    both kinds; fails_when=is_single_purpose_api_key returns False for either;
    no_claim=the MCP transport itself (it calls this predicate)."""
    from preloop.api.auth.key_scopes import is_single_purpose_api_key

    token = _claim(client, org["key"], _claim_body(org["id"])).json()["token"]
    assert is_single_purpose_api_key(
        crud_api_key.get_by_key(db_session, key=org["key"])
    )
    assert is_single_purpose_api_key(crud_api_key.get_by_key(db_session, key=token))


# --------------------------------------------------------------------------
# Member, offboarding and admin routes
# --------------------------------------------------------------------------


def test_member_deactivated_after_claim_gets_403(
    client: TestClient, db_session: Session, test_user: models.User, org: dict
) -> None:
    """protects=criterion 8: the next device call after the member is deactivated
    returns 403 member_inactive; fails_when=the token keeps working;
    no_claim=none beyond protects."""
    member = crud_user.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "email": "dev@example.com",
            "username": "dev",
            "is_active": True,
            "email_verified": True,
            "hashed_password": "x",
            "user_source": "local",
        },
    )
    db_session.commit()
    token = _claim(
        client, org["key"], _claim_body(org["id"], seat_email="dev@example.com")
    ).json()["token"]
    assert _status(client, token, "running").status_code == 200
    member.is_active = False
    db_session.commit()
    response = _status(client, token, "running")
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "member_inactive"


def test_offboard_then_device_confirms(
    full_client: TestClient, db_session: Session
) -> None:
    """protects=criterion 9: offboard sets offboarding, a status post meanwhile
    does not undo it, and the device's offboarded status completes it and its
    token stops working; fails_when=the state does not move or the token
    survives; no_claim=runner removal (issue #2866)."""
    client = full_client
    org = _create_org(client)
    claimed = _claim(client, org["key"], _claim_body(org["id"])).json()
    response = client.post(f"{API}/{org['id']}/devices/{claimed['device_id']}/offboard")
    assert response.status_code == 200
    assert response.json()["bootstrap_state"] == "offboarding"
    running = _status(client, claimed["token"], "running")
    assert running.json()["bootstrap_state"] == "offboarding"
    done = _status(client, claimed["token"], "offboarded")
    assert done.status_code == 200
    assert done.json()["bootstrap_state"] == "offboarded"
    assert _status(client, claimed["token"], "running").status_code == 401


def test_device_side_removal_is_recorded_as_offboarded(
    client: TestClient, db_session: Session, org: dict
) -> None:
    """protects=a developer who removes the bootstrap on their own (no admin
    offboard) is recorded as offboarded and the token is retired;
    fails_when=the post is refused and the row keeps a live token;
    no_claim=what the CLI removes on the device (issue #2866)."""
    claimed = _claim(client, org["key"], _claim_body(org["id"])).json()
    done = _status(client, claimed["token"], "offboarded")
    assert done.status_code == 200, done.text
    assert done.json()["bootstrap_state"] == "offboarded"
    assert _status(client, claimed["token"], "running").status_code == 401


def test_offboard_is_forced_after_thirty_days(
    client: TestClient, db_session: Session, org: dict
) -> None:
    """protects=a device that never confirms is offboarded after 30 days and its
    token dies; fails_when=it stays offboarding forever; no_claim=none beyond
    protects."""
    claimed = _claim(client, org["key"], _claim_body(org["id"])).json()
    client.post(f"{API}/{org['id']}/devices/{claimed['device_id']}/offboard")
    device = crud_claude_org_device.get(db_session, id=claimed["device_id"])
    device.offboard_requested_at = datetime.now(timezone.utc) - timedelta(days=31)
    db_session.commit()
    page = client.get(f"{API}/{org['id']}/devices").json()
    assert page["items"][0]["bootstrap_state"] == "offboarded"
    assert _status(client, claimed["token"], "running").status_code == 401


def test_offboard_all_and_status_rules(client: TestClient, org: dict) -> None:
    """protects=offboard-all moves every device; enrolled cannot be self-reported
    and unknown reasons are stored as other; fails_when=a device skips
    offboarding or forges enrolled; no_claim=none beyond protects."""
    first = _claim(client, org["key"], _claim_body(org["id"])).json()
    second = _claim(
        client, org["key"], _claim_body(org["id"], user_ref=_ref("uid-502"))
    ).json()
    assert _status(client, first["token"], "enrolled").status_code == 422
    stored = _status(client, first["token"], "failed", reason="made_up").json()
    assert stored == {"bootstrap_state": "failed", "bootstrap_reason": "other"}
    known = _status(client, second["token"], "skipped", reason="container").json()
    assert known["bootstrap_reason"] == "container"
    result = client.post(f"{API}/{org['id']}/devices/offboard-all")
    assert result.json() == {"offboarding": 2}
    page = client.get(f"{API}/{org['id']}/devices?bootstrap_state=offboarding")
    assert page.json()["total"] == 2


def test_admin_list_verify_and_filters(
    client: TestClient, db_session: Session, test_user: models.User, org: dict
) -> None:
    """protects=GET /devices lists rows with seat, member and states, filters by
    identity state, and admin verify sets verified via admin with an audit row;
    fails_when=a field is missing, the filter is ignored, or verify is silent;
    no_claim=paging beyond one page (limit and offset are passed through)."""
    claimed = _claim(client, org["key"], _claim_body(org["id"])).json()
    page = client.get(f"{API}/{org['id']}/devices").json()
    assert page["total"] == 1
    row = page["items"][0]
    assert row["seat_email"] == "jane@example.com"
    assert row["identity_state"] == "claimed"
    assert row["bootstrap_state"] == "none"
    assert row["member"] is False
    verified = client.post(
        f"{API}/{org['id']}/devices/{claimed['device_id']}/verify"
    ).json()
    assert verified["identity_state"] == "verified"
    assert verified["verified_via"] == "admin"
    assert (
        client.get(f"{API}/{org['id']}/devices?identity_state=claimed").json()["total"]
        == 0
    )
    audits = (
        db_session.execute(
            select(AuditLog).where(AuditLog.action == devices_service.AUDIT_VERIFIED)
        )
        .scalars()
        .all()
    )
    assert len(audits) == 1 and audits[0].user_id == test_user.id


def test_admin_routes_need_account_admin(
    full_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects=every device admin route goes through require_account_admin;
    fails_when=a route is reachable by a caller who is not an account admin;
    no_claim=who counts as an admin (require_account_admin's own suite; the
    check is replaced with a refusal here because tests run with RBAC off)."""
    client = full_client
    org = _create_org(client)
    monkeypatch.setattr(
        "preloop.api.auth.router._is_account_admin", lambda db, user: False
    )
    device = str(uuid.uuid4())
    for method, path in (
        ("GET", f"{API}/{org['id']}/devices"),
        ("POST", f"{API}/{org['id']}/devices/{device}/verify"),
        ("POST", f"{API}/{org['id']}/devices/{device}/reject"),
        ("POST", f"{API}/{org['id']}/devices/{device}/offboard"),
        ("POST", f"{API}/{org['id']}/devices/offboard-all"),
        ("POST", f"{API}/{org['id']}/enrollment-key/rotate"),
        ("POST", f"{API}/{org['id']}/enrollment-key/revoke"),
    ):
        assert client.request(method, path).status_code == 403, path


def test_disabling_connection_kills_keys_and_tokens(
    client: TestClient, db_session: Session, org: dict
) -> None:
    """protects=disabling the connection deactivates the enrollment keys and
    every device token and marks devices offboarding; fails_when=either
    credential survives; no_claim=none beyond protects."""
    token = _claim(client, org["key"], _claim_body(org["id"])).json()["token"]
    assert (
        client.patch(f"{API}/{org['id']}", json={"enabled": False}).status_code == 200
    )
    assert _status(client, token, "running").status_code == 401
    body = _claim_body(org["id"], plugin_device_ref=_ref("late"))
    assert _claim(client, org["key"], body).status_code == 401
    page = client.get(f"{API}/{org['id']}/devices").json()
    assert page["items"][0]["bootstrap_state"] == "offboarding"


def test_reenabled_connection_lets_a_device_claim_again(
    client: TestClient, db_session: Session, org: dict
) -> None:
    """protects=disable, re-enable and re-claim leaves the device enrolled with
    a working token instead of offboarding; fails_when=the device stays
    offboarding and the fresh token is later killed; no_claim=none beyond
    protects."""
    _claim(client, org["key"], _claim_body(org["id"]))
    assert (
        client.patch(f"{API}/{org['id']}", json={"enabled": False}).status_code == 200
    )
    enabled = client.patch(f"{API}/{org['id']}", json={"enabled": True})
    assert enabled.status_code == 200, enabled.text
    key = enabled.json()["enrollment_key"]
    again = _claim(client, key, _claim_body(org["id"]))
    assert again.status_code == 200, again.text
    page = client.get(f"{API}/{org['id']}/devices").json()
    assert page["items"][0]["bootstrap_state"] == "none"
    assert page["items"][0]["bootstrap_reason"] is None
    running = _status(client, again.json()["token"], "running")
    assert running.json()["bootstrap_state"] == "running"


def test_admin_offboard_survives_a_repeat_claim(client: TestClient, org: dict) -> None:
    """protects=an offboard an admin requested is not undone by the device
    claiming again; fails_when=a re-claim clears the admin's offboard;
    no_claim=none beyond protects."""
    claimed = _claim(client, org["key"], _claim_body(org["id"])).json()
    client.post(f"{API}/{org['id']}/devices/{claimed['device_id']}/offboard")
    again = _claim(client, org["key"], _claim_body(org["id"]))
    assert again.status_code == 200, again.text
    page = client.get(f"{API}/{org['id']}/devices").json()
    assert page["items"][0]["bootstrap_state"] == "offboarding"


@pytest.mark.parametrize("bulk", [False, True], ids=["single", "bulk"])
def test_admin_offboard_overrides_connection_retirement(
    client: TestClient, org: dict, bulk: bool
) -> None:
    """protects=Keep an explicit admin offboard across re-enable and re-claim;
    fails_when=a new claim cancels the administrator's offboard; no_claim=API
    transitions only.
    """
    connection_url = f"{API}/{org['id']}"
    body = _claim_body(org["id"])
    claimed = _claim(client, org["key"], body).json()
    assert client.patch(connection_url, json={"enabled": False}).status_code == 200
    retired = client.get(f"{connection_url}/devices").json()["items"][0]
    assert retired["bootstrap_reason"] == "connection_retired"

    path = "offboard-all" if bulk else f"{claimed['device_id']}/offboard"
    offboard = client.post(f"{connection_url}/devices/{path}")
    assert offboard.status_code == 200, offboard.text
    if bulk:
        assert offboard.json() == {"offboarding": 1}
    requested = client.get(f"{connection_url}/devices").json()["items"][0]
    assert requested["bootstrap_reason"] is None
    assert requested["offboard_requested_at"] == retired["offboard_requested_at"]

    enabled = client.patch(connection_url, json={"enabled": True})
    assert enabled.status_code == 200, enabled.text
    again = _claim(client, enabled.json()["enrollment_key"], body)
    assert again.status_code == 200, again.text
    assert again.json()["device_id"] == claimed["device_id"]
    running = _status(client, again.json()["token"], "running")
    assert running.status_code == 200, running.text
    assert running.json()["bootstrap_state"] == "offboarding"


def test_repeat_claim_without_email_keeps_verified_seat(
    client: TestClient, db_session: Session, org: dict
) -> None:
    """protects=a verified device whose hook could not read the email this time
    claims again and keeps its stored email; fails_when=the claim is refused
    as a contradiction or the email is erased; no_claim=none beyond protects."""
    claimed = _claim(client, org["key"], _claim_body(org["id"])).json()
    verified = client.post(f"{API}/{org['id']}/devices/{claimed['device_id']}/verify")
    assert verified.status_code == 200, verified.text
    again = _claim(client, org["key"], _claim_body(org["id"], seat_email=None))
    assert again.status_code == 200, again.text
    device = crud_claude_org_device.get(db_session, id=claimed["device_id"])
    db_session.refresh(device)
    assert device.seat_email == "jane@example.com"
    assert device.identity_state == "verified"


@pytest.mark.parametrize("reenable", [False, True], ids=["repeat", "reenabled"])
def test_repeat_claim_adds_email_to_admin_verified_device(
    client: TestClient, org: dict, reenable: bool
) -> None:
    """protects=Store the first seat email without clearing the admin's verification;
    fails_when=adding an email discards verification; no_claim=synthetic claim.
    """
    connection_url = f"{API}/{org['id']}"
    body = _claim_body(org["id"], seat_email=None)
    first = _claim(client, org["key"], body)
    assert first.status_code == 200, first.text
    claimed = first.json()
    verified = client.post(f"{connection_url}/devices/{claimed['device_id']}/verify")
    assert verified.status_code == 200, verified.text
    assert verified.json()["seat_email"] is None
    assert verified.json()["identity_state"] == "verified"

    key = org["key"]
    if reenable:
        assert client.patch(connection_url, json={"enabled": False}).status_code == 200
        enabled = client.patch(connection_url, json={"enabled": True})
        assert enabled.status_code == 200, enabled.text
        key = enabled.json()["enrollment_key"]

    again = _claim(client, key, {**body, "seat_email": "jane@example.com"})
    assert again.status_code == 200, again.text
    assert again.json()["device_id"] == claimed["device_id"]
    device = client.get(f"{connection_url}/devices").json()["items"][0]
    assert device["seat_email"] == "jane@example.com"
    assert device["identity_state"] == "verified"
    assert device["verified_via"] == "admin"
    assert device["bootstrap_state"] == "none"

    mismatch = _claim(client, key, {**body, "seat_email": "other@example.com"})
    assert mismatch.status_code == 403, mismatch.text
    assert mismatch.json()["detail"]["code"] == "rejected"


def test_device_token_lookup_is_indexed_and_unique(db_session: Session) -> None:
    """protects=the per-request device lookup by api_key_id uses a unique index;
    fails_when=the index is missing or not unique; no_claim=query plans."""
    from sqlalchemy import inspect

    indexes = {
        ix["name"]: ix
        for ix in inspect(db_session.bind).get_indexes("claude_org_device")
    }
    index = indexes["ix_claude_org_device_api_key"]
    assert index["column_names"] == ["api_key_id"]
    assert index["unique"] is True


def test_deleting_connection_kills_keys_and_tokens(
    client: TestClient, db_session: Session, org: dict
) -> None:
    """protects=deleting the connection deactivates both credential kinds and
    removes the device rows; fails_when=a token outlives its connection;
    no_claim=none beyond protects."""
    token = _claim(client, org["key"], _claim_body(org["id"])).json()["token"]
    assert client.delete(f"{API}/{org['id']}").status_code == 204
    assert _status(client, token, "running").status_code == 401
    assert _claim(client, org["key"], _claim_body(org["id"])).status_code == 401
    assert crud_api_key.get_by_key(db_session, key=token).is_active is False


# --------------------------------------------------------------------------
# Seats whose plugin could not run (issue #2872)
# --------------------------------------------------------------------------

MISSING = "/api/v1/claude-org/devices/plugin-missing"


def _missing(org_id: str, **overrides: Any) -> dict[str, Any]:
    return {"org": org_id, "reason": "read_only", "host_ref": _ref("h"), **overrides}


def test_plugin_missing_is_recorded_and_shown_on_the_connection(
    real_client: TestClient, client: TestClient, org: dict
) -> None:
    """protects=issue #2872 gap 4: a seat whose plugins directory is read-only
    reports it with the enrollment key; the connection then shows one
    read-only seat (a repeat from the same host does not add one) and one
    not-installed seat from another host; fails_when=the seat stays invisible
    or is counted twice; no_claim=the console rendering (frontend tests)."""
    headers = {"Authorization": f"Bearer {org['key']}"}
    for body in (
        _missing(org["id"]),
        _missing(org["id"]),
        _missing(org["id"], reason="not_installed", host_ref=_ref("other")),
    ):
        response = real_client.post(MISSING, headers=headers, json=body)
        assert response.status_code == 204, response.text
    rows = client.get(API).json()
    row = next(r for r in rows if r["id"] == org["id"])
    assert row["plugin_read_only_seats"] == 1
    assert row["plugin_not_installed_seats"] == 1
    assert row["plugin_missing_last_at"] is not None


def test_enrollment_clears_not_installed_seats(
    real_client: TestClient, client: TestClient, org: dict
) -> None:
    """protects=a seat that started a session before the plugin was installed
    stops being counted once a device enrolls, while read-only seats stay;
    fails_when=the connection keeps showing pending seats after enrollment;
    no_claim=matching the report to the enrolling seat."""
    headers = {"Authorization": f"Bearer {org['key']}"}
    for body in (
        _missing(org["id"]),
        _missing(org["id"], reason="not_installed", host_ref=_ref("other")),
    ):
        response = real_client.post(MISSING, headers=headers, json=body)
        assert response.status_code == 204, response.text

    def row() -> dict[str, Any]:
        return next(r for r in client.get(API).json() if r["id"] == org["id"])

    assert row()["plugin_not_installed_seats"] == 1
    assert _claim(client, org["key"], _claim_body(org["id"])).status_code == 200
    assert row()["plugin_not_installed_seats"] == 0
    assert row()["plugin_read_only_seats"] == 1


def test_plugin_missing_refuses_another_connection_and_device_tokens(
    real_client: TestClient, client: TestClient, org: dict
) -> None:
    """protects=the route stays confined: the key of this connection cannot
    report for another one, a device token cannot use the route, and a bad
    reason is 422; fails_when=a key reports for any org or a device token
    is accepted; no_claim=none beyond protects."""
    headers = {"Authorization": f"Bearer {org['key']}"}
    other = _missing("00000000-0000-4000-8000-0000000000ff")
    assert real_client.post(MISSING, headers=headers, json=other).status_code == 403
    bad = _missing(org["id"], reason="something")
    assert real_client.post(MISSING, headers=headers, json=bad).status_code == 422
    token = _claim(client, org["key"], _claim_body(org["id"])).json()["token"]
    device = {"Authorization": f"Bearer {token}"}
    assert (
        real_client.post(MISSING, headers=device, json=_missing(org["id"])).status_code
        == 403
    )


def test_plugin_missing_prunes_old_rows_and_caps_new_seats(
    real_client: TestClient,
    db_session: Session,
    org: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """protects=review of #2941: rows older than the counting window are
    deleted on the next report, and a connection at the seat cap stores no new
    seat while known seats still refresh; fails_when=ephemeral containers or a
    member with the enrollment key grow the table without bound;
    no_claim=the counting window shown in the console (test above)."""
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import update as sa_update

    from preloop.models.crud import claude_org_plugin_install as install_crud

    headers = {"Authorization": f"Bearer {org['key']}"}
    body = _missing(org["id"], host_ref=_ref("old"))
    assert real_client.post(MISSING, headers=headers, json=body).status_code == 204
    failure = models.ClaudeOrgPluginInstallFailure
    db_session.execute(
        sa_update(failure.__table__)
        .where(failure.__table__.c.host_ref == _ref("old"))
        .values(last_seen_at=datetime.now(timezone.utc) - timedelta(days=8))
    )
    db_session.commit()
    body = _missing(org["id"], host_ref=_ref("new"))
    assert real_client.post(MISSING, headers=headers, json=body).status_code == 204
    db_session.expire_all()
    refs = {row.host_ref for row in db_session.query(failure).all()}
    assert refs == {_ref("new")}

    monkeypatch.setattr(install_crud, "MAX_SEATS_PER_CONNECTION", 1)
    body = _missing(org["id"], host_ref=_ref("third"))
    assert real_client.post(MISSING, headers=headers, json=body).status_code == 204
    body = _missing(org["id"], host_ref=_ref("new"), reason="not_installed")
    assert real_client.post(MISSING, headers=headers, json=body).status_code == 204
    db_session.expire_all()
    rows = {row.host_ref: row.reason for row in db_session.query(failure).all()}
    assert rows == {_ref("new"): "not_installed"}


def test_plugin_missing_has_its_own_budget(
    real_client: TestClient,
    client: TestClient,
    org: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """protects=review of #2941: plugin-missing reports from one address are
    charged to their own budget, so they neither exhaust nor are refused by
    the claim budget; fails_when=the eleventh report from one address is 429
    or reports starve claims; no_claim=the exact limits (rate-limit docs)."""
    monkeypatch.setattr(rate_limit, "_enabled", lambda: True)
    headers = {"Authorization": f"Bearer {org['key']}"}
    codes = [
        real_client.post(
            MISSING, headers=headers, json=_missing(org["id"], host_ref=_ref(str(i)))
        ).status_code
        for i in range(12)
    ]
    assert codes == [204] * 12
    assert _claim(client, org["key"], _claim_body(org["id"])).status_code == 200
