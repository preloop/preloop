"""Tests for MCP server management endpoints."""

import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.models.mcp_server import MCPServer
from preloop.models.models.mcp_tool import MCPTool


@pytest.fixture(autouse=True)
def browser_person_session(client, test_user):
    """Browser redirects derive their assurance from the verified session."""
    from preloop.api.auth.jwt import create_access_token, user_auth_generation

    client.headers["Authorization"] = "Bearer " + create_access_token(
        {"sub": str(test_user.id)},
        auth_generation=user_auth_generation(test_user),
        auth_context={
            "amr": ["password"],
            "auth_account_id": str(test_user.account_id),
            "nsg": 0,
        },
    )


@pytest.fixture(autouse=True)
def mock_event_bus_connect():
    """Auto-mock the event bus connect method to avoid NATS connection attempts."""
    with patch(
        "preloop.sync.services.event_bus.EventBus.connect", new_callable=AsyncMock
    ) as mock_connect:
        yield mock_connect


@pytest.fixture(autouse=True)
def mock_mcp_client():
    """Auto-mock MCPClient to avoid actual connection attempts."""
    with patch("preloop.services.mcp_client_pool.MCPClient") as mock_client_class:
        mock_instance = AsyncMock()
        mock_instance.connect = AsyncMock()
        mock_instance.close = AsyncMock()
        mock_client_class.return_value = mock_instance
        yield mock_instance


@pytest.fixture(autouse=True)
def mock_tool_scan():
    """Auto-mock tool scanning to avoid actual MCP server connections."""
    with patch(
        "preloop.api.endpoints.mcp_servers.scan_mcp_server_tools",
        new_callable=AsyncMock,
    ) as mock_scan:
        mock_scan.return_value = []
        yield mock_scan


def test_oauth_lookup_is_account_scoped(test_user: models.User) -> None:
    """Reject malformed or unavailable targets before any provider action."""
    from fastapi import HTTPException

    from preloop.api.endpoints import mcp_servers

    db = MagicMock(spec=Session)
    target = uuid.uuid4()
    with patch.object(mcp_servers.crud_mcp_server, "get") as lookup:
        with pytest.raises(HTTPException) as invalid:
            mcp_servers._oauth_server(db, "invalid", test_user)
        assert invalid.value.status_code == 404
        lookup.assert_not_called()
        lookup.return_value = None
        with pytest.raises(HTTPException) as missing:
            mcp_servers._oauth_server(db, str(target), test_user)
        assert missing.value.status_code == 404
        lookup.assert_called_once_with(
            db, id=target, account_id=str(test_user.account_id)
        )
        lookup.return_value = models.MCPServer(id=target)
        assert (
            mcp_servers._oauth_server(db, str(target).upper(), test_user)
            is lookup.return_value
        )


def test_list_mcp_servers_empty(client: TestClient, db_session):
    """Test listing MCP servers when none exist."""
    response = client.get("/api/v1/mcp-servers")
    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize("count", [1, 12])
def test_list_oauth_servers_batches_state_without_decrypting(
    client: TestClient, db_session, test_user, count: int
) -> None:
    """Listing encrypted grants has constant query cost and never opens secrets."""
    from sqlalchemy import event

    from preloop.models import models
    from preloop.models.crud.upstream_mcp_oauth import crud_upstream_mcp_oauth

    for index in range(count):
        server = models.MCPServer(
            name=f"OAuth {index}",
            url=f"https://example.com/{index}/mcp",
            transport="http-streaming",
            auth_type="oauth",
            account_id=test_user.account_id,
            status="active",
        )
        db_session.add(server)
        db_session.flush()
        crud_upstream_mcp_oauth.protect_config(
            db_session,
            server,
            {"client_id": "public-client", "access_token": "private-token"},
        )
    db_session.commit()
    statements: list[str] = []

    def capture(conn, cursor, statement, parameters, context, executemany) -> None:
        if "upstream_mcp_oauth" in statement.lower():
            statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        with patch(
            "preloop.services.secret_service.SecretService.resolve_secret_reference",
            side_effect=AssertionError("Listing must not decrypt credentials"),
        ):
            response = client.get("/api/v1/mcp-servers")
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    assert response.status_code == 200
    assert len(response.json()) == count
    assert len(statements) == 1
    for server_data in response.json():
        assert server_data["connection_state"] == "connected"
        assert server_data["auth_config"] == {"client_id": "public-client"}

    # Editing fetches detail on demand, preserving redacted credential markers.
    server_data = response.json()[0]
    detail = client.get(f"/api/v1/mcp-servers/{server_data['id']}")
    assert detail.status_code == 200
    assert detail.json()["auth_config"]["access_token"] == "***REDACTED***"
    from preloop.models.crud import crud_mcp_server

    stored = db_session.get(models.MCPServer, uuid.UUID(server_data["id"]))
    crud_mcp_server.update(
        db_session,
        db_obj=stored,
        obj_in={"name": "Renamed OAuth", "auth_config": detail.json()["auth_config"]},
    )
    assert (
        crud_upstream_mcp_oauth.config_for_edit(db_session, stored)["access_token"]
        == "private-token"
    )


def test_list_mcp_servers_with_data(client: TestClient, db_session, test_user):
    """Test listing MCP servers with existing data.

    This test verifies that:
    1. MCP servers are properly retrieved from the database
    2. UUID fields (id, account_id) are correctly serialized to strings
    3. The response matches the MCPServerResponse schema
    """
    server = MCPServer(
        name="Test MCP Server",
        url="http://localhost:8080/mcp",
        transport="http-streaming",
        auth_type="none",
        account_id=test_user.account_id,
        status="active",
    )
    db_session.add(server)
    db_session.commit()
    db_session.refresh(server)

    response = client.get("/api/v1/mcp-servers")
    assert response.status_code == 200

    response_json = response.json()
    assert len(response_json) == 1

    server_data = response_json[0]
    assert server_data["name"] == "Test MCP Server"
    assert server_data["url"] == "http://localhost:8080/mcp"

    # Critical: Verify UUID fields are serialized to strings, not UUID objects
    assert isinstance(server_data["id"], str)
    assert isinstance(server_data["account_id"], str)
    assert server_data["id"] == str(server.id)
    assert server_data["account_id"] == str(server.account_id)


def test_create_mcp_server_success(client: TestClient, db_session, test_user):
    """Test creating an MCP server successfully.

    This test specifically verifies the bug fix:
    - account_id should be serialized to string in the response
    - The schema should accept UUID from the model and serialize it
    """
    server_data = {
        "name": "New MCP Server",
        "url": "http://localhost:8080/mcp",
        "transport": "http-streaming",
        "auth_type": "none",
    }

    response = client.post("/api/v1/mcp-servers", json=server_data)
    assert response.status_code == 201

    response_json = response.json()
    assert response_json["name"] == "New MCP Server"
    assert response_json["url"] == "http://localhost:8080/mcp"
    server_id = response_json["id"]
    listing = client.get("/api/v1/mcp-servers").json()
    assert listing[0]["owner_user_id"] == str(test_user.id)
    assert listing[0]["added_by"] == test_user.full_name
    assert client.get(f"/api/v1/mcp-servers/{server_id}").json()["added_by"] == (
        test_user.full_name
    )
    assert response_json["status"] == "active"

    # Critical: Verify UUID serialization (this is the bug we're testing for)
    assert isinstance(response_json["id"], str)
    assert isinstance(response_json["account_id"], str)

    # Verify the UUID can be parsed
    try:
        uuid.UUID(response_json["id"])
        uuid.UUID(response_json["account_id"])
    except ValueError:
        pytest.fail("id or account_id is not a valid UUID string")

    # Verify it was actually saved to the database
    server_id = uuid.UUID(response_json["id"])
    db_server = db_session.query(MCPServer).filter(MCPServer.id == server_id).first()
    assert db_server is not None
    assert db_server.name == "New MCP Server"
    assert db_server.account_id == test_user.account_id


def test_create_mcp_server_duplicate_name(client: TestClient, db_session, test_user):
    """Test creating an MCP server with a duplicate name."""
    # Create first server
    server = MCPServer(
        name="Duplicate Server",
        url="http://localhost:8080/mcp",
        transport="http-streaming",
        auth_type="none",
        account_id=test_user.account_id,
        status="active",
    )
    db_session.add(server)
    db_session.commit()

    # Try to create another with the same name
    server_data = {
        "name": "Duplicate Server",
        "url": "http://localhost:9090/mcp",
        "transport": "http-streaming",
        "auth_type": "none",
    }

    response = client.post("/api/v1/mcp-servers", json=server_data)
    assert response.status_code == 400
    assert "already exists" in response.json()["detail"]


def test_create_mcp_server_with_connection_error(
    client: TestClient, db_session, test_user, mock_mcp_client
):
    """Test creating an MCP server when connection validation fails.

    The server should still be created but with error status.
    """
    # Make the mock client raise an error on connect
    mock_mcp_client.connect.side_effect = ConnectionRefusedError("Connection refused")

    server_data = {
        "name": "Failing Server",
        "url": "http://unreachable:8080/mcp",
        "transport": "http-streaming",
        "auth_type": "none",
    }

    response = client.post("/api/v1/mcp-servers", json=server_data)
    assert response.status_code == 201

    response_json = response.json()
    assert response_json["name"] == "Failing Server"
    assert response_json["status"] == "error"
    assert response_json["last_error"] is not None
    assert "Could not connect" in response_json["last_error"]
    assert "reachability from Preloop" in response_json["last_error"]

    # Still verify UUID serialization works even with error status
    assert isinstance(response_json["id"], str)
    assert isinstance(response_json["account_id"], str)


