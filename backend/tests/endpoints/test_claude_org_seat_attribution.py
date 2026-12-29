# ruff: noqa: F811 (fixtures shared from claude_org_device_support)
"""Who a Claude organization device is credited to.

When a seat's claimed email matches an active account member, that member
owns the device, its runner, its Claude Code agent and its reports, marked
``claimed`` until the identity is verified. The connecting admin is only
the fallback when no member matches. An earlier attended enrollment on the
same machine stops being credited once the machine enrolls through the
organization.

Every test names its card: ``protects`` (the observable), ``fails_when`` (the
wrong result it rejects) and ``no_claim`` (what green does not prove).
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_api_key, crud_managed_agent
from preloop.models.crud.claude_org_seat import attribute_member, connection_admin_id
from preloop.services import claude_org_devices as devices_service
from tests.endpoints.test_claude_org_bootstrap import (
    BOOTSTRAP,
    FINGERPRINT,
    _auth,
    _exchange_body,
    _org_runners,
)
from tests.endpoints.claude_org_device_support import (  # noqa: F401
    _claim,
    _claim_body,
    _connect,
    _enable,
    account_admin,
    org,
    real_client,
)

DIRECTORY = "/api/v1/agents/discovery-devices"
MEMBER_EMAIL = "member@example.com"


def _user(db: Session, account_id: Any, email: str, name: str) -> models.User:
    user = models.User(
        account_id=account_id,
        email=email,
        username=email.split("@")[0],
        full_name=name,
        hashed_password="x",
        is_active=True,
    )
    db.add(user)
    db.commit()
    return user


def _admin(db: Session) -> models.User:
    device = db.query(models.ClaudeOrgDevice).one()
    admin = db.get(models.User, connection_admin_id(db, device.connection_id))
    assert admin is not None
    return admin


def _member(db: Session, test_user: models.User) -> models.User:
    return _user(db, test_user.account_id, MEMBER_EMAIL, "Jane Doe")


def _enroll(client: TestClient, org: dict, email: str) -> dict[str, Any]:
    claim = _claim(client, org["key"], _claim_body(org["id"], seat_email=email))
    assert claim.status_code == 200, claim.text
    token = claim.json()["token"]
    response = client.post(BOOTSTRAP, json=_exchange_body(), headers=_auth(token))
    assert response.status_code == 200, response.text
    return {**response.json(), "device_token": token, "claim": claim.json()}


def _runner_report(client: TestClient, enrolled: dict[str, Any]) -> None:
    response = client.post(
        f"/api/v1/runners/{enrolled['runner_id']}/discovery-reports",
        json={
            "workstation_fingerprint": FINGERPRINT,
            "candidates": [{"agent_kind": "claude_code", "config_path_hash": "c" * 64}],
        },
        headers=_auth(enrolled["runner_token"]),
    )
    assert response.status_code == 202, response.text


def _people(client: TestClient) -> list[tuple[str, bool]]:
    response = client.get(f"{DIRECTORY}/{FINGERPRINT}")
    assert response.status_code == 200, response.text
    return [(p["email"], p["claimed"]) for p in response.json()["people"]]


def _earlier_enrollment(db: Session, owner: models.User) -> models.ManagedAgent:
    """An attended onboarding on the same machine before the org route."""
    agent = crud_managed_agent.upsert_external_agent(
        db,
        account_id=owner.account_id,
        session_source_type="cli_onboarding",
        session_source_id=f"earlier-{uuid.uuid4()}",
        agent_kind="claude_code",
        display_name="Claude Code (earlier)",
        commit=False,
    )
    agent.owner_user_id = owner.id
    earlier = datetime.now(timezone.utc) - timedelta(days=1)
    db.add(
        models.DiscoveredAgentCandidate(
            account_id=owner.account_id,
            workstation_fingerprint=FINGERPRINT,
            agent_kind="claude_code",
            config_path_hash="c" * 64,
            status="onboarded",
            managed_agent_id=agent.id,
            first_seen_at=earlier,
            last_seen_at=earlier,
        )
    )
    key, _secret = crud_api_key.create_runtime_key(
        db,
        name="earlier onboarding",
        account_id=owner.account_id,
        user_id=owner.id,
        scopes=[],
        commit=False,
    )
    db.add(
        models.DiscoveryObservation(
            account_id=owner.account_id,
            workstation_fingerprint=FINGERPRINT,
            source_ref=key.id,
            observation_id=uuid.uuid4(),
            ended_at=earlier,
            received_at=earlier,
            content_hash="e" * 64,
            evidence={"schema_version": 3},
        )
    )
    db.commit()
    return agent


def test_claimed_member_seat_registers_runner_to_member(
    real_client: TestClient,
    db_session: Session,
    test_user: models.User,
    org: dict,
) -> None:
    """protects=a seat that claimed a member's email, not yet verified, gets
    its inventory-only runner registered by that member; fails_when=the
    connecting admin is the registrant while the seat is only claimed;
    no_claim=gateway verification (covered by the verified-seat test)."""
    member = _member(db_session, test_user)
    enrolled = _enroll(real_client, org, MEMBER_EMAIL)
    assert enrolled["claim"]["identity_state"] == "claimed"
    assert enrolled["claim"]["member"] is True
    assert _org_runners(db_session)[0].registered_by_user_id == member.id


def test_directory_names_claimed_member_not_admin(
    real_client: TestClient,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    org: dict,
) -> None:
    """protects=Compliance's device people list the claimed member with
    claimed=true and leave the connecting admin out; fails_when=the admin is
    listed, the member is missing, or the claimed badge is not set;
    no_claim=the console rendering (frontend tests)."""
    _member(db_session, test_user)
    _runner_report(real_client, _enroll(real_client, org, MEMBER_EMAIL))
    assert _people(client) == [(MEMBER_EMAIL, True)]


def test_verified_member_is_not_marked_claimed(
    real_client: TestClient,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    org: dict,
) -> None:
    """protects=once the seat is verified the badge goes; fails_when=a
    verified member still shows claimed; no_claim=how verification happens."""
    member = _member(db_session, test_user)
    enrolled = _enroll(real_client, org, MEMBER_EMAIL)
    device = db_session.get(models.ClaudeOrgDevice, enrolled["claim"]["device_id"])
    assert device is not None
    device.identity_state, device.verified_via = "verified", "admin"
    db_session.commit()
    _runner_report(real_client, enrolled)
    assert _people(client) == [(member.email, False)]


def test_admin_is_the_fallback_when_no_member_matches(
    real_client: TestClient,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    org: dict,
) -> None:
    """protects=a seat whose email matches no member is credited to the
    connecting admin, without the claimed badge; fails_when=nobody is
    credited or the admin is marked claimed; no_claim=invitations."""
    enrolled = _enroll(real_client, org, "outsider@example.com")
    _runner_report(real_client, enrolled)
    admin = _admin(db_session)
    assert _org_runners(db_session)[0].registered_by_user_id == admin.id
    assert _people(client) == [(admin.email, False)]


def test_earlier_enrollment_owner_is_dropped_for_org_device(
    real_client: TestClient,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    org: dict,
) -> None:
    """protects=after the machine enrolls through the organization, its
    Claude Code row moves to the seat's agent owned by the claimed member,
    and the earlier attended enrollment's owner is no longer credited on the
    device; fails_when=the earlier owner stays listed or keeps the Claude
    Code row; no_claim=the earlier agent itself is not removed (it stays on
    the Agents page for its owner to offboard)."""
    member = _member(db_session, test_user)
    earlier_owner = _user(
        db_session, test_user.account_id, "earlier@example.com", "John Doe"
    )
    earlier_agent = _earlier_enrollment(db_session, earlier_owner)
    enrolled = _enroll(real_client, org, MEMBER_EMAIL)
    _runner_report(real_client, enrolled)
    db_session.expire_all()

    row = (
        db_session.query(models.DiscoveredAgentCandidate)
        .filter_by(workstation_fingerprint=FINGERPRINT, agent_kind="claude_code")
        .one()
    )
    agent = db_session.get(models.ManagedAgent, row.managed_agent_id)
    assert agent is not None
    assert agent.session_source_type == "claude_org_device"
    assert agent.owner_user_id == member.id
    assert db_session.get(models.ManagedAgent, earlier_agent.id) is not None
    assert _people(client) == [(MEMBER_EMAIL, True)]


def test_member_joining_later_takes_over_runner(
    real_client: TestClient,
    db_session: Session,
    test_user: models.User,
    org: dict,
) -> None:
    """protects=a device enrolled before its seat's member joined is
    re-credited to the member when they join; fails_when=the runner stays
    with the admin; no_claim=the invitation flow that calls attribution."""
    _enroll(real_client, org, MEMBER_EMAIL)
    admin = _admin(db_session)
    assert _org_runners(db_session)[0].registered_by_user_id == admin.id
    member = _member(db_session, test_user)
    attribute_member(db_session, member)
    db_session.commit()
    db_session.expire_all()
    assert _org_runners(db_session)[0].registered_by_user_id == member.id


def test_member_joining_after_a_runner_report_replaces_the_admin(
    real_client: TestClient,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    org: dict,
) -> None:
    """protects=a runner report credited the admin, then the seat's member
    joins: the directory lists only the member, without waiting for another
    report; fails_when=the admin stays listed next to the member;
    no_claim=the invitation flow that calls attribution."""
    _runner_report(real_client, _enroll(real_client, org, MEMBER_EMAIL))
    admin = _admin(db_session)
    assert _people(client) == [(admin.email, False)]
    member = _member(db_session, test_user)
    attribute_member(db_session, member)
    db_session.commit()
    db_session.expire_all()
    assert _people(client) == [(MEMBER_EMAIL, True)]


def test_runner_extension_follows_seat_owner_changes(
    real_client: TestClient,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    org: dict,
) -> None:
    """protects=the person filter follows member join and rejection offline;
    fails_when=runner evidence stays with the previous owner;
    no_claim=observations from unrelated reporting sources.
    """
    from tests.test_extension_inventory import EXTENSIONS, extension, report

    enrolled = _enroll(real_client, org, MEMBER_EMAIL)
    payload = report([extension()], at=datetime.now(timezone.utc))
    payload["workstation_fingerprint"] = FINGERPRINT
    response = real_client.post(
        f"/api/v1/runners/{enrolled['runner_id']}/discovery-reports",
        json=payload,
        headers=_auth(enrolled["runner_token"]),
    )
    assert response.status_code == 202, response.text

    def extensions_for(person: models.User) -> list[str]:
        response = client.get(EXTENSIONS, params={"person_id": str(person.id)})
        assert response.status_code == 200, response.text
        return [item["extension_id"] for item in response.json()["items"]]

    admin = _admin(db_session)
    assert extensions_for(admin) == ["reviewer@community"]
    member = _member(db_session, test_user)
    attribute_member(db_session, member)
    db_session.commit()
    assert extensions_for(member) == ["reviewer@community"]
    assert extensions_for(admin) == []

    device = db_session.get(models.ClaudeOrgDevice, enrolled["claim"]["device_id"])
    assert device is not None
    devices_service.reject_device(db_session, device=device, actor_id=test_user.id)
    db_session.commit()
    assert extensions_for(admin) == ["reviewer@community"]
    assert extensions_for(member) == []


def test_directory_owner_lookup_does_not_grow_with_devices(
    real_client: TestClient,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    org: dict,
) -> None:
    """protects=the directory resolves organization device owners in bulk;
    fails_when=each extra device adds owner queries (N+1);
    no_claim=absolute query counts of the rest of the directory."""
    from sqlalchemy import event

    _member(db_session, test_user)
    _runner_report(real_client, _enroll(real_client, org, MEMBER_EMAIL))

    def queries() -> int:
        count = 0

        def tick(*_: Any) -> None:
            nonlocal count
            count += 1

        engine = db_session.get_bind()
        event.listen(engine, "before_cursor_execute", tick)
        try:
            assert client.get(DIRECTORY).status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", tick)
        return count

    one = queries()
    for n in range(3):
        extra = _claim(
            real_client,
            org["key"],
            _claim_body(
                org["id"],
                plugin_device_ref=hashlib.sha256(f"m{n}".encode()).hexdigest(),
                seat_email=f"seat{n}@example.com",
            ),
        )
        assert extra.status_code == 200, extra.text
    assert queries() == one


def test_rejected_seat_falls_back_to_admin(
    real_client: TestClient,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    org: dict,
) -> None:
    """protects=rejecting a seat's identity takes the device back from the
    member it claimed; fails_when=the member keeps the runner or stays
    credited; no_claim=the gateway contradiction path (same function)."""
    member = _member(db_session, test_user)
    enrolled = _enroll(real_client, org, MEMBER_EMAIL)
    _runner_report(real_client, enrolled)
    device = db_session.get(models.ClaudeOrgDevice, enrolled["claim"]["device_id"])
    assert device is not None
    devices_service.reject_device(db_session, device=device, actor_id=test_user.id)
    db_session.commit()
    db_session.expire_all()
    admin = _admin(db_session)
    assert _org_runners(db_session)[0].registered_by_user_id == admin.id
    people = _people(client)
    assert (member.email, True) not in people and (member.email, False) not in people


def test_agent_owner_is_marked_claimed(
    real_client: TestClient,
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    org: dict,
) -> None:
    """protects=the agent list and agent page carry owner_claimed for an
    organization device's agent owned through a claimed seat; fails_when=the
    flag is missing or set on an ordinary agent; no_claim=rendering."""
    member = _member(db_session, test_user)
    _runner_report(real_client, _enroll(real_client, org, MEMBER_EMAIL))
    agent_id = (
        db_session.query(models.ManagedAgent.id)
        .filter_by(session_source_type="claude_org_device")
        .scalar()
    )
    response = client.get(f"/api/v1/agents/{agent_id}")
    assert response.status_code == 200, response.text
    body = response.json()
    agent = body.get("agent", body)
    assert agent["owner_user_id"] == str(member.id)
    assert agent["owner_claimed"] is True
    listed = client.get("/api/v1/agents").json()
    items = listed.get("agents", listed.get("items", listed))
    seat = next(a for a in items if a["id"] == str(agent_id))
    assert seat["owner_claimed"] is True


def test_verified_local_agent_survives_inventory_refresh(
    real_client: TestClient, db_session: Session, test_user: models.User, org: dict
) -> None:
    """protects=one profile; fails_when=inventory replaces it; no_claim=seat deletion."""
    from sqlalchemy import select
    from preloop.models.crud.agent_directory import _agent_rows

    member = _member(db_session, test_user)
    enrolled = _enroll(real_client, org, MEMBER_EMAIL)
    device = db_session.query(models.ClaudeOrgDevice).one()
    device.identity_state, device.verified_via = "verified", "admin"
    device.enrollment_os_user = "member"
    db_session.commit()
    _runner_report(real_client, enrolled)
    candidate = db_session.query(models.DiscoveredAgentCandidate).one()
    seat_id = candidate.managed_agent_id
    agent = crud_managed_agent.upsert_external_agent(
        db_session,
        account_id=member.account_id,
        session_source_type="claude_code",
        session_source_id=str(uuid.uuid4()),
        agent_kind="claude_code",
        display_name="Local Claude",
        commit=False,
    )
    agent.owner_user_id = member.id
    candidate.managed_agent_id, candidate.status = agent.id, "onboarded"
    agent.enrollment_os_user = candidate.os_user = "member"
    key, _ = crud_api_key.create_runtime_key(
        db_session,
        name="local",
        account_id=member.account_id,
        user_id=member.id,
        scopes=[],
        commit=False,
    )
    db_session.add(
        models.ManagedAgentCredential(
            account_id=member.account_id,
            managed_agent_id=agent.id,
            api_key_id=key.id,
            name="local",
            last_issued_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
    )
    db_session.commit()
    _runner_report(real_client, enrolled)
    db_session.refresh(candidate)
    assert candidate.managed_agent_id == agent.id
    assert seat_id and seat_id != agent.id
    rows = _agent_rows(member, models.ManagedAgent.account_id == member.account_id)
    assert set(db_session.scalars(select(rows.c.agent_id))) == {agent.id}
    limited = _agent_rows(member, models.ManagedAgent.id.in_([seat_id]))
    assert seat_id in db_session.scalars(select(limited.c.agent_id)).all()
    key.is_active = False
    db_session.flush()
    assert seat_id in db_session.scalars(select(rows.c.agent_id)).all()
