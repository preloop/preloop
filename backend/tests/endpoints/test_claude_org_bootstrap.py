# ruff: noqa: F811 (fixtures shared from claude_org_device_support)
"""Claude organization bootstrap exchange and inventory-only runners (#2866).

Every test names its card: ``protects`` (the observable), ``fails_when`` (the
wrong result it rejects) and ``no_claim`` (what green does not prove).
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import runners as runners_endpoint
from preloop.models import models
from preloop.models.crud import (
    crud_discovery_device,
    crud_flow_runner,
    crud_user,
)
from preloop.models.models.flow_runner import INVENTORY_ONLY_SOURCE
from preloop.services import claude_org_bootstrap
from preloop.services.runner_service import (
    hash_runner_token,
    is_inventory_only_runner,
    runner_can_take_lease_now,
    runner_eligible_for_harness,
)
from tests.endpoints.claude_org_device_support import (  # noqa: F401
    _claim,
    _claim_body,
    _connect,
    _enable,
    _status,
    account_admin,
    org,
    real_client,
)

from tests.endpoints.test_claude_org_plugin_reports import REPORT, _ext, _report

BOOTSTRAP = "/api/v1/claude-org/devices/bootstrap"
FINGERPRINT = hashlib.sha256(b"synthetic-workstation").hexdigest()
USER_REF = hashlib.sha256(b"synthetic-user").hexdigest()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _exchange_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "workstation_fingerprint": FINGERPRINT,
        "user_ref": USER_REF,
        "cli_version": "1.1.0",
        "os": "darwin",
        "arch": "arm64",
        "device": {"hostname": "example-host", "os_user": "jane"},
    }
    body.update(overrides)
    return body


@pytest.fixture
def device_token(real_client: TestClient, org: dict) -> str:
    """A claimed device's cod_ token."""
    response = _claim(real_client, org["key"], _claim_body(org["id"]))
    assert response.status_code == 200, response.text
    return response.json()["token"]


def _device(db: Session, token_owner_runner_id: Any = None) -> models.ClaudeOrgDevice:
    rows = db.query(models.ClaudeOrgDevice).all()
    assert len(rows) == 1
    return rows[0]


def _org_runners(db: Session) -> list[models.FlowRunner]:
    return (
        db.query(models.FlowRunner)
        .filter(models.FlowRunner.enrollment_source == INVENTORY_ONLY_SOURCE)
        .all()
    )