def test_get_mcp_server_success(client: TestClient, db_session, test_user):
    """Test getting a single MCP server by ID."""
    server = MCPServer(
        name="Test Server",
        url="http://localhost:8080/mcp",
        transport="http-streaming",
        auth_type="none",
        account_id=test_user.account_id,
        status="active",
    )
    db_session.add(server)
    db_session.commit()
    db_session.refresh(server)

    response = client.get(f"/api/v1/mcp-servers/{server.id}")
    assert response.status_code == 200

    response_json = response.json()
    assert response_json["name"] == "Test Server"
    assert isinstance(response_json["id"], str)
    assert isinstance(response_json["account_id"], str)


def test_get_mcp_server_not_found(client: TestClient, db_session, test_user):
    """Test getting a non-existent MCP server."""
    fake_id = uuid.uuid4()
    response = client.get(f"/api/v1/mcp-servers/{fake_id}")
    assert response.status_code == 404


def test_list_mcp_server_tools_returns_discovered_tools(
    client: TestClient, db_session, test_user
):
    """Regression test: listing discovered tools must not 500.

    ``GET /api/v1/mcp-servers/{id}/tools`` validates ORM ``MCPTool`` rows whose
    ``id`` and ``mcp_server_id`` are UUIDs. The response schema must accept
    those UUIDs and serialize them to strings instead of raising a validation
    error, which the endpoint previously surfaced as a 500.
    """
    server = MCPServer(
        name="Tools Server",
        url="http://localhost:8080/mcp",
        transport="http-streaming",
        auth_type="none",
        account_id=test_user.account_id,
        status="active",
    )
    db_session.add(server)
    db_session.commit()
    db_session.refresh(server)

    tool = MCPTool(
        mcp_server_id=server.id,
        name="create_issue",
        description="Create an issue",
        input_schema={"type": "object", "properties": {}},
        discovered_at="2026-01-01T00:00:00Z",
    )
    db_session.add(tool)
    db_session.commit()
    db_session.refresh(tool)

    response = client.get(f"/api/v1/mcp-servers/{server.id}/tools")
    assert response.status_code == 200

    payload = response.json()
    assert len(payload) == 1
    assert payload[0]["name"] == "create_issue"
    assert payload[0]["input_schema"] == {"type": "object", "properties": {}}
    # UUID fields must round-trip as strings, not raw UUIDs.
    assert isinstance(payload[0]["id"], str)
    assert isinstance(payload[0]["mcp_server_id"], str)
    assert payload[0]["id"] == str(tool.id)
    assert payload[0]["mcp_server_id"] == str(server.id)


def _oauth_server(db_session, test_user):
    server = MCPServer(
        name="OAuth Server",
        url="https://ext.example/mcp",
        transport="http-streaming",
        auth_type="oauth",
        account_id=test_user.account_id,
        status="active",
    )
    db_session.add(server)
    db_session.commit()
    db_session.refresh(server)
    return server


