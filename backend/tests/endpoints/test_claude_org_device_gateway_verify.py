"""Gateway verification of plugin-claimed devices (issue #2864, criterion 7).

Anthropic's profile endpoint and the upstream call are mocked through the
helpers of the seat gateway suite; no network.
"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_api_key, crud_claude_org_device
from preloop.services.gateway_claude_seat_auth import SeatProfile
from tests.endpoints.test_anthropic_gateway_claude_seat import (  # noqa: F401
    ORG,
    SEAT_TOKEN,
    StubProfiles,
    _call,
    _connect,
    account_admin,
    profiles,
)
from tests.endpoints.claude_org_device_support import _claim, _claim_body, _status
from tests.endpoints.test_claude_org_plugin_reports import REPORT, _ext, _report

API = "/api/v1/account/claude-org-connections"
SESSION = "5f0c2a8e-0000-4000-8000-000000000001"


def _enrolled(
    client: TestClient, db_session: Session, user: models.User, email: str | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    connection = _connect(client, db_session, user)
    key = client.patch(
        f"{API}/{connection['id']}", json={"discovery_enabled": True}
    ).json()["enrollment_key"]
    claimed = _claim(
        client, key, _claim_body(connection["id"], seat_email=email, session_id=SESSION)
    ).json()
    return connection, claimed


def test_same_session_and_email_verifies_via_gateway(
    client,
    db_session,
    test_user,
    profiles,  # noqa: F811 (imported fixture)
) -> None:
    """protects=criterion 7: a routed request with a validated seat token and the
    claimed session id, for the same email, sets verified via gateway;
    fails_when=the device stays claimed or is verified by another path;
    no_claim=Anthropic's real profile endpoint (stubbed)."""
    connection, claimed = _enrolled(client, db_session, test_user, test_user.email)
    profiles.profiles[SEAT_TOKEN] = SeatProfile("acct-1", test_user.email, ORG)
    response, _, _ = _call(
        client, connection=connection, **{"X-Claude-Code-Session-Id": SESSION}
    )
    assert response.status_code == 200, response.text
    device = crud_claude_org_device.get(db_session, id=claimed["device_id"])
    db_session.refresh(device)
    assert device.identity_state == "verified"
    assert device.verified_via == "gateway"
    assert device.member_user_id == test_user.id


def test_same_session_other_email_rejects_and_kills_token(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    profiles: StubProfiles,  # noqa: F811 (imported fixture)
) -> None:
    """protects=criterion 7: the same session id with a different seat email
    sets rejected and the device token stops working, while the model request
    itself is served; fails_when=the contradiction verifies or is ignored;
    no_claim=Anthropic's real profile endpoint (stubbed)."""
    connection, claimed = _enrolled(client, db_session, test_user, test_user.email)
    assert client.post(
        REPORT,
        headers={"Authorization": f"Bearer {claimed['token']}"},
        json=_report([_ext("skill", "example")]),
    ).is_success
    owners = (
        models.ManagedAgent.owner_user_id,
        models.DiscoveryObservation.owner_user_id,
        models.DiscoveryDevice.reported_by_user_id,
    )
    assert all(
        db_session.scalars(select(field)).one() == test_user.id for field in owners
    )
    profiles.profiles[SEAT_TOKEN] = SeatProfile("acct-1", "other@example.com", ORG)
    response, _, _ = _call(
        client, connection=connection, **{"X-Claude-Code-Session-Id": SESSION}
    )
    assert response.status_code == 200, response.text
    device = crud_claude_org_device.get(db_session, id=claimed["device_id"])
    db_session.refresh(device)
    assert device.identity_state == "rejected"
    assert device.member_user_id is None
    assert all(db_session.scalars(select(field)).one() is None for field in owners)
    assert _status(client, claimed["token"], "running").status_code == 401
    old = crud_api_key.get_by_key(db_session, key=claimed["token"])
    db_session.refresh(old)
    assert old.is_active is False


def test_claim_without_email_is_not_rejected_by_gateway(
    client,
    db_session,
    test_user,
    profiles,  # noqa: F811 (imported fixture)
) -> None:
    """protects=a device claimed without a seat email stays claimed when a routed
    request carries its session id: a missing email is unknown, not a
    contradiction; fails_when=the device is rejected and its token killed;
    no_claim=Anthropic's real profile endpoint (stubbed)."""
    connection, claimed = _enrolled(client, db_session, test_user, None)
    profiles.profiles[SEAT_TOKEN] = SeatProfile("acct-1", test_user.email, ORG)
    response, _, _ = _call(
        client, connection=connection, **{"X-Claude-Code-Session-Id": SESSION}
    )
    assert response.status_code == 200, response.text
    device = crud_claude_org_device.get(db_session, id=claimed["device_id"])
    db_session.refresh(device)
    assert device.identity_state == "claimed"
    assert _status(client, claimed["token"], "running").status_code == 200


def test_request_without_matching_session_changes_nothing(
    client,
    db_session,
    test_user,
    profiles,  # noqa: F811 (imported fixture)
) -> None:
    """protects=only the claimed session verifies; fails_when=any routed request
    from the seat verifies every device of the email;
    no_claim=none beyond protects."""
    connection, claimed = _enrolled(client, db_session, test_user, test_user.email)
    profiles.profiles[SEAT_TOKEN] = SeatProfile("acct-1", test_user.email, ORG)
    response, _, _ = _call(
        client, connection=connection, **{"X-Claude-Code-Session-Id": "other-session"}
    )
    assert response.status_code == 200, response.text
    no_header, _, _ = _call(client, connection=connection)
    assert no_header.status_code == 200
    device = crud_claude_org_device.get(db_session, id=claimed["device_id"])
    db_session.refresh(device)
    assert device.identity_state == "claimed"
