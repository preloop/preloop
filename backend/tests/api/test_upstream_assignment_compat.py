"""Compatibility of machine assignment writes from older console versions."""

import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import mcp_servers, upstream_connections as endpoint
from preloop.models import crud, models
from preloop.models.crud import upstream_connections as connections


@pytest.fixture
def api(db_session: Session, test_user: models.User) -> TestClient:
    """Run only the connection routes with an interactive administrator."""
    app = FastAPI()
    app.include_router(endpoint.router)
    app.include_router(mcp_servers.router)
    app.include_router(mcp_servers.oauth_callback_router)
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
        reviewed = {
            "mode": "service",
            "expected_grant_revision": str(server.grant_revision),
            "expected_assignment_id": str(uuid4()),
        }
        assert api.put(path + "/reviewed", json=reviewed).status_code == 409
        commit.assert_not_called()
    assert api.get(path).json() == before
    assert connections.service_assignment_id(db_session, server, row) == UUID(
        before["id"]
    )
    reviewed["expected_assignment_id"] = before["id"]
    replaced = api.put(path + "/reviewed", json=reviewed)
    assert replaced.status_code == 204
    assert replaced.headers["X-Assignment-Id"] != before["id"]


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


def test_reviewed_assignment_requires_both_guards_before_cleanup(
    api: TestClient,
    server: models.MCPServer,
    key: models.ApiKey,
    db_session: Session,
    test_user: models.User,
) -> None:
    """Missing, stale and invalid inputs must leave even pending work intact."""
    path = f"/upstream-connections/{server.id}/assignments/key/{key.id}"
    review = path + "/reviewed"
    initial = {
        "mode": "service",
        "expected_assignment_id": None,
        "expected_grant_revision": str(server.grant_revision),
    }
    first = api.put(review, json=initial)
    assert first.status_code == 204
    binding = first.headers["X-Assignment-Id"]
    valid = {**initial, "expected_assignment_id": binding}
    before = api.get(path).json()
    with (
        patch.object(connections, "clear_machine") as clear,
        patch.object(connections, "encrypt_value") as encrypt,
        patch.object(db_session, "add") as add,
        patch.object(db_session, "commit") as commit,
    ):
        for field in ("expected_assignment_id", "expected_grant_revision"):
            missing = valid.copy()
            del missing[field]
            assert api.put(review, json=missing).status_code == 422
            stale = {**valid, field: str(uuid4())}
            for mode in ("owner", "member", "service", "unassigned"):
                assert api.put(review, json={**stale, "mode": mode}).status_code == 409
        for changes in (
            {"expected_grant_revision": None},
            {"token": ""},
            {"token": " padded "},
            {"mode": "member", "user_id": str(uuid4())},
            {"mode": "member"},
            {"mode": "unassigned", "token": "unused"},
            {"unknown": True},
        ):
            assert api.put(review, json={**valid, **changes}).status_code == 422
        assert api.put(review, json=initial).status_code == 409
        assert api.put(path, json={"mode": "service"}).status_code == 409
        with patch.object(endpoint.tool_sets, "can_manage", return_value=False):
            assert api.put(review, json=valid).status_code == 403
        with patch.object(test_user, "_auth_api_key", key, create=True):
            assert api.put(review, json=valid).status_code == 403
        clear.assert_not_called()
        encrypt.assert_not_called()
        add.assert_not_called()
        commit.assert_not_called()
    assert api.get(path).json() == before
    for changes in (
        {"mode": "owner"},
        {"mode": "member", "user_id": str(key.user_id)},
        {"mode": "service", "token": "synthetic"},
        {"mode": "service", "token": "rotation"},
    ):
        with patch.object(connections, "encrypt_value", return_value="opaque"):
            saved = api.put(review, json={**valid, **changes})
        assert saved.status_code == 204
        fresh = saved.headers["X-Assignment-Id"]
        assert fresh != valid["expected_assignment_id"]
        assert api.put(review, json=valid).status_code == 409
        valid["expected_assignment_id"] = fresh
    removed = api.put(review, json={**valid, "mode": "unassigned"})
    assert removed.status_code == 204 and "X-Assignment-Id" not in removed.headers
    crud.crud_api_key.deactivate(db_session, key_id=key.id)
    with patch.object(connections, "clear_machine") as clear:
        assert api.put(review, json=initial).status_code == 404
        clear.assert_not_called()