def test_oauth_start_link_opens_one_sign_in(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    synthetic_oauth: list,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A used link is refused; a link the provider failed on is not used up."""
    from preloop.api.endpoints import mcp_servers as endpoint
    from preloop.models.crud import crud_mcp_server
    from preloop.services.upstream_mcp_oauth import OAuthError

    server = crud_mcp_server.create(
        db_session,
        obj_in={
            "name": "Example",
            "account_id": test_user.account_id,
            "url": "https://ext.example/mcp",
            "auth_type": "oauth",
            "auth_config": {"scope": "read"},
            "status": "active",
        },
    )
    path = f"/api/v1/mcp-servers/{server.id}/oauth"

    def link() -> str:
        return client.post(path + "/authorize-token").json()["authorize_token"]

    def open_link(code: str) -> int:
        return client.get(
            path + "/authorize", params={"code": code}, follow_redirects=False
        ).status_code

    with monkeypatch.context() as outage:

        async def unavailable(*args: object) -> None:
            raise OAuthError("Provider unavailable")

        outage.setattr(endpoint, "discover", unavailable)
        ticket = link()
        assert open_link(ticket) != 302

    assert open_link(ticket) == 302
    assert open_link(ticket) == 401
    assert open_link(link()) == 302


def test_oauth_authorize_token_is_short_lived_and_scoped(
    client: TestClient, db_session, test_user
):
    """The mint endpoint returns a purpose- and server-scoped token."""
    import jwt

    from preloop.api.auth.jwt import ALGORITHM, SECRET_KEY

    server = _oauth_server(db_session, test_user)
    resp = client.post(f"/api/v1/mcp-servers/{server.id}/oauth/authorize-token")
    assert resp.status_code == 200
    token = resp.json()["authorize_token"]

    payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    assert payload["purpose"] == "mcp_oauth_authorize"
    assert payload["server_id"] == str(server.id)
    assert payload["sub"] == str(test_user.id)
    assert payload["amr"] == ["password"]
    assert payload["auth_account_id"] == str(test_user.account_id)


def test_oauth_authorize_rejects_plain_access_token(
    client: TestClient, db_session, test_user
):
    """A reusable access token must NOT be accepted at the authorize endpoint."""
    from preloop.api.auth.jwt import create_access_token

    server = _oauth_server(db_session, test_user)
    # A normal access token (no purpose claim) — the old vulnerable form.
    plain = create_access_token({"sub": str(test_user.id), "scopes": []})
    resp = client.get(
        f"/api/v1/mcp-servers/{server.id}/oauth/authorize?code={plain}",
        follow_redirects=False,
    )
    assert resp.status_code == 401


def test_oauth_authorize_rejects_token_for_other_server(
    client: TestClient, db_session, test_user
):
    """An authorize token minted for one server can't be used for another."""
    from datetime import timedelta

    from preloop.api.auth.jwt import create_access_token

    server = _oauth_server(db_session, test_user)
    other_token = create_access_token(
        {
            "sub": str(test_user.id),
            "purpose": "mcp_oauth_authorize",
            "server_id": str(uuid.uuid4()),
        },
        expires_delta=timedelta(seconds=120),
    )
    resp = client.get(
        f"/api/v1/mcp-servers/{server.id}/oauth/authorize?code={other_token}",
        follow_redirects=False,
    )
    assert resp.status_code == 401


def test_update_mcp_server_success(client: TestClient, db_session, test_user):
    """Test updating an MCP server."""
    server = MCPServer(
        name="Original Name",
        url="http://localhost:8080/mcp",
        transport="http-streaming",
        auth_type="none",
        account_id=test_user.account_id,
        status="active",
    )
    db_session.add(server)
    db_session.commit()
    db_session.refresh(server)

    update_data = {
        "name": "Updated Name",
        "status": "disabled",
    }

    response = client.put(f"/api/v1/mcp-servers/{server.id}", json=update_data)
    assert response.status_code == 200

    response_json = response.json()
    assert response_json["name"] == "Updated Name"
    assert response_json["status"] == "disabled"

    # Verify UUID serialization on update
    assert isinstance(response_json["id"], str)
    assert isinstance(response_json["account_id"], str)


def test_delete_mcp_server_success(client: TestClient, db_session, test_user):
    """Test deleting an MCP server."""
    server = MCPServer(
        name="Server to Delete",
        url="http://localhost:8080/mcp",
        transport="http-streaming",
        auth_type="none",
        account_id=test_user.account_id,
        status="active",
    )
    db_session.add(server)
    db_session.commit()
    db_session.refresh(server)

    response = client.delete(f"/api/v1/mcp-servers/{server.id}")
    assert response.status_code == 200

    # Verify the server is deleted from database
    deleted = db_session.query(MCPServer).filter(MCPServer.id == server.id).first()
    assert deleted is None


def test_delete_mcp_server_not_found(client: TestClient, db_session, test_user):
    """Test deleting a non-existent MCP server."""
    fake_id = uuid.uuid4()
    response = client.delete(f"/api/v1/mcp-servers/{fake_id}")
    assert response.status_code == 404


def test_schema_serialization_with_real_model(db_session, test_user):
    """Direct unit test for schema serialization with real database model.

    This test verifies the fix at the schema level:
    - MCPServer model has account_id as UUID
    - MCPServerResponse schema should accept UUID and serialize to string
    """
    from preloop.models.schemas.mcp_server import MCPServerResponse

    # Create a real MCPServer model instance with UUID account_id
    server = MCPServer(
        name="Schema Test Server",
        url="http://localhost:8080/mcp",
        transport="http-streaming",
        auth_type="none",
        account_id=test_user.account_id,  # This is a UUID
        status="active",
    )
    db_session.add(server)
    db_session.commit()
    db_session.refresh(server)

    # Verify the model has UUID types
    assert isinstance(server.id, uuid.UUID)
    assert isinstance(server.account_id, uuid.UUID)

    # This should not raise a ValidationError anymore
    response = MCPServerResponse.model_validate(server)

    # Verify the response has serialized UUIDs to strings
    response_dict = response.model_dump()
    assert isinstance(response_dict["id"], str)
    assert isinstance(response_dict["account_id"], str)
    assert response_dict["id"] == str(server.id)
    assert response_dict["account_id"] == str(server.account_id)


def _server_row(db_session, test_user, name="Evict Server", token="TOKEN-A"):
    server = MCPServer(
        name=name,
        url="http://localhost:8080/mcp",
        transport="http-streaming",
        auth_type="bearer",
        auth_config={"token": token},
        account_id=test_user.account_id,
        status="active",
    )
    db_session.add(server)
    db_session.commit()
    db_session.refresh(server)
    return server


def test_update_mcp_server_evicts_pooled_client(
    client: TestClient, db_session, test_user
):
    """PUT drops this process's pooled client so the new token is used (#1365)."""
    server = _server_row(db_session, test_user)
    pool = AsyncMock()
    with patch(
        "preloop.services.mcp_client_pool.get_mcp_client_pool", return_value=pool
    ):
        response = client.put(
            f"/api/v1/mcp-servers/{server.id}",
            json={"auth_config": {"token": "TOKEN-B"}},
        )
    assert response.status_code == 200
    pool.close_client.assert_awaited_once_with(str(server.id))
    db_session.refresh(server)
    assert server.auth_config == {"token": "TOKEN-B"}


def test_delete_mcp_server_evicts_client_and_unregisters_tools(
    client: TestClient, db_session, test_user
):
    """DELETE evicts the pooled client and removes local wrappers (#1365, #1366)."""
    from preloop.services import mcp_http

    server = _server_row(db_session, test_user, name="Delete Evict")
    db_session.add(
        MCPTool(
            mcp_server_id=server.id,
            name="read_scope",
            description="d",
            input_schema={"type": "object", "properties": {}},
            discovered_at="2026-01-01T00:00:00Z",
        )
    )
    db_session.commit()
    pool = AsyncMock()
    fake_mcp = MagicMock()
    with (
        patch(
            "preloop.services.mcp_client_pool.get_mcp_client_pool",
            return_value=pool,
        ),
        patch.object(mcp_http, "_dynamic_fastmcp_instance", fake_mcp),
    ):
        response = client.delete(f"/api/v1/mcp-servers/{server.id}")
    assert response.status_code == 200
    pool.close_client.assert_awaited_once_with(str(server.id))
    fake_mcp.unregister_proxied_tools.assert_called_once_with(
        str(test_user.account_id), str(server.id), ["read_scope"]
    )


def test_create_mcp_server_authentication_error_is_actionable_and_safe(
    client: TestClient, db_session, mock_mcp_client
):
    """Failed validation persists the safe cause rather than a TaskGroup wrapper."""
    import httpx

    request = httpx.Request("GET", "https://example.com/mcp?token=private")
    response = httpx.Response(401, request=request)
    error = httpx.HTTPStatusError("token=private", request=request, response=response)
    mock_mcp_client.connect.side_effect = ExceptionGroup("opaque TaskGroup", [error])
    result = client.post(
        "/api/v1/mcp-servers",
        json={
            "name": "Example auth server",
            "url": "https://example.com/mcp",
            "transport": "http-streaming",
            "auth_type": "none",
        },
    )
    assert result.status_code == 201
    assert result.json()["status"] == "error"
    assert "HTTP 401" in result.json()["last_error"]
    assert "authentication" in result.json()["last_error"]
    assert "private" not in result.json()["last_error"]
    assert "TaskGroup" not in result.json()["last_error"]


@pytest.fixture
def synthetic_oauth(monkeypatch, request):
    """A synthetic provider with a separate issuer and configurable client authentication."""
    import json

    import httpx
    from preloop.services.upstream_mcp_oauth import OAuthHTTP
    from preloop.api.endpoints import mcp_servers

    registered_auth = getattr(request, "param", {"token_endpoint_auth_method": "none"})
    document_client = registered_auth in ("document", "document_with_dcr")
    requests = []
    resource = "https://ext.example/mcp"
    issuer = "https://identity.example.com"

    async def resolve(host, port):
        return ["93.184.216.34"]

    def handle(request):
        requests.append(request)
        path = request.url.path
        if document_client and path.endswith("/oauth/client.json"):
            return httpx.Response(200, json=mcp_servers.mcp_oauth_client_metadata())
        if path == "/mcp/":
            return httpx.Response(
                301, headers={"location": "https://other.example.com"}
            )
        if path == "/mcp":
            if (
                registered_auth == "document"
                and request.url.query != b"split_writes=true"
            ):
                return httpx.Response(404)
            return httpx.Response(
                401,
                headers={
                    "WWW-Authenticate": (
                        'Bearer resource_metadata="https://ext.example'
                        '/.well-known/oauth-protected-resource/mcp"'
                        + (
                            ', scope="read write"'
                            if registered_auth == "document_with_dcr"
                            else ""
                        )
                    )
                },
            )
        if path == "/.well-known/oauth-protected-resource/mcp":
            return httpx.Response(
                200, json={"resource": resource, "authorization_servers": [issuer]}
            )
        if path == "/.well-known/oauth-authorization-server":
            return httpx.Response(
                200,
                json={
                    "issuer": issuer,
                    "authorization_endpoint": issuer + "/authorize",
                    "token_endpoint": issuer + "/token",
                    "registration_endpoint": issuer + "/register",
                    "client_id_metadata_document_supported": document_client,
                },
            )
        if path == "/register":
            if registered_auth == "document":
                return httpx.Response(400, json={"error": "invalid_client_metadata"})
            return httpx.Response(
                201,
                json={
                    "client_id": "synthetic-public-client",
                    "redirect_uris": json.loads(request.content)["redirect_uris"],
                    **({} if document_client else registered_auth),
                },
            )
        if path == "/token":
            from urllib.parse import parse_qs

            code = parse_qs(request.content.decode()).get("code")
            if code == ["reject-client"]:
                return httpx.Response(401, json={"error": "invalid_client"})
            return httpx.Response(
                200,
                json={
                    "access_token": (
                        "personal-access"
                        if code == ["member-code"]
                        else "synthetic-access-token"
                    ),
                    "refresh_token": "synthetic-refresh-token",
                    "expires_in": 3600,
                },
            )
        return httpx.Response(404)

    monkeypatch.setattr(
        mcp_servers,
        "OAuthHTTP",
        lambda: OAuthHTTP(transport=httpx.MockTransport(handle), resolver=resolve),
    )
    return requests


@pytest.mark.parametrize(
    "synthetic_oauth, auth_method, client_secret",
    [
        ({"token_endpoint_auth_method": "none"}, "none", None),
        (
            {
                "token_endpoint_auth_method": "client_secret_post",
                "client_secret": "fixture-oauth-secret",
            },
            "client_secret_post",
            "fixture-oauth-secret",
        ),
        (
            {"client_secret": "fixture secret:+", "client_id": "fixture client:+"},
            "client_secret_basic",
            "fixture secret:+",
        ),
    ],
    indirect=["synthetic_oauth"],
)
def test_oauth_durable_callback_and_disconnect(
    client,
    db_session,
    test_user,
    synthetic_oauth,
    auth_method: str,
    client_secret: str | None,
) -> None:
    from base64 import b64decode
    from urllib.parse import parse_qs, urlsplit

    from preloop.models import models
    from preloop.models.crud.upstream_mcp_oauth import crud_upstream_mcp_oauth

    server = _oauth_server(db_session, test_user)
    ticket = client.post(
        f"/api/v1/mcp-servers/{server.id}/oauth/authorize-token"
    ).json()["authorize_token"]
    authorization = client.get(
        f"/api/v1/mcp-servers/{server.id}/oauth/authorize",
        params={"code": ticket},
        follow_redirects=False,
    )
    assert authorization.status_code == 302
    assert authorization.headers["referrer-policy"] == "no-referrer"
    state = parse_qs(urlsplit(authorization.headers["location"]).query)["state"][0]
    assert (
        client.get(f"/api/v1/mcp-servers/{server.id}").json()["connection_state"]
        == "connecting"
    )
    callback = client.get(
        "/api/v1/mcp-servers/oauth/callback",
        params={"code": "synthetic-code", "state": state},
        follow_redirects=False,
    )
    assert callback.status_code == 302
    assert callback.headers["location"].endswith("setup_mcp=success")
    read = client.get(f"/api/v1/mcp-servers/{server.id}").json()
    assert read["connection_state"] == "connected"
    assert read["status"] == "active" and read["last_error"] is None
    assert read["auth_config"]["access_token"] == "***REDACTED***"
    assert "synthetic-access-token" not in str(read)
    assert "synthetic-refresh-token" not in str(read)
    token_request = next(req for req in synthetic_oauth if req.url.path == "/token")
    token_body = parse_qs(token_request.content.decode())
    if auth_method == "client_secret_basic":
        scheme, encoded = token_request.headers["Authorization"].split()
        assert scheme == "Basic"
        assert (
            b64decode(encoded).decode() == "fixture+client%3A%2B:fixture+secret%3A%2B"
        )
        assert "client_id" not in token_body
    else:
        assert "Authorization" not in token_request.headers
        assert token_body["client_id"] == ["synthetic-public-client"]
    assert token_body.get("client_secret") == (
        [client_secret] if auth_method == "client_secret_post" else None
    )
    if client_secret:
        assert client_secret not in str(read)
        assert "client_secret" not in (server.auth_config or {})
        snapshot = crud_upstream_mcp_oauth.setup(
            db_session, server.id, server.account_id
        )
        assert snapshot.config["client_secret"] == client_secret

    # Echoed write-only markers must preserve the encrypted grant.
    edit = client.put(
        f"/api/v1/mcp-servers/{server.id}",
        json={"auth_config": read["auth_config"], "name": "Renamed"},
    )
    assert edit.status_code == 200
    assert edit.json()["connection_state"] == "connected"
    assert (
        client.get(
            "/api/v1/mcp-servers/oauth/callback",
            params={"code": "synthetic-code", "state": state},
        ).status_code
        == 400
    )
    assert sum(request.url.path == "/token" for request in synthetic_oauth) == 1
    disconnected = client.post(f"/api/v1/mcp-servers/{server.id}/oauth/disconnect")
    assert disconnected.status_code == 200
    assert disconnected.json()["connection_state"] == "disconnected"
    assert "access_token" not in disconnected.json()["auth_config"]
    assert db_session.query(models.UpstreamMCPOAuthTransaction).count() == 0


@pytest.mark.parametrize("synthetic_oauth", ["document"], indirect=True)
def test_second_endpoint_signs_in_with_public_document(
    client: TestClient,
    synthetic_oauth: list,
    monkeypatch: pytest.MonkeyPatch,
    mock_tool_scan: AsyncMock,
) -> None:
    """Save both endpoints and complete the split server's browser-bound callback."""
    from urllib.parse import parse_qs, urlsplit

    monkeypatch.setenv("PRELOOP_URL", "https://console.example.com")
    resource = "https://ext.example/mcp"
    servers = []
    for name, url in [
        ("Default", resource),
        ("Split", resource + "?split_writes=true"),
    ]:
        response = client.post(
            "/api/v1/mcp-servers", json={"name": name, "url": url, "auth_type": "oauth"}
        )
        assert response.is_success
        assert response.json()["url"] == url
        servers.append(response.json()["id"])
    base = f"/api/v1/mcp-servers/{servers[1]}/oauth"
    ticket = client.post(base + "/authorize-token").json()["authorize_token"]
    consent = client.get(
        base + "/authorize", params={"code": ticket}, follow_redirects=False
    )
    assert consent.status_code == 302
    params = parse_qs(urlsplit(consent.headers["location"]).query)
    document = "https://console.example.com/api/v1/mcp-servers/oauth/client.json"
    assert params["client_id"] == [document]
    assert params["resource"] == [resource]
    pending = client.get(f"/api/v1/mcp-servers/{servers[1]}").json()
    assert (
        pending["last_error"]
        == "Sign-in not completed. Client metadata document (CIMD)."
    )
    callback = client.get(
        str(client.base_url).replace("http:", "https:").rstrip("/")
        + "/api/v1/mcp-servers/oauth/callback",
        params={"code": "fixture", "state": params["state"][0]},
        follow_redirects=False,
    )
    assert callback.headers["location"].endswith("setup_mcp=success")
    assert str(mock_tool_scan.await_args.args[0]) == servers[1]
    assert (
        client.get(f"/api/v1/mcp-servers/{servers[1]}").json()["connection_state"]
        == "connected"
    )
    assert (
        client.get(f"/api/v1/mcp-servers/{servers[0]}").json()["connection_state"]
        == "disconnected"
    )
    assert all(req.url.path != "/register" for req in synthetic_oauth)
    token = next(req for req in synthetic_oauth if req.url.path == "/token")
    assert parse_qs(token.content.decode())["client_id"] == [document]


@pytest.mark.parametrize("synthetic_oauth", ["document_with_dcr"], indirect=True)
@pytest.mark.parametrize("personal", [False, True])
@pytest.mark.parametrize(
    "rejection", ["invalid_client_metadata", "invalid_client", "token_endpoint"]
)
def test_rejected_document_restarts_once_with_dcr(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    synthetic_oauth: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
    personal: bool,
    rejection: str,
) -> None:
    """Replace a bound CIMD attempt with a fresh grant for the same principal."""
    from urllib.parse import parse_qs, urlsplit

    from preloop.models.crud import crud_mcp_server
    from preloop.models.crud.upstream_mcp_oauth import crud_upstream_mcp_oauth

    begin = MagicMock(wraps=crud_upstream_mcp_oauth.begin)
    monkeypatch.setattr(crud_upstream_mcp_oauth, "begin", begin)

    monkeypatch.setenv("PRELOOP_URL", "https://console.example.com")
    server = crud_mcp_server.create(
        db_session,
        obj_in={
            "name": "Example",
            "account_id": test_user.account_id,
            "url": "https://ext.example/mcp",
            "auth_type": "oauth",
            "auth_config": {"scope": "read"},
            "connection_mode": "per_member" if personal else "shared",
            "status": "active",
        },
    )
    base = f"/api/v1/mcp-servers/{server.id}/oauth"
    path = f"/api/v1/upstream-connections/{server.id}" if personal else base
    ticket = client.post(path + "/authorize-token").json()["authorize_token"]
    first = client.get(
        base + "/authorize", params={"code": ticket}, follow_redirects=False
    )
    original = parse_qs(urlsplit(first.headers["location"]).query)
    assert original["client_id"][0].endswith("/client.json")
    callback = "https://testserver/api/v1/mcp-servers/oauth/callback"
    denied = {"state": original["state"][0]}
    if rejection == "token_endpoint":
        denied["code"] = "reject-client"
    else:
        denied["error"] = rejection
    # A missing browser cookie must never authorize a registration POST.
    unbound = client.get(
        callback.replace("https:", "http:"), params=denied, follow_redirects=False
    )
    assert unbound.status_code == 400
    ambiguous = client.get(
        callback,
        params={"state": denied["state"], "error": ["access_denied", "invalid_client"]},
        follow_redirects=False,
    )
    assert ambiguous.status_code == 400
    assert all(r.url.path != "/register" for r in synthetic_oauth)
    retry = client.get(callback, params=denied, follow_redirects=False)
    assert retry.status_code == 302
    params = parse_qs(urlsplit(retry.headers["location"]).query)
    assert params["client_id"] == ["synthetic-public-client"]
    assert params["scope"] == ["read"]
    assert params["state"] != original["state"]
    assert params["code_challenge"] != original["code_challenge"]
    initial, restarted = begin.call_args_list
    assert initial.kwargs["user_id"] == restarted.kwargs["user_id"] == test_user.id
    assert restarted.kwargs["browser_nonce"] != initial.kwargs["browser_nonce"]
    assert restarted.kwargs["verifier"] != initial.kwargs["verifier"]
    assert initial.kwargs["fallback_metadata"] == {
        "registration_endpoint": "https://identity.example.com/register"
    }
    assert restarted.kwargs["fallback_metadata"] is None
    assert "registration_endpoint" not in repr(restarted.args[1])
    assert "registration_endpoint" not in restarted.kwargs["config"]
    assert client.get(callback, params=denied).status_code == 400
    wrong_issuer = client.get(
        callback,
        params={
            "state": params["state"][0],
            "iss": "https://other.example.com",
            "code": "fixture",
        },
        follow_redirects=False,
    )
    assert wrong_issuer.status_code == 400
    result = client.get(
        callback,
        params={
            "state": params["state"][0],
            **({"code": "fixture"} if personal else {"error": "invalid_client"}),
        },
        follow_redirects=False,
    )
    if personal:
        assert result.headers["location"].endswith(
            f"connect={server.id}&result=connected"
        )
    else:
        assert result.status_code == 400 and "invalid_client" in result.text
    assert sum(r.url.path == "/register" for r in synthetic_oauth) == 1
    assert sum(r.url.path == "/token" for r in synthetic_oauth) == (
        int(personal) + int(rejection == "token_endpoint")
    )


@pytest.mark.parametrize("synthetic_oauth", ["document_with_dcr"], indirect=True)
@pytest.mark.parametrize("personal", [False, True])
@pytest.mark.parametrize("explicit", [False, True])
def test_document_selection_survives_successful_setup(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    synthetic_oauth: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
    personal: bool,
    explicit: bool,
) -> None:
    """Keep automatic CIMD eligible after discovery without overriding a pinned ID."""
    from urllib.parse import parse_qs, urlsplit

    from preloop.models.crud import crud_mcp_server
    from preloop.models.crud.upstream_mcp_oauth import crud_upstream_mcp_oauth

    monkeypatch.setenv("PRELOOP_URL", "https://console.example.com")
    document = "https://console.example.com/api/v1/mcp-servers/oauth/client.json"
    server = crud_mcp_server.create(
        db_session,
        obj_in={
            "name": "Example",
            "account_id": test_user.account_id,
            "url": "https://ext.example/mcp",
            "auth_type": "oauth",
            "auth_config": {"client_id": document} if explicit else {},
            "connection_mode": "per_member" if personal else "shared",
            "status": "active",
        },
    )
    base = f"/api/v1/mcp-servers/{server.id}/oauth"
    callback = "https://testserver/api/v1/mcp-servers/oauth/callback"

    def authorize(path: str) -> str:
        """Return the state for a fresh browser-bound attempt."""
        ticket = client.post(path + "/authorize-token").json()["authorize_token"]
        response = client.get(
            base + "/authorize", params={"code": ticket}, follow_redirects=False
        )
        query = parse_qs(urlsplit(response.headers["location"]).query)
        assert query["client_id"] == [document]
        return query["state"][0]

    completed = client.get(
        callback,
        params={"state": authorize(base), "code": "fixture"},
        follow_redirects=False,
    )
    assert completed.status_code == 302
    grant = crud_upstream_mcp_oauth.prepare(db_session, server.id)
    assert grant and grant.config["client_id"] == document
    refresh = crud_upstream_mcp_oauth.prepare(
        db_session, server.id, force_version=grant.version
    )
    assert refresh and refresh.lease_id and refresh.config["client_id"] == document
    assert crud_upstream_mcp_oauth.complete(
        db_session, refresh, {**refresh.config, "access_token": "refreshed"}
    )
    refreshed = crud_upstream_mcp_oauth.prepare(db_session, server.id)
    assert refreshed
    failed = crud_upstream_mcp_oauth.prepare(
        db_session, server.id, force_version=refreshed.version
    )
    assert failed and failed.lease_id
    crud_upstream_mcp_oauth.fail(db_session, failed)
    listed = client.get("/api/v1/mcp-servers").json()[0]
    assert listed["connection_state"] == "reconnect_required"
    assert listed["last_error"] is None
    assert listed["status"] == "active"
    path = f"/api/v1/upstream-connections/{server.id}" if personal else base
    result = client.get(
        callback,
        params={"state": authorize(path), "error": "invalid_client"},
        follow_redirects=False,
    )
    if explicit:
        assert result.status_code == 400
        assert all(r.url.path != "/register" for r in synthetic_oauth)
    else:
        assert result.status_code == 302
        assert parse_qs(urlsplit(result.headers["location"]).query)["client_id"] == [
            "synthetic-public-client"
        ]
        assert sum(r.url.path == "/register" for r in synthetic_oauth) == 1


@pytest.mark.parametrize("synthetic_oauth", ["document_with_dcr"], indirect=True)
@pytest.mark.parametrize(
    ("error", "explicit"),
    [("access_denied", False), ("invalid_scope", False), ("invalid_client", True)],
)
def test_no_dcr_on_denial_scope_error_or_explicit_client(
    client: TestClient,
    synthetic_oauth: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
    error: str,
    explicit: bool,
) -> None:
    """Only an auto-selected document can trigger fallback on a client error."""
    from urllib.parse import parse_qs, urlsplit

    monkeypatch.setenv("PRELOOP_URL", "https://console.example.com")
    document = "https://console.example.com/api/v1/mcp-servers/oauth/client.json"
    server = client.post(
        "/api/v1/mcp-servers",
        json={
            "name": "Example",
            "url": "https://ext.example/mcp",
            "auth_type": "oauth",
            "auth_config": {"client_id": document} if explicit else {},
        },
    ).json()
    base = f"/api/v1/mcp-servers/{server['id']}/oauth"
    ticket = client.post(base + "/authorize-token").json()["authorize_token"]
    first = client.get(
        base + "/authorize", params={"code": ticket}, follow_redirects=False
    )
    state = parse_qs(urlsplit(first.headers["location"]).query)["state"][0]
    response = client.get(
        "https://testserver/api/v1/mcp-servers/oauth/callback",
        params={"state": state, "error": error},
        follow_redirects=False,
    )
    assert response.status_code == 400 and error in response.text
    assert all(r.url.path != "/register" for r in synthetic_oauth)


@pytest.mark.parametrize("synthetic_oauth", ["document_with_dcr"], indirect=True)
@pytest.mark.parametrize("change", ["none", "key", "member", "reassigned", "hidden"])
def test_service_document_retry_keeps_the_reviewed_assignment(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    synthetic_oauth: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
    mock_tool_scan: AsyncMock,
    change: str,
) -> None:
    """Only the original service can reach identity review after a second consent."""
    from urllib.parse import parse_qs, urlsplit

    from preloop.models.crud import crud_mcp_server, upstream_connections
    from preloop.models.crud.managed_agent import crud_managed_agent
    from preloop.models.crud.upstream_mcp_oauth import (
        OAuthContextError,
        crud_upstream_mcp_oauth,
    )

    monkeypatch.setenv("PRELOOP_URL", "https://console.example.com")
    server = crud_mcp_server.create(
        db_session,
        obj_in={
            "name": "Example",
            "url": "https://ext.example/mcp",
            "account_id": test_user.account_id,
            "auth_type": "oauth",
            "connection_mode": "per_member",
            "auth_config": {"access_token": "discovery"},
            "status": "active",
        },
    )
    agent = crud_managed_agent.create_custom_agent(
        db_session, account_id=test_user.account_id, display_name="Example"
    )

    def assign(mode: str = "service", token: str | None = None) -> uuid.UUID | None:
        """Replace only the synthetic caller's grant."""
        return upstream_connections.assign(
            db_session,
            server,
            agent_id=agent.id,
            key_id=None,
            mode=mode,
            user_id=test_user.id if mode == "member" else None,
            token=token,
        )

    binding = assign()
    path = f"/api/v1/upstream-connections/{server.id}/assignments/agent/{agent.id}"
    ticket = client.post(path + "/authorize-token").json()["authorize_token"]
    start = client.get(
        f"/api/v1/mcp-servers/{server.id}/oauth/authorize",
        params={"code": ticket},
        follow_redirects=False,
    )
    original = parse_qs(urlsplit(start.headers["location"]).query)
    assert original["scope"] == ["read write"]
    row = upstream_connections.owned(db_session, server, {"agent_id": agent.id})
    assert row is not None
    previous = row.authorization_id
    callback = "https://testserver/api/v1/mcp-servers/oauth/callback"
    retry = client.get(
        callback,
        params={"state": original["state"][0], "error": "unauthorized_client"},
        follow_redirects=False,
    )
    second = parse_qs(urlsplit(retry.headers["location"]).query)
    assert second["scope"] == original["scope"]
    assert second["resource"] == original["resource"]
    assert second["redirect_uri"] == original["redirect_uri"]
    assert second["client_id"] == ["synthetic-public-client"]
    pending = client.get(path).json()
    assert pending["id"] == str(binding)
    assert pending["state"] == "connecting"
    assert pending["authorization_id"] is None
    current = row.authorization_id
    assert current != previous
    assert sum(r.url.path == "/register" for r in synthetic_oauth) == 1

    if change == "hidden":
        monkeypatch.setattr(
            "preloop.plugins.account_hooks.filter_viewable", lambda *_: []
        )
    elif change == "reassigned":
        # A legacy reconnect cannot replace the pending authorization. Only
        # a reviewed replacement should invalidate the second consent.
        assert client.put(path, json={"mode": "service"}).status_code == 409
        assert client.get(path).json() == pending
        replacement = client.put(
            path,
            json={
                "mode": "service",
                "expected_assignment_id": pending["id"],
                "expected_grant_revision": str(server.grant_revision),
            },
        )
        assert replacement.status_code == 204
        assert replacement.headers["X-Assignment-Id"] != pending["id"]
    elif change != "none":
        assert (
            assign(
                "member" if change == "member" else "service",
                "restricted" if change == "key" else None,
            )
            != binding
        )
    params = {"state": second["state"][0], "code": "fixture"}
    result = client.get(callback, params=params, follow_redirects=False)
    assert (
        client.get(callback, params=params, follow_redirects=False).status_code == 400
    )
    assert sum(r.url.path == "/token" for r in synthetic_oauth) == int(change == "none")
    mock_tool_scan.assert_not_awaited()
    assert result.status_code == (302 if change == "none" else 400)
    discovery = crud_upstream_mcp_oauth.prepare(db_session, server.id)
    assert discovery and discovery.config["access_token"] == "discovery"
    if change == "hidden":
        return
    saved = client.get(path).json()
    if change == "none":
        assert result.headers["location"].endswith(
            f"/console/agents/{agent.id}?tab=credentials&assign={server.id}"
        )
        assert saved["id"] == str(binding)
        assert saved["state"] == "confirmation_required"
        assert saved["authorization_id"] == str(current)
    elif change == "member":
        assert saved["mode"] == "member" and saved["consented_at"] is None
        assert saved["state"] == "consent_required"
        return
    elif change == "reassigned":
        assert saved["state"] == "disconnected"
    row = upstream_connections.owned(db_session, server, {"agent_id": agent.id})
    assert row is not None
    if change == "key":
        assert row.is_service_key
        assert upstream_connections.credentials(row) == {"api_key": "restricted"}
    with pytest.raises(OAuthContextError):
        crud_upstream_mcp_oauth.prepare(db_session, server.id, connection_id=row.id)


@pytest.mark.parametrize("synthetic_oauth", ["document_with_dcr"], indirect=True)
@pytest.mark.parametrize(
    "change",
    [
        "initial_generation",
        "generation",
        "hidden",
        "during_registration",
        "superseded",
        "inactive",
    ],
)
def test_document_retry_revalidates_around_provider_io(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    synthetic_oauth: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """Do not register or restart a stale sign-in after an awaited request."""
    from urllib.parse import parse_qs, urlsplit

    from preloop.models.crud import crud_mcp_server, crud_user, upstream_connections
    from preloop.models.crud.upstream_mcp_oauth import crud_upstream_mcp_oauth
    from preloop.services.upstream_mcp_oauth import OAuthHTTP

    monkeypatch.setenv("PRELOOP_URL", "https://console.example.com")
    server = crud_mcp_server.create(
        db_session,
        obj_in={
            "name": "Example",
            "url": "https://ext.example/mcp",
            "account_id": test_user.account_id,
            "auth_type": "oauth",
            "connection_mode": "per_member",
            "auth_config": {"scopes": ["read"]},
            "status": "active",
        },
    )
    base = f"/api/v1/mcp-servers/{server.id}/oauth"
    ticket = client.post(
        f"/api/v1/upstream-connections/{server.id}/authorize-token"
    ).json()["authorize_token"]

    def revoke() -> None:
        """Simulate a generation change on the fixture membership."""
        crud_user.update(
            db_session,
            db_obj=test_user,
            obj_in={"auth_generation": test_user.auth_generation + 1},
        )

    if change == "initial_generation":
        document = OAuthHTTP.public_client_document

        async def late_document(http: OAuthHTTP, url: str) -> dict[str, Any]:
            """Invalidate the original ticket while resolving its document."""
            revoke()
            return await document(http, url)

        monkeypatch.setattr(OAuthHTTP, "public_client_document", late_document)
    first = client.get(
        base + "/authorize", params={"code": ticket}, follow_redirects=False
    )
    if change == "initial_generation":
        assert first.status_code == 400
        return
    original = parse_qs(urlsplit(first.headers["location"]).query)
    assert original["scope"] == ["read"]
    post = OAuthHTTP.post

    async def late_post(http: OAuthHTTP, url: str, **kwargs: Any) -> dict[str, Any]:
        """Simulate a competing edit before the mock transport replies."""
        if url.endswith("/token"):
            if change == "generation":
                revoke()
            elif change == "inactive":
                crud_user.update(
                    db_session, db_obj=test_user, obj_in={"is_active": False}
                )
            elif change == "hidden":
                monkeypatch.setattr(
                    "preloop.plugins.account_hooks.filter_viewable", lambda *_: []
                )
            elif change == "superseded":
                fresh = crud_upstream_mcp_oauth.member_setup(
                    db_session, server.id, server.account_id, test_user.id
                )
                crud_upstream_mcp_oauth.begin(
                    db_session,
                    fresh,
                    user_id=test_user.id,
                    state="new",
                    browser_nonce="new",
                    verifier="new",
                    config={
                        "issuer": "https://identity.example.com",
                        "redirect_uri": "https://console.example.com/callback",
                    },
                )
        elif url.endswith("/register") and change == "during_registration":
            revoke()
        return await post(http, url, **kwargs)

    monkeypatch.setattr(OAuthHTTP, "post", late_post)
    callback = "https://testserver/api/v1/mcp-servers/oauth/callback"
    params = {"state": original["state"][0], "code": "reject-client"}
    response = client.get(callback, params=params, follow_redirects=False)
    assert response.headers["location"].endswith(f"connect={server.id}&result=failed")
    assert (
        client.get(callback, params=params, follow_redirects=False).status_code == 400
    )
    assert sum(r.url.path == "/register" for r in synthetic_oauth) == int(
        change == "during_registration"
    )
    assert sum(r.url.path == "/token" for r in synthetic_oauth) == 1
    row = upstream_connections.owned(db_session, server, {"user_id": test_user.id})
    assert row and row.state == (
        "connecting" if change == "superseded" else "reconnect_required"
    )


def test_retry_supersedes_abandoned_sign_in(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    synthetic_oauth: list,
) -> None:
    """A fresh sign-in invalidates the first callback and clears the diagnostic."""
    from urllib.parse import parse_qs, urlsplit

    from preloop.models.crud import crud_mcp_server

    server = crud_mcp_server.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "name": "Example",
            "url": "https://ext.example/mcp",
            "auth_type": "oauth",
            "auth_config": {},
            "status": "active",
        },
    )
    base = f"/api/v1/mcp-servers/{server.id}"
    callback = "/api/v1/mcp-servers/oauth/callback"

    def start() -> str:
        """Begin a new authorization in this browser."""
        ticket = client.post(base + "/oauth/authorize-token").json()["authorize_token"]
        response = client.get(
            base + "/oauth/authorize", params={"code": ticket}, follow_redirects=False
        )
        return parse_qs(urlsplit(response.headers["location"]).query)["state"][0]

    first = start()
    # Simulate a saved sign-in from before diagnostics were recorded.
    crud_mcp_server.update(
        db_session, db_obj=server, obj_in={"status": "active", "last_error": None}
    )
    pending = client.get("/api/v1/mcp-servers").json()[0]
    assert pending["status"] == "error"
    assert (
        pending["last_error"]
        == "Sign-in not completed. Registration method unavailable."
    )
    second = start()
    stale = client.get(callback, params={"state": first, "error": "access_denied"})
    assert stale.status_code == 400
    assert "access_denied" not in stale.text
    assert "Dynamic registration" in client.get(base).json()["last_error"]
    result = client.get(
        callback, params={"state": second, "code": "fixture"}, follow_redirects=False
    )
    assert result.status_code == 302
    saved = client.get(base).json()
    assert saved["status"] == "active" and saved["last_error"] is None


