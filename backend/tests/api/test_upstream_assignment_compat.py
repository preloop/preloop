"""Compatibility of machine assignment writes from older console versions."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import upstream_connections as endpoint
from preloop.models import crud, models
from preloop.models.crud import upstream_connections as connections


@pytest.fixture
def api(db_session: Session, test_user: models.User) -> TestClient:
    """Run only the connection routes with an interactive administrator."""
    app = FastAPI()
    app.include_router(endpoint.router)
    app.dependency_overrides[endpoint.get_current_active_user] = lambda: test_user
    app.dependency_overrides[endpoint.get_db_session] = lambda: db_session
    return TestClient(app)


@pytest.fixture
def server(db_session: Session, test_user: models.User) -> models.MCPServer:
    """Give the caller a per-member server with no provider configuration."""
    return crud.crud_mcp_server.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "name": "Example",
            "url": "https://example.com/mcp",
            "auth_type": "oauth",
            "connection_mode": "per_member",
            "status": "active",
        },
    )


@pytest.fixture
def key(db_session: Session, test_user: models.User) -> models.ApiKey:
    """Create only caller metadata, without issuing a credential."""
    return crud.crud_api_key.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "user_id": test_user.id,
            "name": "Example caller",
            "scopes": ["mcp:write"],
        },
    )


@pytest.mark.parametrize(
    ("kind", "method", "state"),
    [
        ("key", "oauth", "connected"),
        ("agent", "key", "connected"),
        ("agent", "oauth", "connecting"),
        ("key", "oauth", "confirmation_required"),
        ("agent", "oauth", "reconnect_required"),
        ("key", "key", "reconnect_required"),
        ("key", "oauth", "disconnected"),
    ],
)
def test_unreviewed_service_save_stops_before_cleanup(
    db_session: Session,
    api: TestClient,
    server: models.MCPServer,
    key: models.ApiKey,
    kind: str,
    method: str,
    state: str,
) -> None:
    """A tokenless Save cannot identify which dedicated assignment was seen."""
    uid = key.id
    if kind == "agent":
        now = datetime.now(timezone.utc)
        uid = crud.crud_managed_agent.create(
            db_session,
            obj_in={
                "account_id": server.account_id,
                "agent_kind": "custom",
                "session_source_type": "custom",
                "session_source_id": str(uuid4()),
                "display_name": "Example agent",
                "last_seen_at": now,
                "lifecycle_updated_at": now,
            },
        ).id
    path = f"/upstream-connections/{server.id}/assignments/{kind}/{uid}"
    first = api.put(path, json={"mode": "service", "token": None, "user_id": None})
    assert first.status_code == 204
    selector = {"agent_id" if kind == "agent" else "api_key_id": uid}
    row = connections.owned(db_session, server, selector)
    assert row is not None
    row.state = state
    if state == "connecting":
        row.lease_id = uuid4()
        row.lease_until = datetime.now(timezone.utc) + timedelta(minutes=5)
    row.is_service_key = method == "key"
    row.encrypted_config = "opaque fixture" if state != "disconnected" else None
    db_session.flush()
    before = api.get(path).json()
    assert before["id"] == first.headers["X-Assignment-Id"]
    assert before["credential_kind"] == method
    assert before["state"] == state
    with (
        patch.object(
            connections, "clear_machine", side_effect=AssertionError("cleanup")
        ),
        patch.object(db_session, "commit") as commit,
    ):
        for body in (
            {"mode": "service", "token": None, "user_id": None},
            {"mode": "service"},
            {"mode": "service", "expected_grant_revision": None},
            {"mode": "service", "expected_grant_revision": str(server.grant_revision)},
        ):
            result = api.put(path, json=body)
            assert result.status_code == 409
            assert "review" in result.json()["detail"].lower()
            assert "X-Assignment-Id" not in result.headers
        commit.assert_not_called()
    assert api.get(path).json() == before
    assert connections.service_assignment_id(db_session, server, row) == UUID(
        before["id"]
    )


@pytest.mark.parametrize("with_revision", [False, True])
def test_reviewed_oauth_replacement_is_fresh(
    db_session: Session,
    api: TestClient,
    server: models.MCPServer,
    key: models.ApiKey,
    with_revision: bool,
) -> None:
    """Only a matching assignment can start over, even without a server revision."""
    path = f"/upstream-connections/{server.id}/assignments/key/{key.id}"
    initial = {"mode": "service", "expected_assignment_id": None}
    first = api.put(path, json=initial)
    assert first.status_code == 204
    # Older method-aware clients can still submit a fresh restricted key.
    saved = api.put(path, json={"mode": "service", "token": "synthetic"})
    assert saved.status_code == 204
    binding = saved.headers["X-Assignment-Id"]
    assert binding != first.headers["X-Assignment-Id"]
    selector = {"api_key_id": key.id}
    row = connections.owned(db_session, server, selector)
    assert row and row.is_service_key and row.encrypted_config
    old_id = row.id
    reviewed = {"mode": "service", "expected_assignment_id": binding}
    if with_revision:
        reviewed["expected_grant_revision"] = str(server.grant_revision)
    with patch.object(
        connections, "clear_machine", side_effect=AssertionError("cleanup")
    ):
        for stale in (
            initial,
            {
                "mode": "service",
                "expected_assignment_id": first.headers["X-Assignment-Id"],
            },
            {**reviewed, "expected_grant_revision": str(uuid4())},
        ):
            assert api.put(path, json=stale).status_code == 409
    replaced = api.put(path, json=reviewed)
    assert replaced.status_code == 204
    assert replaced.headers["X-Assignment-Id"] != binding
    fresh = connections.owned(db_session, server, selector)
    assert fresh and fresh.id != old_id and not fresh.is_service_key
    assert fresh.state == "disconnected" and fresh.encrypted_config is None
    assert api.put(path, json=reviewed).status_code == 409
    removed = api.put(path, json={"mode": "unassigned"})
    assert removed.status_code == 204 and "X-Assignment-Id" not in removed.headers
    assert connections.owned(db_session, server, selector) is None


def test_unassigned_caller_never_inherits_a_dormant_key(
    db_session: Session, api: TestClient, server: models.MCPServer, key: models.ApiKey
) -> None:
    """An old disconnect could leave a machine row without an assignment."""
    selector = {"api_key_id": key.id}
    orphan = connections.owned(db_session, server, selector, create=True)
    assert orphan
    connections.write_token(server, orphan, "synthetic")
    orphan_id = orphan.id
    db_session.flush()
    path = f"/upstream-connections/{server.id}/assignments/key/{key.id}"
    assert api.put(path, json={"mode": "service"}).status_code == 204
    row = connections.owned(db_session, server, selector)
    assert row and row.id != orphan_id and not row.is_service_key
    assert row.state == "disconnected" and row.encrypted_config is None


def test_legacy_changes_still_reset_member_consent(
    api: TestClient, server: models.MCPServer, key: models.ApiKey
) -> None:
    """A deliberate change of selection is distinct from a service retry."""
    base = f"/upstream-connections/{server.id}"
    path = f"{base}/assignments/key/{key.id}"
    assert api.put(path, json={"mode": "service"}).status_code == 204
    owner = api.put(path, json={"mode": "owner"})
    assert owner.status_code == 204
    consent = f"{base}/consent/{owner.headers['X-Assignment-Id']}"
    assert api.post(consent).status_code == 204
    assert api.get(path).json()["consented_at"]
    member = api.put(path, json={"mode": "member", "user_id": str(key.user_id)})
    assert member.status_code == 204
    assert api.post(consent).status_code == 404
    assert api.get(path).json()["consented_at"] is None
    assert api.put(path, json={"mode": "service"}).status_code == 204


@pytest.mark.parametrize("auth_type", ["bearer", "api_key"])
def test_legacy_token_rotation(
    api: TestClient, server: models.MCPServer, key: models.ApiKey, auth_type: str
) -> None:
    """Non-OAuth services still require a token on every write."""
    server.auth_type = auth_type
    path = f"/upstream-connections/{server.id}/assignments/key/{key.id}"
    first = api.put(path, json={"mode": "service", "token": "first"})
    assert first.status_code == 204
    second = api.put(path, json={"mode": "service", "token": "second"})
    assert second.status_code == 204
    assert second.headers["X-Assignment-Id"] != first.headers["X-Assignment-Id"]
    assert api.put(path, json={"mode": "service"}).status_code == 422


def test_legacy_save_checks_authority_before_conflict(
    db_session: Session, api: TestClient, server: models.MCPServer, key: models.ApiKey
) -> None:
    """A refused caller cannot probe or recreate a dedicated binding."""
    path = f"/upstream-connections/{server.id}/assignments/key/{key.id}"
    body = {"mode": "service", "token": None}
    assert api.put(path, json=body).status_code == 204
    with patch.object(endpoint.tool_sets, "can_manage", return_value=False):
        assert api.put(path, json=body).status_code == 403
    crud.crud_api_key.deactivate(db_session, key_id=key.id)
    assert api.put(path, json=body).status_code == 422
    assert connections.owned(db_session, server, {"api_key_id": key.id}) is None
