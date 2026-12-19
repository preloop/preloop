"""Runner discovery has reporting authority without account read authority."""

from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from preloop.api.endpoints import agent_discovery
from preloop.models import models
from preloop.models.db.session import get_db_session
from preloop.services.runner_service import hash_runner_token
from sqlalchemy.orm import Session


@pytest.fixture
def runner_api(monkeypatch: pytest.MonkeyPatch) -> tuple:
    """Serve the real auth dependency with isolated CRUD and no user login."""
    runner = SimpleNamespace(
        id=uuid4(),
        account_id=uuid4(),
        registered_by_user_id=uuid4(),
        token_hash=hash_runner_token("synthetic-runner-token"),
        workstation_fingerprint="a" * 64,
        ephemeral=False,
    )
    account = SimpleNamespace(id=runner.account_id, is_active=True, meta_data={})
    user = SimpleNamespace(
        id=runner.registered_by_user_id, account_id=account.id, is_active=True
    )
    monkeypatch.setattr(
        agent_discovery.crud_flow_runner,
        "get",
        lambda db, id: runner if id == runner.id else None,
    )
    monkeypatch.setattr(
        agent_discovery.crud_flow_runner,
        "bind_discovery_fingerprint",
        lambda db, runner_id, fingerprint: (
            fingerprint == runner.workstation_fingerprint
        ),
    )
    monkeypatch.setattr(agent_discovery.crud_account, "get", lambda db, id: account)
    monkeypatch.setattr(
        agent_discovery.crud_account,
        "lock_for_update",
        lambda db, account_id: account,
    )
    monkeypatch.setattr(agent_discovery.crud_user, "get", lambda db, id: user)
    monkeypatch.setattr(
        agent_discovery,
        "resolve_runner_policy",
        lambda db, user: {"capabilities": ["inventory"]},
    )
    monkeypatch.setattr(
        agent_discovery.crud_account_discovery_salt,
        "get_or_create",
        lambda *args, **kwargs: "b" * 64,
    )
    app = FastAPI()
    app.include_router(agent_discovery.router, prefix="/api/v1")
    app.include_router(agent_discovery.runner_router, prefix="/api/v1")
    app.dependency_overrides[get_db_session] = lambda: Mock()
    return TestClient(app), runner, account


def test_runner_can_get_only_its_reporting_policy(runner_api: tuple) -> None:
    """A runner token grants no discovery list or other device access."""
    client, runner, _ = runner_api
    headers = {"Authorization": "Bearer synthetic-runner-token"}
    response = client.get(
        f"/api/v1/runners/{runner.id}/discovery-policy", headers=headers
    )
    assert response.status_code == 200
    assert response.json()["enabled"] is True
    for path in (
        f"/api/v1/runners/{uuid4()}/discovery-policy",
        "/api/v1/agents/discovery-candidates",
        "/api/v1/agents/discovery-salt",
    ):
        assert client.get(path, headers=headers).status_code in (401, 403)