def test_callback_wrong_browser_and_provider_denial_do_not_exchange(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    synthetic_oauth: list,
) -> None:
    """Only the initiating browser sees the escaped provider response."""
    from urllib.parse import parse_qs, urlsplit

    server = _oauth_server(db_session, test_user)
    ticket = client.post(
        f"/api/v1/mcp-servers/{server.id}/oauth/authorize-token"
    ).json()["authorize_token"]
    authorization = client.get(
        f"/api/v1/mcp-servers/{server.id}/oauth/authorize",
        params={"code": ticket},
        follow_redirects=False,
    )
    state = parse_qs(urlsplit(authorization.headers["location"]).query)["state"][0]
    pending = client.get(f"/api/v1/mcp-servers/{server.id}").json()
    assert pending["status"] == "error"
    assert pending["last_error"] == "Sign-in not completed. Dynamic registration (DCR)."
    cookies = dict(client.cookies)
    client.cookies.clear()
    bad = client.get(
        "/api/v1/mcp-servers/oauth/callback",
        params={"state": state, "code": "synthetic-code"},
    )
    assert bad.status_code == 400
    assert "Open this link in the browser where you started" in bad.text
    assert 'href="/console/tools"' in bad.text
    assert state not in bad.text
    assert "synthetic-code" not in bad.text
    assert bad.headers["cache-control"] == "no-store"
    assert bad.headers["referrer-policy"] == "no-referrer"
    client.cookies.update(cookies)
    denied = client.get(
        "/api/v1/mcp-servers/oauth/callback",
        params={
            "state": state,
            "error": "access_denied",
            "error_description": "Request declined. <script>alert(1)</script>",
        },
        follow_redirects=False,
    )
    assert denied.status_code == 400
    assert "access_denied" in denied.text and "Request declined" in denied.text
    assert "<script>" not in denied.text and state not in denied.text
    assert "setup_mcp=error&amp;stage=authorization" in denied.text
    assert denied.headers["cache-control"] == "no-store"
    assert "Request declined" not in client.get(f"/api/v1/mcp-servers/{server.id}").text
    assert not any(request.url.path == "/token" for request in synthetic_oauth)
    assert (
        client.get(f"/api/v1/mcp-servers/{server.id}").json()["connection_state"]
        == "reconnect_required"
    )


