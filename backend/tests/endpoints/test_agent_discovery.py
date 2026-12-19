"""Opt-in discovery reporting: salt, report, dedupe, purge, permission, link.

The privacy contract is tested through the request schema: a report can
only carry salted hashes and a few enumerated fields, so a hostname, clear
path or MCP URL is a 422, never a stored row.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from preloop.api.auth.jwt import get_current_active_user
from preloop.api.auth.key_scopes import (
    api_key_allowed_on_channel,
    enforce_api_key_route_scope,
    is_device_scoped_api_key,
)
from preloop.api.endpoints import agent_discovery
from preloop.models import models
from preloop.models.crud import (
    crud_api_key,
    crud_audit_log,
    crud_discovered_agent_candidate,
    crud_discovery_device,
    crud_expected_device,
    crud_user,
    discovery_rule,
)
from preloop.models.crud.discovered_agent_candidate import (
    CONSOLE_LIST_LIMIT,
    ReportedCandidate,
    utc_now_naive,
)
from preloop.models.models.discovered_agent_candidate import DiscoveredAgentCandidate
from preloop.models.models.webhook_endpoint import (
    SOURCE_ACCOUNT,
    WebhookDelivery,
    WebhookEndpoint,
)
from preloop.plugins import account_hooks
from preloop.services.event_webhooks.events import (
    EVENT_AGENT_DISCOVERED,
    EVENT_TYPES_V1,
    deterministic_event_id,
)
from preloop.services.event_webhooks.signing import generate_secret, secret_hint
from preloop.utils.encryption import encrypt_value
from sqlalchemy.orm import Session
from starlette.requests import Request

REPORTS = "/api/v1/agents/discovery-reports"
SALT = "/api/v1/agents/discovery-salt"
CANDIDATES = "/api/v1/agents/discovery-candidates"
INVENTORY_SETTINGS = "/api/v1/account/extension-inventory/settings"


def _hmac(salt: str, value: str) -> str:
    return hmac.new(salt.encode(), value.encode(), hashlib.sha256).hexdigest()


def _report(fingerprint: str, *candidates: dict) -> dict:
    return {
        "workstation_fingerprint": fingerprint,
        "cli_version": "0.18.0",
        "os": "darwin",
        "candidates": list(candidates),
    }


def _candidate(kind: str = "cursor", path_hash: str = "a" * 64, **extra) -> dict:
    return {
        "agent_kind": kind,
        "config_path_hash": path_hash,
        "mcp_server_count": 2,
        "enrolled": False,
        **extra,
    }


@pytest.fixture
def webhook_endpoint(db_session, test_user):
    endpoint = WebhookEndpoint(
        account_id=test_user.account_id,
        url="https://example.com/hook",
        secret_encrypted=encrypt_value(generate_secret()),
        secret_hint=secret_hint(generate_secret()),
        event_types=[EVENT_AGENT_DISCOVERED],
        active=True,
        source=SOURCE_ACCOUNT,
    )
    db_session.add(endpoint)
    db_session.flush()
    return endpoint


def _discovered_deliveries(db_session, account_id):
    return [
        row
        for row in db_session.query(WebhookDelivery)
        .filter(WebhookDelivery.account_id == account_id)
        .all()
        if row.event_type == EVENT_AGENT_DISCOVERED
    ]


def test_event_is_in_the_v1_catalogue():
    assert EVENT_AGENT_DISCOVERED in EVENT_TYPES_V1


def test_salt_is_issued_once_and_stable(client):
    first = client.get(SALT)
    assert first.status_code == 200
    body = first.json()
    assert len(body["salt"]) == 64
    assert body["algorithm"] == "hmac-sha256"
    assert body["retention_days"] == 90
    assert client.get(SALT).json()["salt"] == body["salt"]


def test_inventory_switch_blocks_old_collectors_and_keeps_history(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Existing accounts collect by default and opt-out is audited once."""
    assert client.get(INVENTORY_SETTINGS).json() == {"collect_enabled": True}
    assert client.get(SALT).json()["inventory_enabled"] is True
    previous = _report("b" * 64, _candidate())
    assert client.post(REPORTS, json=previous).status_code == 202
    observed = client.get(CANDIDATES).json()

    for _ in range(2):
        response = client.put(INVENTORY_SETTINGS, json={"collect_enabled": False})
        assert response.status_code == 200
        assert response.json() == {"collect_enabled": False}
    assert client.get(SALT).json()["inventory_enabled"] is False
    denied = client.post(REPORTS, json=previous)
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "extension_inventory_disabled"
    content = "/api/v1/agents/extension-content"
    for path, body in (
        (content + "/missing", {"items": []}),
        (
            content,
            {
                "workstation_fingerprint": "b" * 64,
                "redaction_rules": "fixture",
                "items": [
                    {
                        "extension_kind": "skill",
                        "content_hash": "sha256:" + "a" * 64,
                        "withheld": "excluded",
                    }
                ],
            },
        ),
    ):
        denied = client.post(path, json=body)
        assert denied.status_code == 403
        assert denied.json()["detail"]["code"] == "extension_inventory_disabled"
    assert client.get(CANDIDATES).json() == observed

    logs = crud_audit_log.get_multi(
        db_session,
        account_id=test_user.account_id,
        action="extension_inventory.settings_updated",
    )
    assert len(logs) == 1
    assert logs[0].user_id == test_user.id
    assert logs[0].details == {
        "changed": {"collect_enabled": {"from": True, "to": False}}
    }
    assert client.put(INVENTORY_SETTINGS, json={"collect_enabled": True}).is_success
    assert client.post(REPORTS, json=previous).status_code == 202