def test_runner_report_uses_ingestion_and_checks_device(
    runner_api: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reports reuse normal candidate ingestion and cannot impersonate a device."""
    client, runner, _ = runner_api
    record = Mock(return_value={"received": 0, "created": 0, "updated": 0})
    monkeypatch.setattr(agent_discovery, "record_discovery_report", record)
    url = f"/api/v1/runners/{runner.id}/discovery-reports"
    headers = {"Authorization": "Bearer synthetic-runner-token"}
    payload = {"workstation_fingerprint": "a" * 64, "candidates": []}
    assert client.post(url, json=payload, headers=headers).status_code == 202
    assert record.call_count == 1
    payload["workstation_fingerprint"] = "c" * 64
    assert client.post(url, json=payload, headers=headers).status_code == 403
    assert record.call_count == 1


def test_account_opt_out_refuses_runner_reports(runner_api: tuple) -> None:
    """Policy is enforced again on POST, including already-running collectors."""
    client, runner, account = runner_api
    account.meta_data = {"runner_discovery": {"enabled": False}}
    headers = {"Authorization": "Bearer synthetic-runner-token"}
    policy = client.get(
        f"/api/v1/runners/{runner.id}/discovery-policy", headers=headers
    ).json()
    assert policy["enabled"] is False
    assert not policy.get("salt")
    response = client.post(
        f"/api/v1/runners/{runner.id}/discovery-reports",
        headers=headers,
        json={"workstation_fingerprint": "a" * 64, "candidates": []},
    )
    assert response.status_code == 403


def test_inventory_switch_overrides_runner_reporting_policy(runner_api: tuple) -> None:
    """The account switch wins even when automatic discovery is on."""
    client, runner, account = runner_api
    account.meta_data = {
        "runner_discovery": {"enabled": True},
        "extension_inventory": False,
    }
    headers = {"Authorization": "Bearer synthetic-runner-token"}
    base = f"/api/v1/runners/{runner.id}"
    policy = client.get(base + "/discovery-policy", headers=headers).json()
    assert policy["enabled"] is False
    assert policy["salt"] is None
    response = client.post(
        base + "/discovery-reports",
        headers=headers,
        json={"workstation_fingerprint": "a" * 64, "candidates": []},
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "extension_inventory_disabled"


def test_revoked_token_and_missing_inventory_capability(
    runner_api: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Capabilities and credential rotation are checked on every request."""
    client, runner, _ = runner_api
    url = f"/api/v1/runners/{runner.id}/discovery-policy"
    headers = {"Authorization": "Bearer synthetic-runner-token"}
    monkeypatch.setattr(
        agent_discovery,
        "resolve_runner_policy",
        lambda db, user: {"capabilities": ["flows"]},
    )
    assert client.get(url, headers=headers).status_code == 403
    runner.token_hash = hash_runner_token("rotated-runner-token")
    assert client.get(url, headers=headers).status_code == 401
    assert client.put(
        "/api/v1/account/runner-discovery", headers=headers, json={"enabled": False}
    ).status_code in (401, 403)


def test_policy_bounds() -> None:
    """Account policy accepts one hour through seven days or device defaults."""
    from pydantic import ValidationError

    for seconds in (3599, 604801):
        with pytest.raises(ValidationError):
            agent_discovery.RunnerDiscoveryPolicy(interval_seconds=seconds)
    for seconds in (3600, 86400, 604800, None):
        assert (
            agent_discovery.RunnerDiscoveryPolicy(
                interval_seconds=seconds
            ).interval_seconds
            == seconds
        )


def test_runner_reports_preserve_first_seen_and_evaluate_findings(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later installed agent is new; an old agent keeps its first observation."""
    from datetime import datetime, timedelta

    from preloop.models.crud import crud_discovered_agent_candidate, crud_flow_runner
    from preloop.models.crud import discovered_agent_candidate as candidate_crud

    runner = crud_flow_runner.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "registered_by_user_id": test_user.id,
            "name": "fixture-device",
            "token_hash": hash_runner_token("fixture-token"),
            "workstation_fingerprint": "a" * 64,
        },
    )
    monkeypatch.setattr(
        agent_discovery,
        "resolve_runner_policy",
        lambda db, user: {"capabilities": ["inventory"]},
    )
    emit = Mock()
    evaluate = Mock()
    monkeypatch.setattr(agent_discovery, "emit_agent_discovered", emit)
    monkeypatch.setattr(agent_discovery, "evaluate_fleet_findings", evaluate)
    app = FastAPI()
    app.include_router(agent_discovery.router, prefix="/api/v1")
    app.include_router(agent_discovery.runner_router, prefix="/api/v1")
    app.dependency_overrides[get_db_session] = lambda: db_session
    client = TestClient(app)
    url = f"/api/v1/runners/{runner.id}/discovery-reports"
    headers = {"Authorization": "Bearer fixture-token"}
    first = datetime(2026, 11, 1)
    monkeypatch.setattr(candidate_crud, "utc_now_naive", lambda: first)
    old = {"agent_kind": "cursor", "config_path_hash": "1" * 64}
    payload = {"workstation_fingerprint": "a" * 64, "candidates": [old]}
    assert client.post(url, headers=headers, json=payload).json()["created"] == 1
    later = first + timedelta(days=1)
    monkeypatch.setattr(candidate_crud, "utc_now_naive", lambda: later)
    old["enrolled"] = True
    payload["candidates"].append({"agent_kind": "codex", "config_path_hash": "2" * 64})
    response = client.post(url, headers=headers, json=payload)
    assert response.status_code == 202
    assert response.json() == {"received": 2, "created": 1, "updated": 1}
    rows = crud_discovered_agent_candidate.list_for_account(
        db_session, account_id=test_user.account_id
    ).items
    by_kind = {row.agent_kind: row for row in rows}
    db_session.expire_all()
    assert by_kind["cursor"].first_seen_at == first
    assert by_kind["cursor"].last_seen_at == later
    assert by_kind["cursor"].reported_enrolled is True
    assert by_kind["codex"].first_seen_at == later
    assert emit.call_count == 2
    assert evaluate.call_count == 2


def test_account_policy_persists_without_replacing_other_settings(
    db_session: Session, test_user: models.User
) -> None:
    """The account opt-out survives reads and preserves unrelated metadata."""
    from preloop.models.crud import crud_account

    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    crud_account.update(
        db_session,
        db_obj=account,
        obj_in={"meta_data": {"unrelated": {"enabled": True}}},
    )
    crud_account.set_runner_discovery_policy(
        db_session,
        account_id=account.id,
        policy={"enabled": False, "interval_seconds": 3600},
    )
    db_session.expire_all()
    saved = crud_account.get(db_session, id=account.id)
    assert saved is not None
    assert saved.meta_data["unrelated"] == {"enabled": True}
    assert agent_discovery._runner_discovery_policy(saved).enabled is False
    assert agent_discovery._runner_discovery_policy(saved).interval_seconds == 3600


def test_runner_content_routes_are_device_bound(
    runner_api: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A runner can upload its content but has no content read authority."""
    from preloop.api.endpoints import extension_content

    client, runner, account = runner_api
    client.app.include_router(extension_content.router, prefix="/api/v1")
    client.app.include_router(extension_content.runner_router, prefix="/api/v1")
    headers = {"Authorization": "Bearer synthetic-runner-token"}
    store = Mock(return_value={"stored": 0, "kept": 0, "rejected": []})
    monkeypatch.setattr(
        extension_content, "store_collected_content", store, raising=False
    )
    payload = {
        "workstation_fingerprint": "a" * 64,
        "redaction_rules": "fixture",
        "items": [
            {
                "extension_kind": "skill",
                "content_hash": "sha256:" + "a" * 64,
                "withheld": "excluded",
            }
        ],
    }
    path = f"/api/v1/runners/{runner.id}/extension-content"
    assert client.post(path, headers=headers, json=payload).status_code == 200
    assert store.call_count == 1
    payload["workstation_fingerprint"] = "c" * 64
    assert client.post(path, headers=headers, json=payload).status_code == 403
    assert (
        client.post(
            path.replace(str(runner.id), str(uuid4())), headers=headers, json=payload
        ).status_code
        == 401
    )
    assert client.get(
        "/api/v1/agents/extension-content/skill/sha256:" + "a" * 64, headers=headers
    ).status_code in (401, 403)
    account.meta_data = {"runner_discovery": {"enabled": False}}
    payload["workstation_fingerprint"] = "a" * 64
    assert client.post(path, headers=headers, json=payload).status_code == 403
    assert store.call_count == 1


def test_runner_missing_content_query_only_uses_its_reported_hashes(
    runner_api: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hash negotiation cannot reveal another device's content presence."""
    from preloop.api.endpoints import extension_content

    client, runner, _ = runner_api
    client.app.include_router(extension_content.router, prefix="/api/v1")
    client.app.include_router(extension_content.runner_router, prefix="/api/v1")
    headers = {"Authorization": "Bearer synthetic-runner-token"}
    own_hash, other_hash = "sha256:" + "1" * 64, "sha256:" + "2" * 64
    reported = Mock(return_value={("skill", own_hash)})
    query = Mock(return_value={"collect": True, "missing": [], "retention_days": 90})
    monkeypatch.setattr(
        extension_content.crud_extension_content, "reported_pairs", reported
    )
    monkeypatch.setattr(
        extension_content, "query_collected_content", query, raising=False
    )
    response = client.post(
        f"/api/v1/runners/{runner.id}/extension-content/missing",
        headers=headers,
        json={
            "items": [
                {"extension_kind": "skill", "content_hash": value}
                for value in (own_hash, other_hash)
            ]
        },
    )
    assert response.status_code == 200
    assert (
        reported.call_args.kwargs["workstation_fingerprint"]
        == runner.workstation_fingerprint
    )
    assert [item.content_hash for item in query.call_args.args[0].items] == [own_hash]


def test_production_app_accepts_runner_credentials(
    runner_api: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Production routing must not apply user authentication to runner routes."""
    from preloop.api.app import create_app
    from preloop.api.endpoints import extension_content

    _, runner, _ = runner_api
    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: Mock()
    monkeypatch.setattr(
        agent_discovery,
        "record_discovery_report",
        Mock(return_value={"received": 0, "created": 0, "updated": 0}),
    )
    monkeypatch.setattr(
        extension_content.crud_extension_content,
        "reported_pairs",
        Mock(return_value=set()),
    )
    monkeypatch.setattr(
        extension_content,
        "query_collected_content",
        Mock(return_value={"collect": True, "missing": [], "retention_days": 90}),
    )
    client = TestClient(app)
    headers = {"Authorization": "Bearer synthetic-runner-token"}
    base = f"/api/v1/runners/{runner.id}"
    assert client.get(base + "/discovery-policy", headers=headers).status_code == 200
    assert (
        client.post(
            base + "/discovery-reports",
            headers=headers,
            json={"workstation_fingerprint": "a" * 64, "candidates": []},
        ).status_code
        == 202
    )
    assert (
        client.post(
            base + "/extension-content/missing", headers=headers, json={"items": []}
        ).status_code
        == 200
    )
    schema = app.openapi()
    for path, method in (
        ("discovery-policy", "get"),
        ("discovery-reports", "post"),
        ("extension-content/missing", "post"),
        ("extension-content", "post"),
    ):
        assert schema["paths"]["/api/v1/runners/{runner_id}/" + path][method].get(
            "security"
        ) == [{"runnerToken": []}]


def test_discovery_failure_heartbeat_preserves_clears_and_rejects_private_text() -> (
    None
):
    """A rejected report updates its runner row until an explicit recovery."""
    from preloop.api.endpoints.runners import _merge_discovery_failure

    capabilities: dict = {"docker_available": True}
    failure = {
        "reason": "Evidence application must match a reported candidate",
        "http_status": 422,
        "next_attempt": "2026-11-01T00:01:00Z",
    }
    heartbeat = {"discovery_failure": failure}
    assert _merge_discovery_failure(capabilities, heartbeat)
    assert capabilities["discovery_failure"] == failure
    for message in (
        {},
        heartbeat,
        {"discovery_failure": {**failure, "reason": "private text"}},
        {"discovery_failure": {**failure, "next_attempt": "invalid"}},
    ):
        assert not _merge_discovery_failure(capabilities, message)
        assert capabilities["discovery_failure"] == failure
    assert _merge_discovery_failure(capabilities, {"discovery_failure": None})
    assert capabilities == {"docker_available": True}


def test_runner_delivery_report_is_bound_to_its_device(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bind the runner credential to one device and one durable event."""
    from datetime import UTC, datetime

    from preloop.api.endpoints import extension_policy
    from preloop.models.crud import crud_flow_runner, device_evidence, extension_receipt

    runner = crud_flow_runner.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "registered_by_user_id": test_user.id,
            "name": "fixture-device",
            "token_hash": hash_runner_token("synthetic-runner-token"),
            "workstation_fingerprint": "a" * 64,
        },
    )
    monkeypatch.setattr(
        agent_discovery,
        "resolve_runner_policy",
        lambda db, user: {"capabilities": ["inventory"]},
    )
    app = FastAPI()
    app.include_router(extension_policy.runner_router, prefix="/api/v1")
    app.dependency_overrides[get_db_session] = lambda: db_session
    client = TestClient(app)
    url = f"/api/v1/runners/{runner.id}/extension-enforcement/deliveries"
    headers = {"Authorization": "Bearer synthetic-runner-token"}
    report = {
        "platform": "linux",
        "state": "not_delivered",
        "reason": "locked",
        "event_id": str(uuid4()),
        "observed_at": datetime.now(UTC).isoformat(),
    }
    other = client.post(
        url, json={**report, "workstation_fingerprint": "b" * 64}, headers=headers
    )
    assert other.status_code == 403
    own = client.post(
        url,
        json={**report, "workstation_fingerprint": runner.workstation_fingerprint},
        headers=headers,
    )
    assert own.status_code == 200, own.text
    duplicate = client.post(
        url,
        json={**report, "workstation_fingerprint": runner.workstation_fingerprint},
        headers=headers,
    )
    assert duplicate.status_code == 200 and duplicate.json() == own.json()
    (receipt,) = extension_receipt.page(
        db_session, account_id=test_user.account_id, agent_kind="claude_code"
    )
    assert receipt.workstation_fingerprint == runner.workstation_fingerprint
    assert receipt.source == "runner" and receipt.runner_id == runner.id
    assert receipt.reported_by_user_id is None
    proof = device_evidence.read(
        db_session,
        test_user,
        "a" * 64,
        hashes={},
        revision=0,
        manage=True,
        roster=False,
    )
    assert proof["history"][0]["source"] == "Runner"
    assert proof["history"][0]["current_report"] and proof["runtime"] is None
    anonymous = client.post(
        url, json={**report, "workstation_fingerprint": runner.workstation_fingerprint}
    )
    assert anonymous.status_code == 401


def test_runner_reads_the_device_overlay_with_its_own_credential(
    runner_api: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A runner (including an org-bootstrapped one) can read its overlay."""
    from preloop.api.endpoints import extension_policy
    from preloop.schemas.extension_policy import DeviceOverlay

    client, runner, account = runner_api
    client.app.include_router(extension_policy.runner_router, prefix="/api/v1")
    asked: list[tuple[object, str]] = []

    def overlay(db: object, acct: object, platform: str) -> DeviceOverlay:
        asked.append((acct, platform))
        return DeviceOverlay(
            action="remove",
            platform=platform,
            target_path="/etc/claude-code/managed-settings.d/preloop.json",
            reason="off",
        )

    monkeypatch.setattr(extension_policy, "_device_overlay", overlay)
    url = f"/api/v1/runners/{runner.id}/extension-enforcement/device-overlay"
    ok = client.get(
        url + "?platform=linux",
        headers={"Authorization": "Bearer synthetic-runner-token"},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["action"] == "remove"
    assert asked == [(account, "linux")]
    assert client.get(url + "?platform=linux").status_code == 401


def test_discovery_status_heartbeat_is_bounded_and_clearable() -> None:
    """The runner view shows last success, next attempt and covered scope."""
    from preloop.api.endpoints.runners import _merge_discovery_status

    capabilities: dict = {"docker_available": True}
    status = {
        "result": "reported",
        "last_success": "2026-11-01T00:00:00Z",
        "next_attempt": "2026-11-02T00:10:00Z",
        "interval_seconds": 86400,
        "trigger": "change",
        "coverage": {
            "profiles": "current",
            "project_roots": 2,
            "partial_kinds": ["skill"],
        },
    }
    assert _merge_discovery_status(capabilities, {"discovery_status": status})
    assert capabilities["discovery_status"] == status
    for message in (
        {},
        {"discovery_status": status},
        {"discovery_status": {**status, "result": "private text"}},
        {"discovery_status": {**status, "trigger": "/home/user/project"}},
        {"discovery_status": {**status, "coverage": {"profiles": "x"}}},
        {"discovery_status": {**status, "unexpected": 1}},
    ):
        assert not _merge_discovery_status(capabilities, message)
        assert capabilities["discovery_status"] == status
    assert _merge_discovery_status(capabilities, {"discovery_status": None})
    assert capabilities == {"docker_available": True}