def test_oauth_client_metadata_uses_configured_origin(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The public identity does not depend on request or forwarded hosts."""
    monkeypatch.setenv("PRELOOP_URL", "https://console.example.com")
    route = "/api/v1/mcp-servers/oauth/client.json"
    client.headers.pop("Authorization", None)
    document = client.get(
        route, headers={"X-Forwarded-Host": "other.example.com"}
    ).json()
    assert document["client_uri"] == "https://console.example.com"
    assert document["logo_uri"] == "https://console.example.com/images/mcp-client.png"
    assert document["client_id"] == "https://console.example.com" + route
    assert document["client_name"] == "Preloop"
    assert document["grant_types"] == ["authorization_code", "refresh_token"]
    assert document["response_types"] == ["code"]
    assert document["redirect_uris"] == [
        "https://console.example.com/api/v1/mcp-servers/oauth/callback"
    ]
    assert document["token_endpoint_auth_method"] == "none"
    assert document["token_endpoint_auth_methods_supported"] == ["none"]
    monkeypatch.setenv("PRELOOP_URL", "http://localhost:8000")
    assert client.get(route).status_code == 404


@pytest.mark.parametrize(
    ("resource", "has_key"),
    [("https://api.inngest.com/mcp", True), ("https://example.com/mcp", False)],
)
def test_browser_can_recover_from_rejected_registration(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    resource: str,
    has_key: bool,
) -> None:
    """Keep the saved server and offer a key only for its documented endpoint."""
    from urllib.parse import parse_qs, urlsplit

    from preloop.api.endpoints import mcp_servers
    from preloop.services.upstream_mcp_oauth import OAuthRedirectRejectedError

    monkeypatch.setattr(mcp_servers, "discover", AsyncMock(return_value={}))
    monkeypatch.setattr(
        mcp_servers,
        "configure_client",
        AsyncMock(
            side_effect=OAuthRedirectRejectedError("Provider refused the callback.")
        ),
    )
    server = client.post(
        "/api/v1/mcp-servers",
        json={"name": "Example", "url": resource, "auth_type": "oauth"},
    ).json()
    base = f"/api/v1/mcp-servers/{server['id']}/oauth"
    ticket = client.post(base + "/authorize-token").json()["authorize_token"]
    response = client.get(
        base + "/authorize",
        params={"code": ticket},
        headers={"Accept": "text/html"},
        follow_redirects=False,
    )
    assert response.status_code == 302
    location = urlsplit(response.headers["location"])
    assert location.path == "/console/tools"
    fragment = parse_qs(location.fragment)
    assert fragment["server"] == [server["id"]]
    assert fragment["stage"] == ["callback_rejected"]
    failed = client.get(f"/api/v1/mcp-servers/{server['id']}").json()
    assert failed["status"] == "error"
    assert "Dynamic registration" in failed["last_error"]
    assert ("api_key" in fragment) == has_key
    assert response.headers["referrer-policy"] == "no-referrer"
    assert ticket not in response.headers["location"]


def test_oauth_redirect_rechecks_current_authentication_policy(
    client: TestClient, db_session, test_user, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock
    from fastapi import HTTPException
    from preloop.services import authentication_policy

    server = _oauth_server(db_session, test_user)
    response = client.post(f"/api/v1/mcp-servers/{server.id}/oauth/authorize-token")
    assert response.status_code == 200
    gate = Mock()
    gate.authorize.side_effect = HTTPException(403, "SSO required")
    monkeypatch.setattr(
        authentication_policy,
        "get_plugin_manager",
        lambda: Mock(get_service=Mock(return_value=gate)),
    )
    refused = client.get(
        f"/api/v1/mcp-servers/{server.id}/oauth/authorize",
        params={"code": response.json()["authorize_token"]},
        follow_redirects=False,
    )
    assert refused.status_code == 403
    assert gate.authorize.call_args.kwargs["purpose"] == "exchange"
    assert gate.authorize.call_args.kwargs["claims"]["amr"] == ["password"]


def test_oauth_authorize_undecodable_metadata_is_400_not_500(
    client, db_session, test_user, monkeypatch
):
    """#2249: a bad upstream body yields the normal OAuth error, not a 500."""
    import httpx
    from preloop.api.endpoints import mcp_servers
    from preloop.services.upstream_mcp_oauth import OAuthHTTP

    async def resolve(host, port):
        return ["93.184.216.34"]

    def handle(request):
        return httpx.Response(
            200, content=b"not gzip", headers={"content-encoding": "gzip"}
        )

    monkeypatch.setattr(
        mcp_servers,
        "OAuthHTTP",
        lambda: OAuthHTTP(transport=httpx.MockTransport(handle), resolver=resolve),
    )
    server = _oauth_server(db_session, test_user)
    ticket = client.post(
        f"/api/v1/mcp-servers/{server.id}/oauth/authorize-token"
    ).json()["authorize_token"]
    response = client.get(
        f"/api/v1/mcp-servers/{server.id}/oauth/authorize",
        params={"code": ticket},
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "decoded" in response.json()["detail"]


_INTROSPECTION = {
    "endpoint": "https://auth.example.com/oauth2/introspect",
    "client_id": "gateway-example",
    "client_secret": "introspection-secret-example",
}


def _introspected_server(db_session, test_user) -> MCPServer:
    """Persist a bearer server whose grant is checked by introspection."""
    server = MCPServer(
        name="Introspected",
        url="http://localhost:8080/mcp",
        transport="http-streaming",
        auth_type="bearer",
        auth_config={"token": "TOKEN-A", "introspection": dict(_INTROSPECTION)},
        account_id=test_user.account_id,
        status="active",
    )
    db_session.add(server)
    db_session.commit()
    db_session.refresh(server)
    return server


def test_token_rotation_keeps_introspection_without_resending_auth_type(
    client: TestClient, db_session, test_user
):
    """GET, swap the token, PUT auth_config back: the stored bearer type stands.

    The update schema defaulted an omitted auth_type to "none" and refused
    the introspection block, which left a token-only auth_config (dropping
    introspection) as the one rotation the API accepted.
    """
    server = _introspected_server(db_session, test_user)
    auth_config = client.get(f"/api/v1/mcp-servers/{server.id}").json()["auth_config"]
    auth_config["token"] = "TOKEN-B"

    response = client.put(
        f"/api/v1/mcp-servers/{server.id}", json={"auth_config": auth_config}
    )

    assert response.status_code == 200, response.text
    db_session.refresh(server)
    assert server.auth_type == "bearer"
    assert server.auth_config["token"] == "TOKEN-B"
    assert server.auth_config["introspection"] == _INTROSPECTION


@pytest.mark.parametrize(
    "body",
    [
        {"auth_type": "none"},
        {"auth_type": "api_key", "auth_config": {"introspection": _INTROSPECTION}},
    ],
)
def test_update_refuses_introspection_without_a_forwarded_token(
    client: TestClient, db_session, test_user, body
):
    """The merged server is checked, including introspection kept from storage."""
    server = _introspected_server(db_session, test_user)

    response = client.put(f"/api/v1/mcp-servers/{server.id}", json=body)

    assert response.status_code == 422
    assert "introspection requires bearer or oauth" in response.text
    db_session.refresh(server)
    assert server.auth_type == "bearer"


def test_crud_update_refuses_stranding_introspection(db_session, test_user):
    """Writers that bypass the endpoint (the policy loader) get the same check.

    It runs on the row read under the update lock, so a concurrent edit of
    auth_type cannot slip between a check and the write.
    """
    from preloop.models.crud import crud_mcp_server
    from preloop.models.crud.mcp_server import MCPServerAuthConfigError

    server = _introspected_server(db_session, test_user)

    with pytest.raises(MCPServerAuthConfigError):
        crud_mcp_server.update(db_session, db_obj=server, obj_in={"auth_type": "none"})

    db_session.rollback()
    db_session.refresh(server)
    assert server.auth_type == "bearer"
    assert server.auth_config["introspection"] == _INTROSPECTION


def test_personal_oauth_redirect_header_size(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    synthetic_oauth: list[httpx.Request],
) -> None:
    """Measure a personal sign-in with enough scopes to exceed an 8 KiB page."""
    from urllib.parse import parse_qs, urlsplit

    from preloop.models.crud import crud_mcp_server

    scopes = [f"project:resource_{i:03d}:read" for i in range(320)]
    server = crud_mcp_server.create(
        db_session,
        obj_in={
            "name": "Example",
            "url": "https://ext.example/mcp",
            "account_id": test_user.account_id,
            "auth_type": "oauth",
            "auth_config": {"scopes": scopes},
            "connection_mode": "per_member",
            "status": "active",
        },
    )
    ticket = client.post(f"/api/v1/upstream-connections/{server.id}/authorize-token")
    assert ticket.status_code == 200
    response = client.get(
        f"/api/v1/mcp-servers/{server.id}/oauth/authorize",
        params={"code": ticket.json()["authorize_token"]},
        follow_redirects=False,
    )
    assert response.status_code == 302
    (location,) = response.headers.get_list("location")
    assert parse_qs(urlsplit(location).query)["scope"] == [" ".join(scopes)]
    (cookie,) = response.headers.get_list("set-cookie")
    assert cookie.startswith("mcp_oauth_") and len(cookie) < 256

    # nginx reads the status line, all header fields and the final CRLF together.
    header_bytes = len(b"HTTP/1.1 302 Found\r\n\r\n") + sum(
        len(name) + len(value) + 4 for name, value in response.headers.raw
    )
    assert 8 * 1024 < header_bytes < 32 * 1024


@pytest.mark.parametrize(
    "synthetic_oauth, retry_client",
    [({"token_endpoint_auth_method": "none"}, False), ("document_with_dcr", True)],
    indirect=["synthetic_oauth"],
)
def test_shared_oauth_callback_replaces_member_grants(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    synthetic_oauth: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
    retry_client: bool,
) -> None:
    """Only completed administrator consent retires the personal connection."""
    from urllib.parse import parse_qs, urlsplit

    from preloop.models.crud import crud_mcp_server, upstream_connections
    from preloop.models.crud.upstream_mcp_oauth import (
        OAuthContextError,
        crud_upstream_mcp_oauth,
    )

    monkeypatch.setenv("PRELOOP_URL", "https://console.example.com")
    callback_url = "https://testserver/api/v1/mcp-servers/oauth/callback"
    server = crud_mcp_server.create(
        db_session,
        obj_in={
            "name": "Example",
            "url": "https://ext.example/mcp",
            "account_id": test_user.account_id,
            "auth_type": "oauth",
            "auth_config": {"access_token": "old-discovery"},
            "connection_mode": "per_member",
            "status": "active",
        },
    )
    path = f"/api/v1/upstream-connections/{server.id}"
    owner = {"user_id": test_user.id}

    def authorize(endpoint: str) -> str:
        ticket = client.post(endpoint)
        assert ticket.status_code == 200
        redirect = client.get(
            f"/api/v1/mcp-servers/{server.id}/oauth/authorize",
            params={"code": ticket.json()["authorize_token"]},
            follow_redirects=False,
        )
        assert redirect.status_code == 302
        return parse_qs(urlsplit(redirect.headers["location"]).query)["state"][0]

    def callback(state: str, code: str) -> str:
        response = client.get(
            callback_url,
            params={"code": code, "state": state},
            follow_redirects=False,
        )
        assert response.status_code == 302
        return response.headers["location"]

    discovery = authorize(f"/api/v1/mcp-servers/{server.id}/oauth/authorize-token")
    assert callback(discovery, "discovery-code").endswith("setup_mcp=discovery")
    listed = client.get("/api/v1/mcp-servers").json()[0]
    assert listed["connection_state"] == "connected"
    assert listed["member_connection_state"] == "disconnected"
    for error, expected in (
        ("access_denied", "access_denied"),
        ("unrecognized-private-value", "authorization_failed"),
    ):
        denied = client.get(
            callback_url,
            params={
                "state": authorize(f"{path}/authorize-token"),
                "error": error,
                "error_description": "Private provider detail",
            },
        )
        assert denied.status_code == 400
        assert "Private provider detail" in denied.text
        for row in (
            client.get("/api/v1/mcp-servers").json()[0],
            client.get(f"/api/v1/mcp-servers/{server.id}").json(),
        ):
            assert row["member_connection_state"] == "reconnect_required"
            assert row["member_sign_in_error"] == expected
            assert row["connection_state"] == "connected"
            assert row["last_error"] is None
            assert "Private provider detail" not in str(row)
        personal = client.get("/api/v1/upstream-connections").json()[0]
        assert personal["sign_in_error"] == expected

    assert callback(authorize(f"{path}/authorize-token"), "member-code").endswith(
        "result=connected"
    )
    detail = client.get(f"/api/v1/mcp-servers/{server.id}").json()
    assert detail["member_connection_state"] == "connected"
    assert detail["member_sign_in_error"] is None
    member = upstream_connections.owned(db_session, server, owner)
    assert member is not None
    member_id = member.id
    assert upstream_connections.credentials(member)["access_token"] == "personal-access"
    state = authorize(f"{path}/shared-authorize-token")
    assert server.connection_mode == "per_member"
    assert upstream_connections.owned(db_session, server, owner) is not None
    if retry_client:
        retry = client.get(
            callback_url,
            params={"state": state, "error": "invalid_client"},
            follow_redirects=False,
        )
        params = parse_qs(urlsplit(retry.headers["location"]).query)
        assert params["client_id"] == ["synthetic-public-client"]
        state = params["state"][0]
        assert server.connection_mode == "per_member"
        retained = upstream_connections.owned(db_session, server, owner)
        assert retained is not None and retained.id == member_id
    assert callback(state, "shared-code").endswith("setup_mcp=success")
    assert server.connection_mode == "shared"
    assert upstream_connections.owned(db_session, server, {}) is None
    grant = crud_upstream_mcp_oauth.prepare(db_session, server.id)
    assert grant is not None
    assert grant.config["access_token"] == "synthetic-access-token"
    assert grant.config["refresh_token"] == "synthetic-refresh-token"
    assert len([r for r in synthetic_oauth if r.url.path == "/token"]) == 3
    assert client.put(f"{path}/token", json={"token": "personal"}).status_code == 404
    with pytest.raises(OAuthContextError):
        crud_upstream_mcp_oauth.prepare(db_session, server.id, connection_id=member_id)


def test_discovery_redirect_only_carries_a_fixed_reason(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No transport query, upstream message or ticket enters the console hash."""
    from urllib.parse import parse_qs, urlsplit

    from preloop.api.endpoints import mcp_servers
    from preloop.services.upstream_mcp_oauth import OAuthDiscoveryError

    monkeypatch.setattr(
        mcp_servers,
        "discover",
        AsyncMock(side_effect=OAuthDiscoveryError("dns", "private error")),
    )
    server = client.post(
        "/api/v1/mcp-servers",
        json={
            "name": "Example",
            "url": "https://example.com/mcp?private=1",
            "auth_type": "oauth",
        },
    ).json()
    base = f"/api/v1/mcp-servers/{server['id']}/oauth"
    ticket = client.post(base + "/authorize-token").json()["authorize_token"]
    response = client.get(
        base + "/authorize",
        params={"code": ticket},
        headers={"Accept": "text/html"},
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert parse_qs(urlsplit(response.headers["location"]).fragment) == {
        "server": [server["id"]],
        "setup_mcp": ["error"],
        "stage": ["discovery"],
        "reason": ["dns"],
    }


def test_oauth_saves_working_transport_after_callback(
    client: TestClient, synthetic_oauth: list, mock_tool_scan: AsyncMock
) -> None:
    """A working slash retry must reach subsequent tool calls after consent."""
    from urllib.parse import parse_qs, urlsplit

    url = "https://ext.example/mcp/"
    created = client.post(
        "/api/v1/mcp-servers",
        json={"name": "Example", "url": url, "auth_type": "oauth"},
    ).json()
    base = f"/api/v1/mcp-servers/{created['id']}"
    ticket = client.post(base + "/oauth/authorize-token").json()["authorize_token"]
    consent = client.get(
        base + "/oauth/authorize", params={"code": ticket}, follow_redirects=False
    )
    params = parse_qs(urlsplit(consent.headers["location"]).query)
    assert params["resource"] == [url[:-1]]
    assert client.get(base).json()["url"] == url
    callback = client.get(
        "/api/v1/mcp-servers/oauth/callback",
        params={"code": "fixture", "state": params["state"][0]},
        follow_redirects=False,
    )
    assert callback.headers["location"].endswith("setup_mcp=success")
    saved = client.get(base).json()
    assert saved["connection_state"] == "connected"
    assert saved["url"] == url[:-1]
    mock_tool_scan.assert_awaited_once()


@pytest.mark.parametrize("kind", ["agent", "key"])
@pytest.mark.parametrize("authorized", [True, False])
def test_machine_oauth_callback_requires_account_confirmation(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    synthetic_oauth: list[httpx.Request],
    authorized: bool,
    kind: str,
) -> None:
    """Browser-bound OAuth returns to the caller, inactive until admin confirmation."""
    from urllib.parse import parse_qs, urlsplit
    from preloop.models import crud

    server = crud.crud_mcp_server.create(
        db_session,
        obj_in={
            "name": "Reports",
            "url": "https://ext.example/mcp",
            "account_id": test_user.account_id,
            "auth_type": "oauth",
            "connection_mode": "per_member",
            "status": "active",
        },
    )
    if kind == "agent":
        from tests.api.test_effective_access import _agent

        machine = _agent(db_session, test_user.account_id, test_user.id)
        destination = f"/console/agents/{machine.id}?tab=credentials&assign={server.id}"
    else:
        machine, _ = crud.crud_api_key.issue(
            db_session,
            obj_in={
                "name": "Worker",
                "account_id": test_user.account_id,
                "user_id": test_user.id,
                "scopes": ["mcp:read", "mcp:write"],
            },
        )
        destination = f"/console/settings/api-keys/{machine.id}?assign={server.id}"
    path = f"/api/v1/upstream-connections/{server.id}/assignments/{kind}/{machine.id}"
    assert client.put(path, json={"mode": "service"}).status_code == 204
    ticket = client.post(path + "/authorize-token")
    assert ticket.status_code == 200
    start = client.get(
        f"/api/v1/mcp-servers/{server.id}/oauth/authorize",
        params={"code": ticket.json()["authorize_token"]},
        follow_redirects=False,
    )
    assert start.status_code == 302
    assert client.get(path).json()["state"] == "connecting"
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    params = {
        "state": state,
        **({"code": "machine"} if authorized else {"error": "access_denied"}),
    }
    callback = "/api/v1/mcp-servers/oauth/callback"
    result = client.get(callback, params=params, follow_redirects=False)
    metadata = client.get(path).json()
    assert "access_token" not in metadata
    if authorized:
        assert result.status_code == 302
        assert result.headers["location"].endswith(destination)
        assert metadata["state"] == "confirmation_required"
        assert (
            client.post(
                path + "/confirm",
                json={"authorization_id": metadata["authorization_id"]},
            ).status_code
            == 204
        )
        assert client.get(path).json()["state"] == "connected"
    else:
        assert result.status_code == 400
        assert destination.replace("&", "&amp;") in result.text
        assert metadata["state"] == "reconnect_required"
        assert not any(r.url.path == "/token" for r in synthetic_oauth)
    assert (
        client.get(callback, params=params, follow_redirects=False).status_code == 400
    )


def test_service_callback_retries_only_the_assigned_grant(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    synthetic_oauth: list[httpx.Request],
) -> None:
    """A denied service callback returns to that assignment, never personal OAuth."""
    from urllib.parse import parse_qs, urlsplit

    from preloop.models import crud

    server = crud.crud_mcp_server.create(
        db_session,
        obj_in={
            "name": "Example calendar",
            "url": "https://ext.example/mcp",
            "account_id": test_user.account_id,
            "auth_type": "oauth",
            "connection_mode": "per_member",
            "status": "active",
        },
    )
    key, _ = crud.crud_api_key.issue(
        db_session,
        obj_in={
            "name": "Example service",
            "account_id": test_user.account_id,
            "user_id": test_user.id,
            "scopes": ["mcp:read", "mcp:write"],
        },
    )
    path = f"/api/v1/upstream-connections/{server.id}/assignments/key/{key.id}"
    assert client.put(path, json={"mode": "service"}).status_code == 204
    ticket = client.post(path + "/authorize-token").json()["authorize_token"]
    start = client.get(
        f"/api/v1/mcp-servers/{server.id}/oauth/authorize",
        params={"code": ticket},
        follow_redirects=False,
    )
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    assert client.get(path).json()["state"] == "connecting"
    denied = client.get(
        "/api/v1/mcp-servers/oauth/callback",
        params={"state": state, "error": "access_denied"},
    )
    assert denied.status_code == 400
    assert client.get(path).json()["sign_in_error"] == "access_denied"
    personal = client.get(f"/api/v1/mcp-servers/{server.id}").json()
    assert personal["member_connection_state"] == "disconnected"
    assert personal["member_sign_in_error"] is None
    assert f"/console/settings/api-keys/{key.id}?assign={server.id}" in denied.text