def test_inventory_switch_requires_manage_account(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The account authorizer may allow inventory reads and deny changes."""

    def authorize(
        ctx: account_hooks.AuthorizationContext, action: str, resource: object
    ) -> account_hooks.Decision:
        return account_hooks.Decision("deny" if action == "manage_account" else "allow")

    monkeypatch.setattr(account_hooks, "_authorizer", authorize)
    assert client.get(INVENTORY_SETTINGS).json() == {"collect_enabled": True}
    assert (
        client.put(INVENTORY_SETTINGS, json={"collect_enabled": False}).status_code
        == 403
    )
    assert client.get(INVENTORY_SETTINGS).json() == {"collect_enabled": True}


def test_new_candidate_emits_agent_discovered_once(
    client, db_session, test_user, webhook_endpoint
):
    salt = client.get(SALT).json()["salt"]
    fingerprint = _hmac(salt, "machine-id-1")
    response = client.post(
        REPORTS, json=_report(fingerprint, _candidate(agent_version="1.2.3"))
    )
    assert response.status_code == 202
    assert response.json() == {"received": 1, "created": 1, "updated": 0}

    rows = crud_discovered_agent_candidate.list_for_account(
        db_session, account_id=test_user.account_id
    ).items
    assert len(rows) == 1
    row = rows[0]
    assert row.status == "new"
    assert row.workstation_fingerprint == fingerprint

    deliveries = _discovered_deliveries(db_session, test_user.account_id)
    assert len(deliveries) == 1
    assert deliveries[0].event_id == deterministic_event_id(
        f"{EVENT_AGENT_DISCOVERED}:{row.id}"
    )
    data = deliveries[0].payload["data"]
    assert data["candidate_id"] == str(row.id)
    assert data["agent_kind"] == "cursor"
    assert data["agent_version"] == "1.2.3"
    assert set(data) == {
        "candidate_id",
        "agent_kind",
        "agent_version",
        "workstation_fingerprint",
        "config_path_hash",
        "mcp_server_count",
        "enrolled",
        "os_family",
        "status",
        "first_seen_at",
    }


def test_rereport_updates_last_seen_only_and_emits_nothing(
    client, db_session, test_user, webhook_endpoint
):
    fingerprint = "b" * 64
    assert client.post(REPORTS, json=_report(fingerprint, _candidate())).status_code
    row = crud_discovered_agent_candidate.list_for_account(
        db_session, account_id=test_user.account_id
    ).items[0]
    # Age the row so the bump is visible.
    earlier = row.last_seen_at - timedelta(days=3)
    row.last_seen_at = earlier
    row.first_seen_at = earlier
    db_session.commit()

    again = client.post(
        REPORTS,
        json=_report(
            fingerprint, _candidate(mcp_server_count=9, agent_version="9.9.9")
        ),
    )
    assert again.json() == {"received": 1, "created": 0, "updated": 1}

    rows = crud_discovered_agent_candidate.list_for_account(
        db_session, account_id=test_user.account_id
    ).items
    assert len(rows) == 1
    db_session.refresh(rows[0])
    assert rows[0].last_seen_at > earlier
    assert rows[0].first_seen_at == earlier
    assert rows[0].mcp_server_count == 2
    assert rows[0].agent_version is None
    assert len(_discovered_deliveries(db_session, test_user.account_id)) == 1


def test_distinct_key_parts_make_distinct_candidates(client, db_session, test_user):
    response = client.post(
        REPORTS,
        json=_report(
            "c" * 64,
            _candidate("cursor", "1" * 64),
            _candidate("cursor", "2" * 64),
            _candidate("claude_code", "1" * 64),
            _candidate("cursor", "1" * 64),
        ),
    )
    assert response.json() == {"received": 3, "created": 3, "updated": 0}
    client.post(REPORTS, json=_report("d" * 64, _candidate("cursor", "1" * 64)))
    assert (
        len(
            crud_discovered_agent_candidate.list_for_account(
                db_session, account_id=test_user.account_id
            ).items
        )
        == 4
    )


@pytest.mark.parametrize(
    "payload",
    [
        # Clear values where only hashes belong.
        _report("my-laptop.example.com", _candidate()),
        _report("e" * 64, _candidate(path_hash="/Users/jane/.cursor/mcp.json")),
        # Fields the privacy rules forbid have nowhere to go.
        {**_report("e" * 64, _candidate()), "hostname": "laptop"},
        {**_report("e" * 64, _candidate()), "username": "jane"},
        _report("e" * 64, _candidate(mcp_servers=["https://example.com/mcp"])),
        _report("e" * 64, _candidate(env={"API_KEY": "secret"})),
        _report("e" * 64, _candidate(agent_version="1.0 /home/jane")),
        {**_report("e" * 64, _candidate()), "os": "Darwin 23.1 jane-mbp"},
    ],
)
def test_report_rejects_anything_but_hashes_and_enums(client, payload):
    assert client.post(REPORTS, json=payload).status_code == 422


def test_purge_removes_candidates_unseen_for_90_days(db_session, test_user):
    now = utc_now_naive()
    crud_discovered_agent_candidate.record_report(
        db_session,
        account_id=test_user.account_id,
        workstation_fingerprint="f" * 64,
        os_family="linux",
        cli_version="0.18.0",
        candidates=[
            ReportedCandidate(agent_kind="stale", config_path_hash="1" * 64),
            ReportedCandidate(agent_kind="edge", config_path_hash="2" * 64),
            ReportedCandidate(agent_kind="fresh", config_path_hash="3" * 64),
        ],
        now=now,
    )
    db_session.commit()
    ages = {"stale": 91, "edge": 89, "fresh": 0}
    for row in crud_discovered_agent_candidate.list_for_account(
        db_session, account_id=test_user.account_id
    ).items:
        row.last_seen_at = now - timedelta(days=ages[row.agent_kind])
    db_session.commit()

    deleted = crud_discovered_agent_candidate.purge_stale(
        db_session, now=now, account_id=test_user.account_id
    )
    assert deleted == 1
    kinds = {
        row.agent_kind
        for row in crud_discovered_agent_candidate.list_for_account(
            db_session, account_id=test_user.account_id
        ).items
    }
    assert kinds == {"edge", "fresh"}


def test_purge_keeps_onboarded_device_links(client, db_session, test_user):
    """An agent's device link must not expire while the agent exists."""
    client.post(
        "/api/v1/auth/runtime-sessions/token",
        json={
            "session_source_type": "claude_code",
            "session_source_id": "workspace-purge-link",
            "runtime_principal_name": "Claude Code Workspace",
        },
    )
    agent = client.get("/api/v1/agents").json()["items"][0]
    now = utc_now_naive()
    crud_discovered_agent_candidate.link_onboarded(
        db_session,
        account_id=test_user.account_id,
        workstation_fingerprint="e" * 64,
        agent_kind=agent["agent_kind"],
        managed_agent_id=agent["id"],
        config_path_hash="4" * 64,
        now=now,
    )
    crud_discovered_agent_candidate.record_report(
        db_session,
        account_id=test_user.account_id,
        workstation_fingerprint="e" * 64,
        os_family="linux",
        cli_version="0.18.0",
        candidates=[ReportedCandidate(agent_kind="orphan", config_path_hash="5" * 64)],
        now=now,
    )
    db_session.commit()
    for row in crud_discovered_agent_candidate.list_for_account(
        db_session, account_id=test_user.account_id
    ).items:
        row.last_seen_at = now - timedelta(days=200)
        if row.agent_kind == "orphan":
            # Onboarded once, agent since deleted (FK set the link to NULL).
            row.status = "onboarded"
    db_session.commit()

    deleted = crud_discovered_agent_candidate.purge_stale(
        db_session, now=now, account_id=test_user.account_id
    )
    assert deleted == 1
    remaining = crud_discovered_agent_candidate.list_for_account(
        db_session, account_id=test_user.account_id
    ).items
    assert [str(row.managed_agent_id) for row in remaining] == [agent["id"]]


def test_purge_sweeper_pass_uses_the_crud_purge(monkeypatch):
    from preloop.services import discovery_candidate_purge as purge

    calls = []

    class _Db:
        def commit(self):
            calls.append("committed")

        def close(self):
            calls.append("closed")

    monkeypatch.setattr(purge, "get_db_session", lambda: iter([_Db()]))
    monkeypatch.setattr(
        purge.crud_discovered_agent_candidate,
        "purge_stale",
        lambda db: calls.append("purged") or 3,
    )
    monkeypatch.setattr(
        purge.crud_discovery_observation,
        "purge_all_expired",
        lambda db: calls.append("observations purged") or 2,
    )
    monkeypatch.setattr(
        purge.crud_discovery_device,
        "purge_all_expired",
        lambda db: calls.append("device details erased") or 1,
    )
    monkeypatch.setattr(
        purge.crud_extension_content,
        "purge",
        lambda db: calls.append("contents purged") or 4,
    )
    monkeypatch.setattr(
        purge.crud_extension_load_evidence,
        "purge_expired",
        lambda db: calls.append("load evidence purged") or 5,
    )
    assert purge.run_discovery_candidate_purge_once() == 15
    # Content goes after the inventory it belongs to, in the same transaction.
    assert calls == [
        "purged",
        "observations purged",
        "device details erased",
        "contents purged",
        "load evidence purged",
        "committed",
        "closed",
    ]


@pytest.fixture
def as_viewer(app, db_session, test_viewer_user):
    """Make the client act as a viewer, who lacks report_discovery."""
    user_id = test_viewer_user.id
    app.dependency_overrides[get_current_active_user] = lambda: crud_user.get(
        db_session, id=user_id
    )
    return test_viewer_user


def test_viewer_role_does_not_block_reports_in_core(client, as_viewer):
    """Core has no role checks: a viewer-role member may report discoveries."""
    report = client.post(REPORTS, json=_report("a" * 64, _candidate()))
    assert report.status_code == 202, report.text
    salt = client.get(SALT)
    assert salt.status_code == 200, salt.text


def test_report_denied_for_api_key_without_the_scope(
    app, client, db_session, test_user
):
    user_id = test_user.id

    def _with_key():
        user = crud_user.get(db_session, id=user_id)
        user._auth_api_key = SimpleNamespace(id="k", scopes=["mcp:read"])
        return user

    app.dependency_overrides[get_current_active_user] = _with_key
    assert client.post(REPORTS, json=_report("a" * 64, _candidate())).status_code == 403


def test_report_allowed_for_device_scoped_key(app, client, db_session, test_user):
    user_id = test_user.id

    def _with_key():
        user = crud_user.get(db_session, id=user_id)
        user._auth_api_key = SimpleNamespace(id="k", scopes=["report_discovery"])
        return user

    app.dependency_overrides[get_current_active_user] = _with_key
    assert client.get(SALT).status_code == 200
    assert client.post(REPORTS, json=_report("a" * 64, _candidate())).status_code == 202


def test_bound_heartbeat_records_receipt_without_reading_discovery_rules(
    app: FastAPI, client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A fingerprint alone proves contact without reporting any inventory."""
    app.dependency_overrides.pop(get_current_active_user)
    account = test_user.account_id
    fingerprint = "b" * 64
    (device,) = crud_expected_device.replace(
        db_session,
        account_id=account,
        devices=[dict(device_ref_hash=fingerprint, platform="linux", attributes={})],
    )
    assert device.last_reported_at is None
    _, token = crud_api_key.create_runtime_key(
        db_session,
        name="Discovery reporter",
        account_id=account,
        user_id=test_user.id,
        scopes=["report_discovery"],
        context_data={"device_report": {}},
    )
    with (
        patch.object(agent_discovery, "get_plugin_manager") as manager,
        patch.object(discovery_rule, "get", wraps=discovery_rule.get) as read_rule,
    ):
        authorizer = manager.return_value.get_service.return_value
        response = client.post(
            REPORTS,
            json={"workstation_fingerprint": fingerprint},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 202
        assert response.json() == {"received": 0, "created": 0, "updated": 0}
        authorizer.authorize_report.assert_called_once()
        read_rule.assert_not_called()
    assert device.last_reported_at is not None
    assert (
        crud_discovery_device.reported_by(
            db_session, account_id=account, fingerprint=fingerprint
        )
        == test_user.id
    )


def _request(path: str, method: str = "GET") -> Request:
    return Request(
        {
            "type": "http",
            "method": method,
            "path": path,
            "headers": [],
            "query_string": b"",
        }
    )


def test_device_scoped_key_reaches_only_the_reporting_routes():
    key = SimpleNamespace(id="k", name="device", scopes=["report_discovery"])
    assert is_device_scoped_api_key(key)
    enforce_api_key_route_scope(key, _request(SALT))
    enforce_api_key_route_scope(key, _request(REPORTS, "POST"))
    for path in ("/api/v1/agents", CANDIDATES, "/api/v1/api-keys"):
        with pytest.raises(HTTPException) as exc:
            enforce_api_key_route_scope(key, _request(path))
        assert exc.value.status_code == 403
    assert api_key_allowed_on_channel(key, "account-events") is False
    # A personal key or a mixed-scope key is not device scoped.
    assert not is_device_scoped_api_key(SimpleNamespace(scopes=[]))
    assert not is_device_scoped_api_key(
        SimpleNamespace(scopes=["report_discovery", "mcp:read"])
    )


def _bearer_conn(token: str) -> SimpleNamespace:
    return SimpleNamespace(
        headers={"authorization": f"Bearer {token}"},
        scope={"path": "/mcp"},
    )


@pytest.mark.asyncio
async def test_device_scoped_key_is_refused_on_mcp_and_the_model_gateway(
    db_session, test_user
):
    """A report_discovery key must not authenticate MCP or the model gateway."""
    from preloop.services.mcp_http import PreloopBearerAuthBackend
    from preloop.services.model_gateway_auth import authenticate_bearer_token

    _device_key, device_token = crud_api_key.create_runtime_key(
        db_session,
        name="workstation discovery",
        account_id=test_user.account_id,
        user_id=test_user.id,
        scopes=["report_discovery"],
    )
    _personal_key, personal_token = crud_api_key.create_runtime_key(
        db_session,
        name="personal console",
        account_id=test_user.account_id,
        user_id=test_user.id,
        scopes=[],
    )

    assert await authenticate_bearer_token(device_token, db_session) is None
    personal_gateway = await authenticate_bearer_token(personal_token, db_session)
    assert personal_gateway is not None

    backend = PreloopBearerAuthBackend()

    def _same_session():
        yield db_session

    with (
        patch("preloop.services.mcp_http.get_db", _same_session),
        patch.object(db_session, "close"),
    ):
        assert await backend.authenticate(_bearer_conn(device_token)) is None
        assert await backend.authenticate(_bearer_conn(personal_token)) is not None


def test_console_list_and_mark_ignored(client, db_session, test_user):
    client.post(REPORTS, json=_report("a" * 64, _candidate("cursor")))
    listed = client.get(CANDIDATES)
    assert listed.status_code == 200
    body = listed.json()
    assert body["total"] == 1
    assert body["truncated"] is False
    items = body["items"]
    assert len(items) == 1
    assert items[0]["status"] == "new"
    candidate_id = items[0]["id"]

    ignored = client.patch(f"{CANDIDATES}/{candidate_id}", json={"status": "ignored"})
    assert ignored.status_code == 200
    assert ignored.json()["status"] == "ignored"
    fresh = client.get(CANDIDATES, params={"status": "new"}).json()
    assert fresh["items"] == []
    assert fresh["total"] == 0
    assert fresh["truncated"] is False

    # Onboarded is set by enrollment linking only.
    assert (
        client.patch(
            f"{CANDIDATES}/{candidate_id}", json={"status": "onboarded"}
        ).status_code
        == 422
    )


def test_console_list_returns_total_above_the_cap(client, db_session, test_user):
    """A fleet larger than the console cap is counted, not silently dropped."""
    now = utc_now_naive()
    total = CONSOLE_LIST_LIMIT + 1
    db_session.add_all(
        [
            DiscoveredAgentCandidate(
                account_id=test_user.account_id,
                workstation_fingerprint="a" * 64,
                agent_kind="cursor",
                config_path_hash=f"{index:064x}",
                mcp_server_count=0,
                reported_enrolled=False,
                status="new",
                first_seen_at=now,
                last_seen_at=now,
            )
            for index in range(total)
        ]
    )
    db_session.commit()

    listed = client.get(CANDIDATES)
    assert listed.status_code == 200
    body = listed.json()
    assert body["total"] == total
    assert body["truncated"] is True
    assert len(body["items"]) == CONSOLE_LIST_LIMIT


def test_mark_ignored_is_scoped_to_the_account(client, db_session):
    from preloop.models.crud import crud_account

    other = crud_account.create(
        db_session, obj_in={"organization_name": "Other", "is_active": True}
    )
    outcome = crud_discovered_agent_candidate.record_report(
        db_session,
        account_id=other.id,
        workstation_fingerprint="9" * 64,
        os_family=None,
        cli_version=None,
        candidates=[ReportedCandidate(agent_kind="cursor", config_path_hash="9" * 64)],
    )[0]
    db_session.commit()
    response = client.patch(
        f"{CANDIDATES}/{outcome.candidate.id}", json={"status": "ignored"}
    )
    assert response.status_code == 404


def test_validated_enrollment_links_candidate(client, db_session, test_user):
    token_response = client.post(
        "/api/v1/auth/runtime-sessions/token",
        json={
            "session_source_type": "claude_code",
            "session_source_id": "workspace-discovery-link",
            "runtime_principal_name": "Claude Code Workspace",
        },
    )
    assert token_response.status_code == 201
    agent = client.get("/api/v1/agents").json()["items"][0]
    agent_id = agent["id"]
    kind = agent["agent_kind"]

    fingerprint = "7" * 64
    client.post(
        REPORTS,
        json=_report(
            fingerprint,
            _candidate(kind, "1" * 64),
            _candidate(kind, "2" * 64),
        ),
    )
    enrollment_id = client.post(
        f"/api/v1/agents/{agent_id}/enrollments",
        json={"enrollment_type": "cli_managed_config", "status": "applied"},
    ).json()["id"]

    # A failed validation still runs on this workstation: it links.
    failed = client.post(
        f"/api/v1/agents/{agent_id}/enrollments/{enrollment_id}/validate",
        json={
            "status": "validation_failed",
            "workstation_fingerprint": fingerprint,
            "config_path_hash": "1" * 64,
        },
    )
    assert failed.status_code == 200
    by_path = {c["config_path_hash"]: c for c in client.get(CANDIDATES).json()["items"]}
    assert by_path["1" * 64]["status"] == "onboarded"
    assert by_path["1" * 64]["managed_agent_id"] == agent_id

    ok = client.post(
        f"/api/v1/agents/{agent_id}/enrollments/{enrollment_id}/validate",
        json={
            "status": "validated",
            "workstation_fingerprint": fingerprint,
            "config_path_hash": "1" * 64,
        },
    )
    assert ok.status_code == 200
    by_path = {c["config_path_hash"]: c for c in client.get(CANDIDATES).json()["items"]}
    assert by_path["1" * 64]["status"] == "onboarded"
    assert by_path["1" * 64]["managed_agent_id"] == agent_id
    assert by_path["2" * 64]["status"] == "new"


def test_validated_enrollment_without_report_records_its_device(
    client, db_session, test_user
):
    """Onboarding alone must place the agent on its workstation."""
    token_response = client.post(
        "/api/v1/auth/runtime-sessions/token",
        json={
            "session_source_type": "claude_code",
            "session_source_id": "workspace-no-report",
            "runtime_principal_name": "Claude Code Workspace",
        },
    )
    assert token_response.status_code == 201
    agent = client.get("/api/v1/agents").json()["items"][0]
    agent_id = agent["id"]
    enrollment_id = client.post(
        f"/api/v1/agents/{agent_id}/enrollments",
        json={"enrollment_type": "cli_managed_config", "status": "applied"},
    ).json()["id"]
    body = {
        "status": "validated",
        "workstation_fingerprint": "8" * 64,
        "config_path_hash": "3" * 64,
        "os_family": "darwin",
        "cli_version": "0.18.0",
    }
    url = f"/api/v1/agents/{agent_id}/enrollments/{enrollment_id}/validate"
    assert client.post(url, json=body).status_code == 200
    # Re-onboarding the same install updates the one row, never duplicates.
    assert client.post(url, json=body).status_code == 200
    items = client.get(CANDIDATES).json()["items"]
    assert len(items) == 1
    assert items[0]["status"] == "onboarded"
    assert items[0]["managed_agent_id"] == agent_id
    assert items[0]["config_path_hash"] == "3" * 64
    row = db_session.get(DiscoveredAgentCandidate, items[0]["id"])
    assert row.workstation_fingerprint == "8" * 64
    assert row.os_family == "darwin"
    assert row.agent_kind == agent["agent_kind"]


def test_validated_enrollment_without_path_hash_creates_nothing(client):
    client.post(
        "/api/v1/auth/runtime-sessions/token",
        json={
            "session_source_type": "claude_code",
            "session_source_id": "workspace-no-path",
            "runtime_principal_name": "Claude Code Workspace",
        },
    )
    agent_id = client.get("/api/v1/agents").json()["items"][0]["id"]
    enrollment_id = client.post(
        f"/api/v1/agents/{agent_id}/enrollments",
        json={"enrollment_type": "cli_managed_config", "status": "applied"},
    ).json()["id"]
    ok = client.post(
        f"/api/v1/agents/{agent_id}/enrollments/{enrollment_id}/validate",
        json={"status": "validated", "workstation_fingerprint": "9" * 64},
    )
    assert ok.status_code == 200
    assert client.get(CANDIDATES).json()["items"] == []


@pytest.mark.parametrize(
    "extra", [{"os_family": "macos"}, {"cli_version": "jane laptop"}]
)
def test_validate_rejects_free_form_device_fields(client, extra):
    response = client.post(
        "/api/v1/agents/00000000-0000-0000-0000-000000000000/enrollments/"
        "00000000-0000-0000-0000-000000000000/validate",
        json={"status": "validated", **extra},
    )
    assert response.status_code == 422


def test_validate_rejects_a_clear_fingerprint(client):
    response = client.post(
        "/api/v1/agents/00000000-0000-0000-0000-000000000000/enrollments/"
        "00000000-0000-0000-0000-000000000000/validate",
        json={"status": "validated", "workstation_fingerprint": "jane-laptop"},
    )
    assert response.status_code == 422


def test_model_table_name():
    assert DiscoveredAgentCandidate.__tablename__ == "discovered_agent_candidate"


def _runtime_agent(client, source_id: str) -> str:
    client.post(
        "/api/v1/auth/runtime-sessions/token",
        json={
            "session_source_type": "claude_code",
            "session_source_id": source_id,
            "runtime_principal_name": "Claude Code Workspace",
        },
    )
    return client.get("/api/v1/agents").json()["items"][0]["id"]


def test_applied_enrollment_records_its_device(client, db_session):
    """IDE-config and MCP-only agents often stop at ``applied``; link anyway."""
    agent_id = _runtime_agent(client, "workspace-applied-link")
    response = client.post(
        f"/api/v1/agents/{agent_id}/enrollments",
        json={
            "enrollment_type": "cli_managed_config",
            "status": "applied",
            "workstation_fingerprint": "a" * 64,
            "config_path_hash": "b" * 64,
            "os_family": "darwin",
            "cli_version": "0.18.1",
        },
    )
    assert response.status_code == 201
    items = client.get(CANDIDATES).json()["items"]
    assert [(c["managed_agent_id"], c["status"]) for c in items] == [
        (agent_id, "onboarded")
    ]
    row = db_session.get(DiscoveredAgentCandidate, items[0]["id"])
    assert row.workstation_fingerprint == "a" * 64
    assert row.os_family == "darwin"


def test_restore_enrollment_records_no_device(client):
    agent_id = _runtime_agent(client, "workspace-restore-link")
    response = client.post(
        f"/api/v1/agents/{agent_id}/enrollments",
        json={
            "enrollment_type": "cli_managed_config_restore",
            "status": "restored",
            "workstation_fingerprint": "a" * 64,
            "config_path_hash": "b" * 64,
        },
    )
    assert response.status_code == 201
    assert client.get(CANDIDATES).json()["items"] == []


def test_create_rejects_free_form_device_fields(client):
    agent_id = _runtime_agent(client, "workspace-create-reject")
    response = client.post(
        f"/api/v1/agents/{agent_id}/enrollments",
        json={
            "enrollment_type": "cli_managed_config",
            "status": "applied",
            "workstation_fingerprint": "jane-laptop",
        },
    )
    assert response.status_code == 422


def test_ignore_and_restore_write_audit_rows(client, db_session, test_user):
    """protects=the inline Ignore on Settings > Compliance is audited;
    fails_when=a status change is unaudited or a no-op logs a row;
    no_claim=the audit service itself is stubbed.
    """
    client.post(REPORTS, json=_report("c" * 64, _candidate("cursor")))
    candidate_id = client.get(CANDIDATES).json()["items"][0]["id"]
    target = "preloop.api.endpoints.agent_discovery.log_config_change"
    with patch(target) as log:
        url = f"{CANDIDATES}/{candidate_id}"
        assert client.patch(url, json={"status": "ignored"}).status_code == 200
        assert client.patch(url, json={"status": "ignored"}).status_code == 200
        assert client.patch(url, json={"status": "new"}).status_code == 200
    actions = [call.kwargs["action"] for call in log.call_args_list]
    assert actions == ["ignored", "restored"]
    first = log.call_args_list[0].kwargs
    assert first["config_type"] == "discovered_agent"
    assert first["old_value"]["status"] == "new"
    assert first["new_value"] == {
        "candidate_id": candidate_id,
        "agent_kind": "cursor",
        "status": "ignored",
    }


def test_candidate_names_distinguish_os_users_with_the_same_config(
    client: TestClient,
) -> None:
    """Two users with the default config path keep distinct, stable names."""
    payload = _report("1" * 64, _candidate("claude_code"))
    for user in ("jane", "alex", "jane", "alex"):
        response = client.post(
            REPORTS,
            json={
                **payload,
                "device": {"hostname": "Workstation.example.com", "os_user": user},
            },
        )
        assert response.status_code == 202, response.text

    response = client.get(CANDIDATES)
    assert response.status_code == 200, response.text
    rows = response.json()["items"]
    assert len(rows) == 2
    assert {row["display_name"] for row in rows} == {
        "Claude Code on workstation",
        "Claude Code on workstation (alex)",
    }
    assert {row["hostname"] for row in rows} == {"workstation"}


def test_enrollment_link_without_config_hash_only_attaches_its_os_user(
    client: TestClient,
) -> None:
    """A workstation-only link must leave another user's candidate unlinked."""
    fingerprint = "2" * 64
    for user in ("jane", "alex"):
        report = client.post(
            REPORTS,
            json={
                **_report(fingerprint, _candidate("claude_code")),
                "device": {"hostname": "workstation", "os_user": user},
            },
        )
        assert report.status_code == 202, report.text

    token = client.post(
        "/api/v1/auth/runtime-sessions/token",
        json={
            "session_source_type": "claude_code",
            "session_source_id": "workspace-os-user",
            "runtime_principal_name": "Claude Code",
            "principal_identity": {"hostname": "workstation", "os_user": "alex"},
        },
    )
    assert token.status_code == 201, token.text
    agent_id = client.get("/api/v1/agents").json()["items"][0]["id"]
    enrollment = client.post(
        f"/api/v1/agents/{agent_id}/enrollments",
        json={
            "enrollment_type": "cli_managed_config",
            "status": "applied",
            "workstation_fingerprint": fingerprint,
        },
    )
    assert enrollment.status_code == 201, enrollment.text

    candidates = {
        row["display_name"]: row for row in client.get(CANDIDATES).json()["items"]
    }
    assert candidates["Claude Code on workstation"]["managed_agent_id"] is None
    assert (
        candidates["Claude Code on workstation (alex)"]["managed_agent_id"] == agent_id
    )