def test_reviewed_service_start_and_latest_confirmation(
    api: TestClient, server: models.MCPServer, key: models.ApiKey, db_session: Session
) -> None:
    """Retry binds the exact OAuth selection and never reassigns it."""
    path = f"/upstream-connections/{server.id}/assignments/key/{key.id}"
    start = path + "/reviewed/authorize-token"
    guards = {
        "expected_assignment_id": str(uuid4()),
        "expected_grant_revision": str(server.grant_revision),
    }
    with (
        patch("preloop.api.auth.jwt.create_access_token", return_value="inert") as mint,
        patch(
            "preloop.services.authentication_policy.request_authentication_context",
            return_value={},
        ),
    ):
        assert api.post(start, json=guards).status_code == 409
        first = api.put(path, json={"mode": "service"})
        guards["expected_assignment_id"] = first.headers["X-Assignment-Id"]
        row = connections.owned(db_session, server, {"api_key_id": key.id})
        assert row
        with (
            patch.object(db_session, "commit") as commit,
            patch.object(connections, "clear_machine") as clear,
        ):
            for field in guards:
                assert api.post(start, json={**guards, field: None}).status_code == 422
                stale = {**guards, field: str(uuid4())}
                assert api.post(start, json=stale).status_code == 409
            with patch.object(connections, "service_assignment_id", return_value=None):
                assert api.post(start, json=guards).status_code == 404
            mint.assert_not_called()
            assert api.post(start, json=guards).status_code == 200
            commit.assert_not_called()
            clear.assert_not_called()
    # Intercept both ends of the browser handoff without creating a ticket.
    claims = mint.call_args.args[0]
    assert claims["permission"] == "reviewed_service"
    assert claims["connection_id"] == str(row.id)
    assert claims["assignment_id"] == guards["expected_assignment_id"]
    redirect = f"/api/v1/mcp-servers/{server.id}/oauth/authorize?code=inert"
    with (
        patch("jwt.decode", return_value=claims),
        patch("preloop.services.authentication_policy.authorize_authentication"),
        patch.object(
            mcp_servers.crud_upstream_mcp_oauth,
            "_connection",
            side_effect=mcp_servers.OAuthContextError("Stop before registration"),
        ) as registration,
        patch.object(mcp_servers.crud_upstream_mcp_oauth, "record_failure") as audited,
        patch.object(db_session, "commit") as commit,
        patch.object(mcp_servers, "discover") as discovery,
    ):
        with patch.dict(claims, {"gen": -1}):
            assert api.get(redirect).status_code == 401
        with patch.object(endpoint.tool_sets, "can_manage", return_value=False):
            assert api.get(redirect).status_code == 403
        with patch.dict(claims, {"connection_id": str(uuid4())}):
            assert api.get(redirect).status_code == 400
        for field in ("assignment_id", "grant_revision"):
            with patch.dict(claims, {field: None}):
                assert api.get(redirect).status_code == 401
            with patch.dict(claims, {field: str(uuid4())}):
                assert api.get(redirect).status_code == 400
            registration.assert_not_called()
        assert claims["grant_revision"] == guards["expected_grant_revision"]
        assert api.get(redirect).status_code == 400
        registration.assert_called_once()
        # A refused start is audited and changes nothing else.
        assert audited.call_count == 4
        commit.assert_not_called()
        discovery.assert_not_called()
    row.state = "confirmation_required"
    row.authorization_id = uuid4()
    db_session.flush()
    latest = {"authorization_id": str(row.authorization_id)}
    with patch.object(db_session, "commit") as commit:
        assert (
            api.post(
                path + "/confirm", json={"authorization_id": str(uuid4())}
            ).status_code
            == 422
        )
        commit.assert_not_called()
    assert api.post(path + "/confirm", json=latest).status_code == 204
    assert api.post(path + "/confirm", json=latest).status_code == 422