def test_policy_and_exchange_create_one_inventory_runner(
    real_client: TestClient,
    db_session: Session,
    test_user: models.User,
    device_token: str,
) -> None:
    """protects=GET returns the salt and runner_allowed, POST creates one
    claude_org runner with consent never, registered by the binding key's
    owner for an unverified seat, linked to the device, with an audit row;
    fails_when=the runner can run flows, the registrant is someone else, or
    the device is not marked enrolled; no_claim=runner policy is the OSS
    default."""
    policy = real_client.get(BOOTSTRAP, headers=_auth(device_token))
    assert policy.status_code == 200, policy.text
    body = policy.json()
    assert body["runner_allowed"] is True and len(body["salt"]) >= 32
    response = real_client.post(
        BOOTSTRAP, json=_exchange_body(), headers=_auth(device_token)
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["runner_token"]
    rows = _org_runners(db_session)
    assert len(rows) == 1
    runner = rows[0]
    assert str(runner.id) == result["runner_id"]
    assert runner.flow_execution_consent == "never"
    assert runner.registered_by_user_id == test_user.id
    assert runner.token_hash == hash_runner_token(result["runner_token"])
    device = _device(db_session)
    db_session.refresh(device)
    assert device.runner_id == runner.id
    assert device.workstation_fingerprint == FINGERPRINT
    assert device.bootstrap_state == "enrolled" and device.cli_version == "1.1.0"
    assert runner.claude_org_device_id == device.id
    audit = db_session.query(models.AuditLog).filter(
        models.AuditLog.action == claude_org_bootstrap.AUDIT_EXCHANGE
    )
    assert audit.count() == 1


def test_rerun_reuses_runner_and_rotates_token(
    real_client: TestClient, db_session: Session, device_token: str
) -> None:
    """protects=a rerun (lost response, retry) keeps one runner per
    fingerprint and only the newest token works; fails_when=a second runner
    is created or the first token keeps working; no_claim=none beyond
    protects."""
    first = real_client.post(
        BOOTSTRAP, json=_exchange_body(), headers=_auth(device_token)
    ).json()
    second = real_client.post(
        BOOTSTRAP, json=_exchange_body(), headers=_auth(device_token)
    ).json()
    assert first["runner_id"] == second["runner_id"]
    assert first["runner_token"] != second["runner_token"]
    assert len(_org_runners(db_session)) == 1
    old = real_client.get(
        f"/api/v1/runners/{first['runner_id']}/discovery-policy",
        headers=_auth(first["runner_token"]),
    )
    assert old.status_code == 401
    new = real_client.get(
        f"/api/v1/runners/{second['runner_id']}/discovery-policy",
        headers=_auth(second["runner_token"]),
    )
    assert new.status_code == 200, new.text


def test_verified_seat_registers_as_member(
    real_client: TestClient,
    db_session: Session,
    test_user: models.User,
    device_token: str,
) -> None:
    """protects=a verified seat's runner is registered by the linked member;
    fails_when=the binding key's owner is used for a verified seat;
    no_claim=the member is created directly, not through a gateway request."""
    member = models.User(
        account_id=test_user.account_id,
        email="member@example.com",
        username="member-example",
        hashed_password="x",
        is_active=True,
    )
    db_session.add(member)
    db_session.flush()
    device = _device(db_session)
    device.identity_state, device.member_user_id = "verified", member.id
    db_session.commit()
    response = real_client.post(
        BOOTSTRAP, json=_exchange_body(), headers=_auth(device_token)
    )
    assert response.status_code == 200, response.text
    assert _org_runners(db_session)[0].registered_by_user_id == member.id


def test_user_runner_on_fingerprint_means_already_onboarded(
    real_client: TestClient,
    db_session: Session,
    test_user: models.User,
    device_token: str,
) -> None:
    """protects=a workstation a signed-in user already runs a runner on gets
    no second runner and no token, and the device records already_onboarded
    (criterion 9); fails_when=a claude_org runner is created or a token is
    returned; no_claim=none beyond protects."""
    user_runner = crud_flow_runner.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "registered_by_user_id": test_user.id,
            "name": "dev-laptop",
            "workstation_fingerprint": FINGERPRINT,
            "token_hash": hash_runner_token("synthetic-user-runner"),
            "capabilities": {},
            "labels": [],
        },
    )
    response = real_client.post(
        BOOTSTRAP, json=_exchange_body(), headers=_auth(device_token)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["runner_id"] == str(user_runner.id) and body["runner_token"] is None
    assert _org_runners(db_session) == []
    device = _device(db_session)
    db_session.refresh(device)
    assert device.bootstrap_state == "skipped"
    assert device.bootstrap_reason == "already_onboarded"


def test_exchange_retires_only_the_enrolling_plugin_profile(
    real_client: TestClient,
    db_session: Session,
    test_user: models.User,
    device_token: str,
    org: dict,
) -> None:
    """protects=each OS user keeps reporting until its own runner takes over;
    fails_when=exchange hides another profile's inventory or the directory
    retains a duplicate workstation after both users enroll;
    no_claim=CLI collection after the handoff.
    """
    plugin_ref = _device(db_session).plugin_device_ref
    other = _claim(
        real_client,
        org["key"],
        _claim_body(org["id"], user_ref="a" * 64, seat_email="other@example.com"),
    )
    assert other.status_code == 200, other.text
    other_token = other.json()["token"]
    for token, name in ((device_token, "first-skill"), (other_token, "second-skill")):
        report = real_client.post(
            REPORT, json=_report([_ext("skill", name)]), headers=_auth(token)
        )
        assert report.status_code == 200, report.text

    def listed_fingerprints() -> set[str]:
        rows = crud_discovery_device.directory(
            db_session, account_id=test_user.account_id
        )
        return {row["fingerprint"] for row in rows}

    def present_extensions() -> set[str]:
        rows = db_session.query(models.DiscoveredExtension).filter_by(present=True)
        return {row.extension_id for row in rows}

    assert present_extensions() == {"first-skill", "second-skill"}
    assert listed_fingerprints() == {plugin_ref}
    for token, remaining in ((device_token, {"second-skill"}), (other_token, set())):
        response = real_client.post(
            BOOTSTRAP, json=_exchange_body(), headers=_auth(token)
        )
        assert response.status_code == 200, response.text
        assert present_extensions() == remaining
        assert listed_fingerprints() == (
            {plugin_ref, FINGERPRINT} if remaining else {FINGERPRINT}
        )


def test_runner_forbidden(
    real_client: TestClient,
    db_session: Session,
    device_token: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """protects=an account whose runner policy is forbidden gets
    runner_allowed=false and a refused exchange; fails_when=a runner is
    created; no_claim=the policy provider is patched."""
    monkeypatch.setattr(
        claude_org_bootstrap,
        "resolve_runner_policy",
        lambda db, user: {"requirement": "forbidden"},
    )
    policy = real_client.get(BOOTSTRAP, headers=_auth(device_token)).json()
    assert policy["runner_allowed"] is False
    response = real_client.post(
        BOOTSTRAP, json=_exchange_body(), headers=_auth(device_token)
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "runner_forbidden"
    assert _org_runners(db_session) == []


def test_exchange_rejects_malformed_identity(
    real_client: TestClient, device_token: str
) -> None:
    """protects=the exchange takes only hex identities and known fields;
    fails_when=a free-form fingerprint or an extra field is accepted;
    no_claim=none beyond protects."""
    for body in (
        _exchange_body(workstation_fingerprint="not-hex"),
        _exchange_body(user_ref="x" * 64),
        {**_exchange_body(), "flow_execution_consent": "always"},
    ):
        response = real_client.post(BOOTSTRAP, json=body, headers=_auth(device_token))
        assert response.status_code == 422, body


def _enrolled(real_client: TestClient, device_token: str) -> dict[str, Any]:
    response = real_client.post(
        BOOTSTRAP, json=_exchange_body(), headers=_auth(device_token)
    )
    assert response.status_code == 200, response.text
    return response.json()


def _online(db: Session, runner: models.FlowRunner) -> None:
    runner.status = "online"
    runner.last_heartbeat = datetime.now(timezone.utc)
    runner.reported_concurrency = 2
    db.add(runner)
    db.commit()


def test_claude_org_runner_is_offered_no_job(
    real_client: TestClient,
    db_session: Session,
    test_user: models.User,
    device_token: str,
) -> None:
    """protects=the lease candidates exclude a claude_org runner while a user
    runner stays eligible, and the lease-now and harness checks refuse it
    (criterion 7); fails_when=an online claude_org runner, even with consent
    forced to always, is a lease candidate; no_claim=checks the candidate
    query and eligibility rules the lease uses, not a full queued-flow
    dispatch."""
    result = _enrolled(real_client, device_token)
    org_runner = crud_flow_runner.get(db_session, id=result["runner_id"])
    org_runner.flow_execution_consent = "always"
    _online(db_session, org_runner)
    user_runner = crud_flow_runner.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "registered_by_user_id": test_user.id,
            "name": "user-runner",
            "flow_execution_consent": "always",
            "token_hash": hash_runner_token("synthetic-user-runner"),
            "capabilities": {},
            "labels": [],
        },
    )
    _online(db_session, user_runner)
    matches = crud_flow_runner.find_matching(
        db_session, account_id=test_user.account_id, pool="auto"
    )
    ids = {row.id for row in matches}
    assert user_runner.id in ids and org_runner.id not in ids
    assert is_inventory_only_runner(org_runner)
    assert not runner_can_take_lease_now(
        org_runner, profile=None, agent_type=None, workspace_id=None, harness=None
    )
    ok, _, _ = runner_eligible_for_harness(
        db_session,
        org_runner,
        account_id=test_user.account_id,
        harness="claude_code",
        pinned_runner_id=org_runner.id,
    )
    assert ok is False


def test_consent_and_register_refused_for_claude_org_runner(
    client: TestClient,
    real_client: TestClient,
    db_session: Session,
    device_token: str,
) -> None:
    """protects=the consent endpoint refuses a claude_org runner (403) and a
    signed-in registration cannot take it over (409); fails_when=either
    changes the runner; no_claim=the test user is the binding key's owner,
    which is the registrant, so ownership alone would have allowed it."""
    result = _enrolled(real_client, device_token)
    response = client.patch(
        f"/api/v1/runners/{result['runner_id']}/consent",
        json={"flow_execution_consent": "always"},
    )
    assert response.status_code == 403, response.text
    response = client.post(
        "/api/v1/runners/register",
        json={"runner_id": result["runner_id"], "name": "takeover", "labels": []},
    )
    assert response.status_code == 409, response.text
    runner = crud_flow_runner.get(db_session, id=result["runner_id"])
    db_session.refresh(runner)
    assert runner.flow_execution_consent == "never"


def test_inventory_routes_follow_discovery_switch_and_offboard(
    client: TestClient,
    real_client: TestClient,
    db_session: Session,
    org: dict,
    device_token: str,
) -> None:
    """protects=a claude_org runner may use inventory routes while the
    connection has discovery on, gets 403 with it off and 410
    {"action":"offboard"} once the device is offboarding, and the offboard
    frame check agrees; fails_when=the registrant policy decides instead, or
    an offboarding device still reports; no_claim=uses the discovery-policy
    route, which shares the context with reports, content and deliveries."""
    result = _enrolled(real_client, device_token)
    url = f"/api/v1/runners/{result['runner_id']}/discovery-policy"
    headers = _auth(result["runner_token"])
    assert real_client.get(url, headers=headers).status_code == 200
    runner = crud_flow_runner.get(db_session, id=result["runner_id"])
    assert runners_endpoint._org_runner_offboarding(db_session, runner) is False

    connection = db_session.get(models.ClaudeOrgConnection, org["id"])
    connection.discovery_enabled = False
    db_session.commit()
    assert real_client.get(url, headers=headers).status_code == 403
    connection.discovery_enabled = True
    db_session.commit()

    device = _device(db_session)
    device.bootstrap_state = "offboarding"
    db_session.commit()
    response = real_client.get(url, headers=headers)
    assert response.status_code == 410
    assert response.json()["detail"] == {"action": "offboard"}
    assert runners_endpoint._org_runner_offboarding(db_session, runner) is True
    assert real_client.get(BOOTSTRAP, headers=_auth(device_token)).status_code == 410


def test_offboarded_status_revokes_runner_credential(
    real_client: TestClient, db_session: Session, device_token: str
) -> None:
    """protects=a device that confirms offboarded (or a developer's --remove)
    loses its runner credential, so a device that missed the frame removes
    itself through 401s; fails_when=the runner token still works;
    no_claim=the CLI's 401 counting is tested in the Go suite."""
    result = _enrolled(real_client, device_token)
    response = _status(real_client, device_token, "offboarded")
    assert response.status_code == 200, response.text
    probe = real_client.get(
        f"/api/v1/runners/{result['runner_id']}/discovery-policy",
        headers=_auth(result["runner_token"]),
    )
    assert probe.status_code == 401


def test_offboarded_device_leaves_no_runner_row(
    real_client: TestClient, db_session: Session, device_token: str
) -> None:
    """protects=a device that confirms offboarded leaves no offline runner
    registration behind; fails_when=the inventory runner row survives the
    offboard; no_claim=the device-side cleanup (Go suite)."""
    from preloop.models.crud import crud_flow_runner

    result = _enrolled(real_client, device_token)
    response = _status(real_client, device_token, "offboarded")
    assert response.status_code == 200, response.text
    db_session.expire_all()
    assert crud_flow_runner.get(db_session, id=result["runner_id"]) is None


def test_inventory_routes_refuse_inactive_registrant(
    real_client: TestClient,
    db_session: Session,
    test_user: models.User,
    device_token: str,
) -> None:
    """protects=inventory-only runners require an active registrant;
    fails_when=a deactivated binding-key owner can still report through a
    runner; no_claim=the discovery policy and upload routes share the same
    authorization dependency."""
    result = _enrolled(real_client, device_token)
    url = f"/api/v1/runners/{result['runner_id']}/discovery-policy"
    headers = _auth(result["runner_token"])
    assert real_client.get(url, headers=headers).status_code == 200

    crud_user.update(db_session, db_obj=test_user, obj_in={"is_active": False})

    response = real_client.get(url, headers=headers)
    assert response.status_code == 403, response.text


def test_user_runner_unaffected(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """protects=existing runners default to enrollment_source user and keep
    their consent controls; fails_when=the new column changes them;
    no_claim=none beyond protects."""
    runner = crud_flow_runner.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "registered_by_user_id": test_user.id,
            "name": "plain",
            "token_hash": hash_runner_token("synthetic-plain"),
            "capabilities": {},
            "labels": [],
        },
    )
    assert runner.enrollment_source == "user"
    assert not is_inventory_only_runner(runner)
    response = client.patch(
        f"/api/v1/runners/{runner.id}/consent",
        json={"flow_execution_consent": "always"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["enrollment_source"] == "user"
    assert crud_user.get(db_session, id=test_user.id) is not None


def test_one_machine_is_one_device_and_one_claude_code_after_bootstrap(
    real_client: TestClient,
    db_session: Session,
    test_user: models.User,
    device_token: str,
) -> None:
    """protects=after the exchange and the runner's first report, the machine
    is one reporting device with one Claude Code candidate, which keeps the
    seat's managed agent; fails_when=the plugin's observations still count
    as a second device or Claude Code is listed twice (plugin row plus the
    runner's row); no_claim=the console's own counting is EE's projection
    over these rows."""
    plugin_ref = _device(db_session).plugin_device_ref
    report = real_client.post(
        REPORT,
        json=_report([_ext("skill", "probe-skill")]),
        headers=_auth(device_token),
    )
    assert report.status_code == 200, report.text
    plugin_row = (
        db_session.query(models.DiscoveredAgentCandidate)
        .filter_by(agent_kind="claude_code")
        .one()
    )
    seat_agent = plugin_row.managed_agent_id
    result = _enrolled(real_client, device_token)
    runner_report = real_client.post(
        f"/api/v1/runners/{result['runner_id']}/discovery-reports",
        json={
            "workstation_fingerprint": FINGERPRINT,
            "candidates": [
                {"agent_kind": "claude_code", "config_path_hash": "c" * 64},
                {"agent_kind": "opencode", "config_path_hash": "d" * 64},
            ],
        },
        headers=_auth(result["runner_token"]),
    )
    assert runner_report.status_code == 202, runner_report.text
    db_session.expire_all()

    claude_rows = (
        db_session.query(models.DiscoveredAgentCandidate)
        .filter_by(account_id=test_user.account_id, agent_kind="claude_code")
        .all()
    )
    assert [
        (row.workstation_fingerprint, row.config_path_hash) for row in claude_rows
    ] == [(FINGERPRINT, "c" * 64)]
    assert claude_rows[0].managed_agent_id == seat_agent
    leftover = (
        db_session.query(models.DiscoveryObservation)
        .filter_by(account_id=test_user.account_id, workstation_fingerprint=plugin_ref)
        .count()
    )
    assert leftover == 0


def test_heartbeat_reconciles_a_linked_plugin_candidate(
    real_client: TestClient,
    db_session: Session,
    test_user: models.User,
    device_token: str,
) -> None:
    """protects=A manual heartbeat can merge pre-existing CLI and plugin candidates;
    fails_when=the same candidate is still pending twice; no_claim=synthetic
    manual report.
    """
    from preloop.models.crud import crud_api_key, discovery_review
    from tests.test_discovery_rules import save

    _, token = crud_api_key.create_runtime_key(
        db_session,
        name="Discovery reporter",
        account_id=test_user.account_id,
        user_id=test_user.id,
        scopes=["report_discovery"],
    )
    path = "/api/v1/agents/discovery-reports"
    heartbeat = {"workstation_fingerprint": FINGERPRINT}
    agent = {"agent_kind": "claude_code", "config_path_hash": "c" * 64}
    initial = real_client.post(
        path, json={**heartbeat, "candidates": [agent]}, headers=_auth(token)
    )
    assert initial.status_code == 202
    plugin = real_client.post(REPORT, json=_report([]), headers=_auth(device_token))
    assert plugin.status_code == 200
    _enrolled(real_client, device_token)
    save(db_session, test_user, extension_kinds=["agent"], include_backlog=True)
    before = discovery_review.active_keys(db_session, test_user.account_id)
    assert len(before) == 2

    response = real_client.post(path, json=heartbeat, headers=_auth(token))
    assert response.status_code == 202
    after = discovery_review.active_keys(db_session, test_user.account_id)
    assert len(after) == 1
    assert after < before


def test_org_route_enrollment_names_agent_from_bootstrap_device(
    real_client: TestClient, db_session: Session, device_token: str
) -> None:
    """protects=An older plugin can omit the host when the bootstrap CLI supplies it;
    fails_when=the bootstrap hostname is missing from the agent name;
    no_claim=fixture exchange.
    """
    result = _enrolled(real_client, device_token)
    runner_report = real_client.post(
        f"/api/v1/runners/{result['runner_id']}/discovery-reports",
        json={
            "workstation_fingerprint": FINGERPRINT,
            "candidates": [
                {"agent_kind": "claude_code", "config_path_hash": "c" * 64},
            ],
        },
        headers=_auth(result["runner_token"]),
    )
    assert runner_report.status_code == 202, runner_report.text
    agent = (
        db_session.query(models.ManagedAgent)
        .filter_by(session_source_type="claude_org_device")
        .one()
    )
    assert agent.display_name == "Claude Code on example-host"
    assert agent.name_is_default is True


def test_org_route_names_each_bootstrapped_os_user_on_one_host(
    real_client: TestClient, db_session: Session, org: dict
) -> None:
    """protects=Inventory-only runners link the candidate belonging to their own OS
    user; fails_when=a profile links to the other user's agent; no_claim=two
    synthetic exchanges.
    """
    runners = []
    for user in ("jane", "alex"):
        claim = _claim(
            real_client,
            org["key"],
            _claim_body(org["id"], user_ref=hashlib.sha256(user.encode()).hexdigest()),
        )
        assert claim.status_code == 200, claim.text
        exchange = real_client.post(
            BOOTSTRAP,
            json=_exchange_body(
                device={"hostname": "Shared.Example.com", "os_user": user}
            ),
            headers=_auth(claim.json()["token"]),
        )
        assert exchange.status_code == 200, exchange.text
        runners.append(exchange.json())

    for runner in runners:
        report = real_client.post(
            f"/api/v1/runners/{runner['runner_id']}/discovery-reports",
            json={
                "workstation_fingerprint": FINGERPRINT,
                "candidates": [
                    {"agent_kind": "claude_code", "config_path_hash": "c" * 64},
                ],
            },
            headers=_auth(runner["runner_token"]),
        )
        assert report.status_code == 202, report.text

    agents = db_session.query(models.ManagedAgent).filter_by(
        session_source_type="claude_org_device"
    )
    assert {agent.display_name for agent in agents} == {
        "Claude Code on shared",
        "Claude Code on shared (alex)",
    }