def test_reviewed_header_and_mode_check_before_update(
    api: TestClient, server: models.MCPServer, db_session: Session
) -> None:
    """Revision and affected callers must still match under the server lock."""
    path = f"/mcp-servers/{server.id}"
    reviewed = path + "/reviewed"
    header = {"agent_key_header": "X-Example"}
    revision = {"expected_grant_revision": str(server.grant_revision)}
    preview = f"/upstream-connections/{server.id}/mode-change"
    reset = {**revision, "auth_config": {"scope": "read"}}
    with (
        patch.object(db_session, "commit", wraps=db_session.commit) as commit,
        patch.object(mcp_servers, "_evict_mcp_client") as evict,
        patch.object(mcp_servers, "log_config_change") as audit,
        patch.object(mcp_servers, "recompute_and_audit"),
    ):
        assert api.put(reviewed, json=header).status_code == 422
        stale = {**header, "expected_grant_revision": str(uuid4())}
        assert api.put(reviewed, json=stale).status_code == 409
        assert api.put(reviewed, json=reset).status_code == 409
        changed = {**reset, "expected_connection_review": "0" * 64}
        assert api.put(reviewed, json=changed).status_code == 409
        with patch.object(endpoint.tool_sets, "can_manage", return_value=False):
            assert api.put(reviewed, json={**revision, **header}).status_code == 403
        with patch.object(mcp_servers, "filter_viewable", return_value=[]):
            assert api.put(reviewed, json={**revision, **header}).status_code == 404
        commit.assert_not_called()
        audit.assert_not_called()
        evict.assert_not_called()
        saved = api.put(reviewed, json={**header, **revision})
        assert saved.status_code == 200
        assert saved.json()["agent_key_header"] == "X-Example"
        assert saved.json()["grant_revision"] != revision["expected_grant_revision"]
        assert api.put(reviewed, json=reset).status_code == 409
        commit.assert_called_once()
        evict.assert_awaited_once()
        audit.assert_called_once()
        # The legacy API still supports both unchanged saves and explicit edits.
        assert api.put(path, json=header).status_code == 200
        assert api.put(path, json={"agent_key_header": "X-Other"}).status_code == 200
        switch = {
            "expected_grant_revision": str(server.grant_revision),
            "connection_mode": "shared",
            "auth_type": "bearer",
            "auth_config": {"token": "synthetic"},
        }
        assert api.put(reviewed, json=switch).status_code == 409
        switch["expected_connection_review"] = api.get(preview).json()["review"]
        assert api.put(reviewed, json=switch).status_code == 200
        assert server.connection_mode == "shared"


def test_guided_edit_binds_both_reviews(
    api: TestClient,
    server: models.MCPServer,
    db_session: Session,
    test_user: models.User,
) -> None:
    """A current settings revision cannot substitute for either affected group."""
    path = f"/mcp-servers/{server.id}/reviewed"
    impact = mcp_servers._impact(
        db_session, test_user, server.name, server.tool_prefix, server.id
    )
    preview = api.get(f"/upstream-connections/{server.id}/mode-change").json()
    payload = {
        "status": "disabled",
        "expected_grant_revision": str(server.grant_revision),
        "expected_connection_review": preview["review"],
    }
    query = {"impact_revision": impact["revision"]}
    with (
        patch.object(mcp_servers.crud_mcp_server, "update") as update,
        patch.object(db_session, "commit") as commit,
    ):
        for address in (path, path.removesuffix("/reviewed")):
            stale = api.put(address, params={"impact_revision": "stale"}, json=payload)
            assert stale.status_code == 409
        changed = {**payload, "expected_connection_review": "0" * 64}
        assert api.put(path, params=query, json=changed).status_code == 409
        with patch.object(test_user, "_auth_api_key", object(), create=True):
            assert api.put(path, params=query, json=payload).status_code == 403
        update.assert_not_called()
        commit.assert_not_called()
    with (
        patch.object(mcp_servers, "_evict_mcp_client"),
        patch.object(mcp_servers, "log_config_change"),
        patch.object(mcp_servers, "recompute_and_audit"),
    ):
        saved = api.put(path, params=query, json=payload)
        assert saved.status_code == 200
        assert saved.json()["status"] == "disabled"
        assert saved.json()["grant_revision"] != payload["expected_grant_revision"]
        assert api.put(path, params=query, json=payload).status_code == 409


def test_reviewed_shared_edit_checks_owner_without_individual_admin(
    api: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Own-server permission applies to shared edits, never to individual access."""
    from preloop.utils import permissions

    server = crud.crud_mcp_server.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "owner_user_id": test_user.id,
            "name": "Shared",
            "url": "https://example.com/mcp",
            "auth_type": "none",
            "connection_mode": "shared",
        },
    )
    other = crud.crud_mcp_server.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "name": "Unowned",
            "url": "https://example.com/other",
            "auth_type": "none",
            "connection_mode": "shared",
        },
    )
    path = f"/mcp-servers/{server.id}/reviewed"
    payload = {"name": "Renamed", "expected_grant_revision": str(server.grant_revision)}
    with (
        patch.object(permissions, "members_have_full_access", return_value=False),
        patch.object(
            permissions, "user_holds_permission", return_value=False
        ) as allows,
        patch.object(endpoint.tool_sets, "can_manage", return_value=False),
        patch.object(mcp_servers, "_evict_mcp_client") as evict,
        patch.object(mcp_servers, "log_config_change"),
        patch.object(mcp_servers, "recompute_and_audit"),
    ):
        assert api.put(path, json=payload).status_code == 403
        assert allows.call_args_list[0].args[2] == "edit_mcp_servers"
        allows.side_effect = lambda db, user, permission: (
            permission == "manage_own_mcp_servers"
        )
        denied = api.put(
            f"/mcp-servers/{other.id}/reviewed",
            json={**payload, "expected_grant_revision": str(other.grant_revision)},
        )
        assert denied.status_code == 403
        switch = {**payload, "connection_mode": "per_member", "auth_type": "oauth"}
        assert api.put(path, json=switch).status_code == 403
        evict.assert_not_called()
        result = api.put(path, json=payload)
        assert result.status_code == 200
        assert result.json()["name"] == "Renamed"
        evict.assert_awaited_once()


@pytest.mark.parametrize(
    "metadata",
    [
        {"scopes": ["mcp:read"]},
        {"context_data": {"read_only_review": True}},
        {"context_data": {"managed_agent_id": str(uuid4())}},
        {"context_data": {"runtime_principal": {"type": "managed_agent"}}},
    ],
)
def test_reviewed_routes_recheck_standalone_key(
    api: TestClient,
    server: models.MCPServer,
    key: models.ApiKey,
    db_session: Session,
    metadata: dict[str, object],
) -> None:
    """A key that lost call eligibility cannot reuse an earlier reviewed binding."""
    path = f"/upstream-connections/{server.id}/assignments/key/{key.id}/reviewed"
    guards = {
        "expected_grant_revision": str(server.grant_revision),
        "expected_assignment_id": None,
    }
    first = api.put(path, json={**guards, "mode": "service"})
    assert first.status_code == 204
    guards["expected_assignment_id"] = first.headers["X-Assignment-Id"]
    crud.crud_api_key.update(db_session, db_obj=key, obj_in=metadata)
    with (
        patch.object(connections, "clear_machine") as clear,
        patch.object(mcp_servers, "mint_authorize_token") as mint,
    ):
        assert api.post(path + "/authorize-token", json=guards).status_code == 404
        assert api.put(path, json={**guards, "mode": "unassigned"}).status_code == 404
        clear.assert_not_called()
        mint.assert_not_called()


@pytest.mark.parametrize(("scope", "expected"), [({}, "read"), ({"scope": ""}, "")])
def test_reviewed_start_preserves_challenge_and_public_document(
    api: TestClient,
    server: models.MCPServer,
    key: models.ApiKey,
    scope: dict[str, str],
    expected: str,
) -> None:
    """A reviewed service uses the verified document and honors explicit scope."""
    path = f"/upstream-connections/{server.id}/assignments/key/{key.id}/reviewed"
    guards = {
        "expected_assignment_id": None,
        "expected_grant_revision": str(server.grant_revision),
    }
    saved = api.put(path, json={**guards, "mode": "service"})
    assert saved.status_code == 204
    guards["expected_assignment_id"] = saved.headers["X-Assignment-Id"]
    with (
        patch("preloop.api.auth.jwt.create_access_token", return_value="inert") as mint,
        patch(
            "preloop.services.authentication_policy.request_authentication_context",
            return_value={},
        ),
    ):
        assert api.post(path + "/authorize-token", json=guards).status_code == 200
    callback = "https://example.com/api/v1/mcp-servers/oauth/callback"
    document = mcp_servers.client_metadata_url(callback)
    metadata = {
        "challenge_scope": "read",
        "client_id_metadata_document_supported": True,
        "registration_endpoint": "https://example.com/register",
    }
    # Encoding the link adds its expiry.
    claims = {**mint.call_args.args[0], "exp": int(time.time()) + 300}
    with (
        patch("jwt.decode", return_value=claims),
        patch("preloop.services.authentication_policy.authorize_authentication"),
        patch.object(mcp_servers.crud_upstream_mcp_oauth, "_connection"),
        patch.object(
            mcp_servers.crud_upstream_mcp_oauth,
            "_config",
            return_value={"cimd_client_id": document, **scope},
        ),
        patch.object(mcp_servers, "_oauth_callback_uri", return_value=callback),
        patch.object(mcp_servers, "discover", return_value=metadata),
        patch.object(
            mcp_servers.OAuthHTTP,
            "public_client_document",
            return_value={
                "client_id": document,
                "client_name": "Example",
                "token_endpoint_auth_method": "none",
                "redirect_uris": [callback],
            },
        ) as fetch,
        patch.object(mcp_servers.OAuthHTTP, "post") as register,
        patch.object(
            mcp_servers, "_start_authorization", return_value=Response(status_code=204)
        ) as start,
    ):
        url = f"/api/v1/mcp-servers/{server.id}/oauth/authorize?code=inert"
        assert api.get(url).status_code == 204
        fetch.assert_awaited_once_with(document)
        register.assert_not_called()
        snapshot, _, config = start.call_args.args[1:]
        assert snapshot.assignment_id == guards["expected_assignment_id"]
        assert config["client_id"] == document
        assert config["scope"] == expected
        assert start.call_args.kwargs["fallback_metadata"] == {
            "registration_endpoint": metadata["registration_endpoint"]
        }
