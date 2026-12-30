"""Tenant isolation, inventory lifetime, bindings and served tool surfaces."""

from contextlib import asynccontextmanager, nullcontext
from collections.abc import AsyncIterator, Callable
from unittest.mock import AsyncMock, MagicMock, patch
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import Response
from fastapi import HTTPException
from fastapi.testclient import TestClient
from mcp import MCPError
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from preloop.models import models, schemas
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_audit_log,
    crud_mcp_server,
    crud_mcp_tool,
    crud_tool_configuration,
    crud_user,
    oauth_mcp_connection,
    tool_sets,
)
from preloop.models.crud.oauth_mcp_token import crud_oauth_mcp_access_token
from preloop.services.dynamic_fastmcp import DynamicFastMCP, GrantDispatchSnapshot
from preloop.services.dynamic_mcp_server import UserContext
from tests.permission_helpers import grant_permission

ROOT = "/api/v1/tool-sets"


@pytest.fixture
def admin_client(
    client: TestClient, db_session: Session, test_user: models.User
) -> TestClient:
    """Give the test membership explicit account ownership."""
    account = crud_account.get(db_session, id=test_user.account_id)
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    return client


def server(db: Session, owner: models.User) -> models.MCPServer:
    """Seed a discovered route whose exposed and upstream names differ."""
    row = crud_mcp_server.create(
        db,
        obj_in={
            "account_id": owner.account_id,
            "name": "Support",
            "tool_prefix": "desk",
            "url": "https://example.com/mcp",
        },
    )
    crud_mcp_tool.replace_inventory(
        db,
        server_id=row.id,
        tools=[
            dict(
                name="read",
                description="Read",
                input_schema={"type": "object", "properties": {}},
                discovered_at="2026-12-10",
            )
        ],
    )
    db.commit()
    return row


def test_inventory_lifetime(
    admin_client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """Foreign, vanished, and prefixed names cannot expand a selection."""
    local, foreign = (server(db_session, u) for u in (test_user, test_viewer_user))
    form: dict[str, Any] = {
        "name": "Support",
        "slug": "support",
        "include_builtins": False,
    }
    for member in (
        {"mcp_server_id": str(foreign.id)},
        {"mcp_server_id": str(local.id), "tool_name": "desk_read"},
    ):
        assert (
            admin_client.post(ROOT, json={**form, "members": [member]}).status_code
            == 404
        )
    assert admin_client.post(ROOT, json={**form, "slug": "bad/path"}).status_code == 422
    assert admin_client.post(ROOT, json={**form, "members": [{}]}).status_code == 422
    form["members"] = [{"mcp_server_id": str(local.id), "tool_name": "read"}]
    created = admin_client.post(ROOT, json=form)
    assert created.status_code == 201
    set_id = UUID(created.json()["id"])
    assert admin_client.post(ROOT, json=form).status_code == 409
    assert tool_sets.resolve(
        db_session, test_user.account_id, set_id, "support"
    ).allows(local.id, "read")
    with pytest.raises(LookupError):
        tool_sets.resolve(db_session, test_viewer_user.account_id, set_id, "support")
    with pytest.raises(LookupError):
        tool_sets.remove(db_session, test_viewer_user.account_id, set_id)
    crud_mcp_tool.replace_inventory(db_session, server_id=local.id, tools=[])
    db_session.commit()
    assert admin_client.get(ROOT).json()[0]["members"] == []
    form["members"] = [{"mcp_server_id": str(local.id)}]
    assert admin_client.put(f"{ROOT}/{set_id}", json=form).status_code == 200
    crud_mcp_server.remove(
        db_session, id=local.id, account_id=str(test_user.account_id)
    )
    assert admin_client.get(ROOT).json()[0]["members"] == []


def test_binding_lifecycle(
    admin_client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """Rotation and reconnection preserve bindings within the selected membership."""
    set_id = admin_client.post(
        ROOT, json={"name": "Support", "slug": "support"}
    ).json()["id"]
    binding = {"tool_set_id": set_id}
    owned, other = (
        crud_api_key.issue(
            db_session,
            obj_in={"account_id": u.account_id, "user_id": u.id, "name": "Support key"},
        )[0]
        for u in (test_user, test_viewer_user)
    )
    assert admin_client.put(f"{ROOT}/keys/{other.id}", json=binding).status_code == 404
    assert (
        admin_client.put(
            f"{ROOT}/keys/{owned.id}", json={"tool_set_id": str(uuid4())}
        ).status_code
        == 404
    )
    assert admin_client.put(f"{ROOT}/keys/{owned.id}", json=binding).status_code == 204
    from preloop.api.auth.jwt import _authenticate_with_api_key

    db_session.refresh(owned)
    with pytest.raises(HTTPException) as refused:
        _authenticate_with_api_key(db_session, owned)
    assert refused.value.status_code == 403
    assert refused.value.detail["code"] == "tool_set_denied"
    for user in (test_user, test_viewer_user):
        crud_oauth_mcp_access_token.create(
            db_session,
            token=str(uuid4()),
            client_id="desk",
            user_id=user.id,
            account_id=user.account_id,
            scopes=[],
        )
    url = f"{ROOT}/clients/{test_user.id}/desk"
    assert (
        admin_client.put(
            f"{ROOT}/clients/{test_viewer_user.id}/desk", json=binding
        ).status_code
        == 404
    )
    assert admin_client.put(url, json=binding).status_code == 204
    oauth_mcp_connection.observe(
        db_session,
        account_id=test_user.account_id,
        user_id=test_user.id,
        client_id="desk",
        tool_calls=1,
    )
    assert (
        tool_sets.client_binding(
            db_session, test_viewer_user.account_id, test_viewer_user.id, "desk"
        )
        is None
    )
    blocked = admin_client.delete(f"{ROOT}/{set_id}")
    assert (
        blocked.status_code == 409
        and "Support key" in blocked.json()["detail"]
        and "desk" in blocked.json()["detail"]
    )
    assert (
        admin_client.delete(
            f"/api/v1/connected-mcp-clients/{test_user.id}/desk"
        ).status_code
        == 204
    )
    assert (
        admin_client.get("/api/v1/connected-mcp-clients").json()[0]["tool_set_id"]
        == set_id
    )
    for path in (url, f"{ROOT}/keys/{owned.id}"):
        assert admin_client.put(path, json={"tool_set_id": None}).status_code == 204
    assert admin_client.delete(f"{ROOT}/{set_id}").status_code == 204


@pytest.mark.asyncio
async def test_dispatch_refuses_before_policy_and_replay(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A flow key cannot dispatch a second upstream or replay a disallowed call."""
    from preloop.models.db import session

    monkeypatch.setattr(
        session, "get_session_factory", lambda: lambda: nullcontext(db_session)
    )
    caller = UserContext(
        str(test_user.id),
        str(test_user.account_id),
        "member",
        allowed_flow_tools=["desk_read"],
        api_key_id=str(uuid4()),
    )
    caller.tool_surface = tool_sets.ToolSurface(True, False, frozenset())
    mcp = DynamicFastMCP("fixture")
    mcp.set_user_context_provider(lambda: caller)
    server(db_session, test_user)
    result = await mcp.call_tool("desk_read", {})
    assert result.is_error and "tool_set_denied" in result.content[0].text
    result = await mcp.call_registered_tool_without_policy(
        "desk_read", {}, account_id=caller.account_id
    )
    assert result.is_error
    logs = crud_audit_log.get_by_account(
        db_session, account_id=caller.account_id, reason_code="tool_set_denied"
    )
    assert len(logs) == 2 and all(
        row.details["api_key_id"] == caller.api_key_id for row in logs
    )
    # Even if the prefix now resolves to another server, the final copied
    # upstream identity must still pass the original selection.
    caller.tool_surface = tool_sets.ToolSurface(
        True, False, frozenset({(uuid4(), None)})
    )
    snapshot = GrantDispatchSnapshot(
        caller.account_id, "desk_read", "Support", "read", {"server_id": str(uuid4())}
    )
    assert await mcp._tool_set_refusal(caller, "desk_read", snapshot)
    caller.tool_set_unavailable = True
    with pytest.raises(MCPError, match="Tool set unavailable"):
        await mcp.list_tools()


def test_key_and_client_wire_boundaries(
    admin_client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise the mounted transport and REST adapter with real scoped bearers."""
    import json
    from collections.abc import Iterator
    from preloop.models.db import session
    from preloop.services import dynamic_fastmcp, mcp_http, mcp_client_usage

    connection = db_session.connection()

    def factory() -> Session:
        """Share the test transaction while the transport owns each checkout."""
        return Session(bind=connection, join_transaction_mode="create_savepoint")

    def get_db() -> Iterator[Session]:
        with factory() as db:
            yield db

    def write_audit_inline(
        db_factory: Callable[[], Session],
        operation: Callable[..., None],
        *,
        priority: bool = False,
        allow_without_loop: bool = False,
        **fields: Any,
    ) -> None:
        """Finish each audit write before another request uses the test connection."""
        with db_factory() as audit_db:
            operation(audit_db, **fields)

    monkeypatch.setattr(
        "preloop.services.audit.service.schedule_audit_write", write_audit_inline
    )
    monkeypatch.setattr(mcp_http, "get_db", get_db)
    monkeypatch.setattr(dynamic_fastmcp, "get_db", get_db)
    monkeypatch.setattr(session, "get_session_factory", lambda: factory)
    monkeypatch.setattr(mcp_client_usage, "get_session_factory", lambda: factory)
    monkeypatch.setattr(mcp_client_usage, "record_client_use", lambda *a, **kw: None)
    monkeypatch.setattr(mcp_http, "record_client_use", lambda *a, **kw: None)
    from mcp.types import TextContent
    from preloop.services.mcp_client_pool import UpstreamToolContent

    upstream = AsyncMock()
    upstream.call_tool.return_value = UpstreamToolContent(
        [TextContent(type="text", text="support result")], is_error=False
    )
    pool = AsyncMock()
    pool.get_client.return_value = upstream
    monkeypatch.setattr(dynamic_fastmcp, "get_mcp_client_pool", lambda: pool)
    local = server(db_session, test_user)
    form = {
        "name": "Support",
        "slug": "support",
        "include_builtins": False,
        "members": [{"mcp_server_id": str(local.id), "tool_name": "read"}],
    }
    set_id = admin_client.post(ROOT, json=form).json()["id"]
    key, token = crud_api_key.issue(
        db_session,
        obj_in={
            "name": "Support key",
            "account_id": test_user.account_id,
            "user_id": test_user.id,
            "scopes": ["mcp:read", "mcp:write"],
        },
    )

    def rpc(
        path: str,
        method: str,
        bearer: str,
        name: str | None = None,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        version = "2026-07-28"
        headers = {
            "Host": "localhost",
            "Authorization": "Bearer " + bearer,
            "MCP-Protocol-Version": version,
            "Mcp-Method": method,
            "Accept": "application/json, text/event-stream",
        }
        params: dict[str, Any] = {
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": version,
                "io.modelcontextprotocol/clientInfo": {
                    "name": "fixture",
                    "version": "1",
                },
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        }
        if name:
            headers["Mcp-Name"] = name
            params.update(name=name, arguments=arguments or {})
        response = admin_client.post(
            path,
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        )
        assert response.status_code == 200
        return envelope(response)

    def envelope(response: Response) -> dict[str, Any]:
        if response.headers["content-type"].startswith("text/event-stream"):
            return next(
                json.loads(line[5:])
                for line in response.text.splitlines()
                if line.startswith("data:")
                and ('"result"' in line or '"error"' in line)
            )
        return response.json()

    def names(path: str, bearer: str) -> set[str]:
        return {
            tool["name"] for tool in rpc(path, "tools/list", bearer)["result"]["tools"]
        }

    # The normal test app skips MCP lifespan so unrelated API tests do not
    # start the transport. Run it on the app's own event loop for this test.
    assert admin_client.portal is not None
    with admin_client.portal.wrap_async_context_manager(
        mcp_http.get_mcp_lifespan_manager()
    ):
        original = names("/mcp/v1", token)
        assert "desk_read" in original and "export_policy" not in original
        assert names("/mcp/sets/support", token) == {"desk_read", "get_approval_status"}
        assert names("/mcp/v1/sets/support", token) == {
            "desk_read",
            "get_approval_status",
        }
        discovery = "/mcp/v1/sets/support/discovery"
        assert names(discovery, token) == {"search_tools", "call_tool"}
        assert names("/mcp/v1/discovery", token) == {"search_tools", "call_tool"}

        def search(query: str, bearer: str) -> list[dict[str, Any]]:
            """Search the selected set over the real transport."""
            result = rpc(
                discovery, "tools/call", bearer, "search_tools", {"query": query}
            )
            return json.loads(result["result"]["content"][0]["text"])["tools"]

        matches = search("support", token)
        assert [match["name"] for match in matches] == ["desk_read"]
        assert matches[0]["server"] == "Support"
        assert matches[0]["inputSchema"]["type"] == "object"
        assert "ask_user" not in {t["name"] for t in search("ask_user", token)}
        assert rpc("/mcp/sets/absent", "tools/list", token)["error"]["code"] == -32004
        assert (
            admin_client.put(
                f"{ROOT}/keys/{key.id}", json={"tool_set_id": set_id}
            ).status_code
            == 204
        )
        assert names("/mcp", token) == {"desk_read", "get_approval_status"}
        success = admin_client.post(
            "/api/v1/tools/desk_read/exec",
            headers={"Host": "localhost", "Authorization": "Bearer " + token},
            json={},
        )
        assert success.status_code == 200
        assert success.headers["content-type"].startswith(
            ("application/json", "text/event-stream")
        )
        result = envelope(success)
        assert result["id"] == 1 and not result["result"].get("isError")
        assert "support result" in result["result"]["content"][0]["text"]
        upstream.call_tool.assert_awaited_once()

        assert (
            admin_client.post(ROOT, json={"name": "Eng", "slug": "eng"}).status_code
            == 201
        )
        assert rpc("/mcp/v1/sets/eng", "tools/list", token)["error"]["code"] == -32004
        assert rpc("/mcp", "tools/call", token, "ask_user")["result"]["isError"]
        reply = admin_client.post(
            "/api/v1/tools/ask_user/exec",
            headers={"Host": "localhost", "Authorization": "Bearer " + token},
            json={},
        )
        assert reply.status_code == 200 and "tool_set_denied" in reply.text
        rows = crud_audit_log.get_by_account(
            db_session, account_id=test_user.account_id, reason_code="tool_set_denied"
        )
        assert len(rows) == 2
        refused = rpc(
            discovery,
            "tools/call",
            token,
            "call_tool",
            {"name": "ask_user", "arguments": {}},
        )
        assert "tool_set_denied" in refused["result"]["content"][0]["text"]
        assert (
            rpc("/mcp/v1/sets/eng", "tools/call", token, "desk_read")["error"]["code"]
            == -32004
        )
        # An OAuth client is bound by the membership and registration, independent
        # of access token rotation and the endpoint URL it configured.
        oauth_token = uuid4().hex
        crud_oauth_mcp_access_token.create(
            db_session,
            token=oauth_token,
            account_id=test_user.account_id,
            user_id=test_user.id,
            client_id="tool-test",
            scopes=[],
        )
        assert (
            admin_client.put(
                f"{ROOT}/clients/{test_user.id}/tool-test", json={"tool_set_id": set_id}
            ).status_code
            == 204
        )
        assert names("/mcp/v1", oauth_token) == {"desk_read", "get_approval_status"}
        disabled = crud_tool_configuration.create(
            db_session,
            config_in=schemas.ToolConfigurationCreate(
                account_id=str(test_user.account_id),
                tool_name="desk_read",
                tool_source="mcp",
                mcp_server_id=str(local.id),
                upstream_name="read",
                is_enabled=False,
            ),
        )
        assert names("/mcp/v1", oauth_token) == {"get_approval_status"}
        assert "desk_read" not in {t["name"] for t in search("", oauth_token)}
        assert rpc("/mcp", "tools/call", token, "desk_read")["result"]["isError"]
        crud_tool_configuration.remove(
            db_session, id=str(disabled.id), account_id=str(test_user.account_id)
        )

        assert (
            admin_client.put(
                f"{ROOT}/{set_id}", json={**form, "enabled": False}
            ).status_code
            == 200
        )
        assert names("/mcp/v1", token) == set()
        assert names("/mcp/v1", oauth_token) == set()
        assert names(discovery, token) == set()
        assert rpc("/mcp/v1", "tools/call", oauth_token, "desk_read")["result"][
            "isError"
        ]
        assert (
            admin_client.put(
                f"{ROOT}/keys/{key.id}", json={"tool_set_id": None}
            ).status_code
            == 204
        )
        assert names("/mcp/v1", token) == original

        investigate = admin_client.post(
            ROOT,
            json={
                **form,
                "name": "Investigate",
                "slug": "investigate",
                "read_only": True,
            },
        )
        assert investigate.status_code == 201
        agent = admin_client.post(
            "/api/v1/agents",
            json={
                "display_name": "Investigation worker",
                "owner_user_id": str(test_user.id),
                "tool_set_id": investigate.json()["id"],
            },
        )
        assert agent.status_code == 201
        agent_id = agent.json()["id"]
        credentials = f"/api/v1/agents/{agent_id}/credentials"
        key_response = admin_client.post(
            credentials, json={"name": "Investigation key"}
        )
        assert key_response.status_code == 201
        issued = key_response.json()
        key_id = issued["credential"]["api_key_id"]
        assert names("/mcp/v1", issued["token"]) == {"get_approval_status"}
        refusal = rpc("/mcp/v1", "tools/call", issued["token"], "desk_read")["result"]
        assert refusal["isError"] and "tool_set_denied" in refusal["content"][0]["text"]
        upstream.call_tool.assert_awaited_once()
        denials = crud_audit_log.get_by_account(
            db_session, account_id=test_user.account_id, reason_code="tool_set_denied"
        )
        agent_rows = [
            row for row in denials if row.details.get("managed_agent_id") == agent_id
        ]
        assert len(agent_rows) == 1
        assert agent_rows[0].details["runtime_principal_name"] == "Investigation worker"
        assert agent_rows[0].details["tool_set"] == "Investigate"
        assert agent_rows[0].details["tool_set_rule"] == "Read-only"
        refused = rpc(
            "/mcp/v1/discovery",
            "tools/call",
            issued["token"],
            "call_tool",
            {"name": "desk_read", "arguments": {}},
        )
        assert "tool_set_denied" in refused["result"]["content"][0]["text"]
        # Listing tools and rejected routes must leave the one-time setup
        # key available until the agent actually reaches an allowed tool.
        assert admin_client.get(credentials).json()[0]["last_used_at"] is None
        assert (
            admin_client.put(
                f"{ROOT}/{investigate.json()['id']}",
                json={**form, "name": "Investigate", "slug": "investigate"},
            ).status_code
            == 200
        )
        # An allowed route may still be refused by the account policy.
        with patch(
            "preloop.services.policy_evaluator.evaluate_policy_async",
            AsyncMock(return_value=("deny", None, "Blocked")),
        ):
            blocked = rpc(
                "/mcp/v1/sets/investigate/discovery",
                "tools/call",
                issued["token"],
                "call_tool",
                {"name": "desk_read", "arguments": {}},
            )
        assert blocked["result"]["isError"]
        assert admin_client.get(credentials).json()[0]["last_used_at"] is None
        call = rpc(
            "/mcp/v1/sets/investigate", "tools/call", issued["token"], "desk_read"
        )
        assert not call["result"].get("isError")
        assert admin_client.get(credentials).json()[0]["last_used_at"] is not None
        # A credential-specific assignment also applies when the identity is unbound.
        assert (
            admin_client.put(
                f"{ROOT}/principals/agents/{agent_id}", json={"tool_set_id": None}
            ).status_code
            == 204
        )
        assert "desk_read" in names("/mcp/v1", issued["token"])
        fresh = admin_client.post(credentials, json={"name": "Discovery key"}).json()
        hidden = rpc(
            "/mcp/v1/discovery",
            "tools/call",
            fresh["token"],
            "call_tool",
            {"name": "not_listed", "arguments": {}},
        )
        assert hidden["result"]["isError"]
        keys = {row["id"]: row for row in admin_client.get(credentials).json()}
        assert keys[fresh["credential"]["id"]]["last_used_at"] is None
        bind = admin_client.put(f"{ROOT}/keys/{key_id}", json={"tool_set_id": set_id})
        assert bind.status_code == 204
        listed_key = next(
            row
            for row in admin_client.get(credentials).json()
            if row["api_key_id"] == key_id
        )
        assert (listed_key["tool_set_id"], listed_key["tool_set_name"]) == (
            set_id,
            "Support",
        )
        assert names("/mcp/v1", issued["token"]) == set()
        assert rpc("/mcp/v1", "tools/call", issued["token"], "desk_read")["result"][
            "isError"
        ]
        assert upstream.call_tool.await_count == 2


def test_held_approval_rechecks_binding_and_route(
    admin_client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A prior grant cannot outlive revocation, disablement, or a narrower binding."""
    from preloop.services import tool_set_access

    monkeypatch.setattr(
        tool_set_access, "get_session_factory", lambda: lambda: nullcontext(db_session)
    )
    local = server(db_session, test_user)
    form = {
        "name": "Support",
        "slug": "support",
        "include_builtins": True,
        "members": [{"mcp_server_id": str(local.id)}],
    }
    set_id = admin_client.post(ROOT, json=form).json()["id"]
    key, _ = crud_api_key.issue(
        db_session,
        obj_in={
            "name": "Support",
            "account_id": test_user.account_id,
            "user_id": test_user.id,
        },
    )
    binding = {"tool_set_id": set_id}
    assert admin_client.put(f"{ROOT}/keys/{key.id}", json=binding).status_code == 204
    caller = UserContext(
        str(test_user.id), str(test_user.account_id), "member", api_key_id=str(key.id)
    )

    def allowed() -> bool:
        return tool_set_access.recheck_after_approval(
            caller, "desk_read", "mcp", str(local.id), "read"
        )

    assert allowed()
    assert not tool_set_access.recheck_after_approval(
        caller, "ask_user", "mcp", None, None
    )
    assert (
        admin_client.put(
            f"{ROOT}/{set_id}", json={**form, "enabled": False}
        ).status_code
        == 200
    )
    assert not allowed()
    assert admin_client.put(f"{ROOT}/{set_id}", json=form).status_code == 200
    other = admin_client.post(ROOT, json={"name": "Empty", "slug": "empty"}).json()[
        "id"
    ]
    assert (
        admin_client.put(
            f"{ROOT}/keys/{key.id}", json={"tool_set_id": other}
        ).status_code
        == 204
    )
    assert not allowed()
    caller.api_key_id = str(uuid4())
    assert not allowed()
    caller.api_key_id = None
    caller.oauth_client_id = "support-app"
    token = crud_oauth_mcp_access_token.create(
        db_session,
        token=uuid4().hex,
        client_id=caller.oauth_client_id,
        account_id=test_user.account_id,
        user_id=test_user.id,
        scopes=[],
    )
    caller.oauth_token_id = token.id
    assert (
        admin_client.put(
            f"{ROOT}/clients/{test_user.id}/support-app", json=binding
        ).status_code
        == 204
    )
    assert allowed()
    crud_oauth_mcp_access_token.revoke(db_session, obj=token)
    assert not allowed()
    assert (
        len(
            crud_audit_log.get_by_account(
                db_session, account_id=caller.account_id, reason_code="tool_set_denied"
            )
        )
        == 5
    )
    caller.oauth_client_id = None
    caller.api_key_id = str(key.id)
    assert (
        admin_client.put(
            f"{ROOT}/keys/{key.id}", json={"tool_set_id": None}
        ).status_code
        == 204
    )
    assert allowed()
    crud_user.update(db_session, db_obj=test_user, obj_in={"is_active": False})
    assert not allowed()


@pytest.mark.asyncio
async def test_unbound_builtin_enablement_rechecked_after_approval(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Replaying an unbound approval observes a later disable and builtin defaults."""
    from preloop.models.db import session
    from preloop.services import tool_set_access

    caller = UserContext(str(test_user.id), str(test_user.account_id), "member")
    mcp = DynamicFastMCP("fixture")
    mcp.set_user_context_provider(lambda: caller)
    monkeypatch.setattr(
        tool_set_access, "get_session_factory", lambda: lambda: nullcontext(db_session)
    )

    async def read(query: Callable[[Session], bool]) -> bool:
        return query(db_session)

    @asynccontextmanager
    async def db() -> AsyncIterator[MagicMock]:
        yield MagicMock(run_sync=read)

    monkeypatch.setattr(session, "get_async_db_session", db)
    name = "ask_user"
    assert await mcp._approval_replay_denial(caller.account_id, name, {}) is None
    from preloop.services.dynamic_fastmcp import _approved_id_var

    grant = MagicMock(
        account_id=test_user.account_id,
        tool_name="send_note",
        status="approved",
        rule_context={"rule_id": "original"},
        approval_workflow_id=uuid4(),
    )
    decision = MagicMock(
        action="require_approval",
        approval_workflow_id=grant.approval_workflow_id,
        rule_context={"rule_id": "changed"},
    )
    token = _approved_id_var.set(str(uuid4()))
    try:
        with (
            patch.object(
                tool_set_access, "builtin_enabled_for_replay", return_value=True
            ),
            patch(
                "preloop.models.crud.approval_request.get_approval_request_async",
                return_value=grant,
            ),
            patch(
                "preloop.services.policy_evaluator.evaluate_policy_async",
                return_value=decision,
            ),
        ):
            denial = await mcp._approval_replay_denial(
                caller.account_id, "send_note", {}
            )
            assert denial and "rule changed" in denial
            decision.rule_context = grant.rule_context
            assert (
                await mcp._approval_replay_denial(caller.account_id, "send_note", {})
                is None
            )
            decision.action = "deny"
            assert await mcp._approval_replay_denial(caller.account_id, "send_note", {})
    finally:
        _approved_id_var.reset(token)
    assert tool_set_access.recheck_after_approval(caller, name, "builtin", None, None)
    caller.allowed_flow_tools = ["send_note", "export_policy"]
    assert tool_set_access.recheck_after_approval(
        caller, "send_note", "builtin", None, None
    )
    crud_tool_configuration.create(
        db_session,
        config_in=schemas.ToolConfigurationCreate(
            account_id=caller.account_id,
            tool_source="builtin",
            tool_name=name,
            is_enabled=False,
        ),
    )
    for disabled in (name, "export_policy"):
        assert not tool_set_access.recheck_after_approval(
            caller, disabled, "builtin", None, None
        )
        assert "disabled" in await mcp._approval_replay_denial(
            caller.account_id, disabled, {}
        )


def test_set_rules_intersect_members_and_teams(
    admin_client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """Team membership restricts both human endpoints and explicitly assigned keys."""
    from preloop.models.crud import crud_team

    local = server(db_session, test_user)
    route = {"mcp_server_id": str(local.id), "tool_name": "read"}
    member_set = admin_client.post(
        ROOT,
        json={
            "name": "Support",
            "slug": "support",
            "members": [route],
            "rules": [{**route, "decision": "allow"}],
        },
    ).json()["id"]
    team_set = admin_client.post(
        ROOT,
        json={
            "name": "Investigation",
            "slug": "investigation",
            "members": [route],
            "rules": [{**route, "decision": "require_approval"}],
        },
    ).json()["id"]
    team = crud_team.create(
        db_session, obj_in={"account_id": test_user.account_id, "name": "Analysts"}
    )
    crud_team.add_member(db_session, team_id=team.id, user_id=test_user.id)
    for kind, subject, set_id in (
        ("users", test_user.id, member_set),
        ("teams", team.id, team_set),
    ):
        assert (
            admin_client.put(
                f"{ROOT}/principals/{kind}/{subject}", json={"tool_set_id": set_id}
            ).status_code
            == 204
        )
    assert (
        admin_client.put(
            f"{ROOT}/principals/users/{test_viewer_user.id}",
            json={"tool_set_id": member_set},
        ).status_code
        == 404
    )
    mine = admin_client.get(f"{ROOT}/mine")
    assert mine.status_code == 200
    assert [(a["source"], a["slug"]) for a in mine.json()["assignments"]] == [
        ("member", "support"),
        ("team", "investigation"),
    ]
    assert mine.json()["assignments"][1]["label"] == "Analysts"
    assert "bound_callers" not in mine.text
    rows = admin_client.get("/api/v1/tools/summary").json()
    assert next(t for t in rows if t["name"] == "desk_read")["in_tool_sets"]
    crud_oauth_mcp_access_token.create(
        db_session,
        token=uuid4().hex,
        account_id=test_user.account_id,
        user_id=test_user.id,
        client_id="editor",
        scopes=[],
    )
    client = admin_client.get("/api/v1/connected-mcp-clients").json()[0]
    assert [a["name"] for a in client["inherited_tool_sets"]] == [
        "Support",
        "Investigation",
    ]
    for binding, slug in ((None, None), (UUID(member_set), "support")):
        surface = tool_sets.resolve(
            db_session, test_user.account_id, binding, slug, user_id=test_user.id
        )
        assert surface.decision(local.id, "read") == (
            "require_approval",
            "Investigation",
            "read",
        )
    assert admin_client.delete(f"{ROOT}/{team_set}").status_code == 409
    crud_team.remove_member(db_session, team_id=team.id, user_id=test_user.id)
    assert (
        tool_sets.resolve(
            db_session, test_user.account_id, None, None, user_id=test_user.id
        ).decision(local.id, "read")[0]
        == "allow"
    )


def test_read_only_agent_identity_and_policy_roundtrip(
    admin_client: TestClient,
    db_session: Session,
    test_user: models.User,
    test_viewer_user: models.User,
) -> None:
    """Audit the assigned identity and keep its limit when importing portable YAML."""
    import yaml
    from preloop.api.auth.jwt import _authenticate_with_api_key
    from preloop.services.policy.loader import (
        PolicyApplier,
        export_current_policy,
        export_policy_to_yaml,
    )
    from preloop.services.policy.schema import PolicyDocument

    local = server(db_session, test_user)
    form = {
        "name": "Investigate",
        "slug": "investigate",
        "read_only": True,
        "members": [{"mcp_server_id": str(local.id)}],
        "rules": [
            {"mcp_server_id": str(local.id), "tool_name": "read", "decision": "allow"}
        ],
    }
    set_id = admin_client.post(ROOT, json=form).json()["id"]
    values = {
        "display_name": "Investigation worker",
        "owner_user_id": str(test_user.id),
        "tool_set_id": set_id,
    }
    assert (
        admin_client.post(
            "/api/v1/agents", json={**values, "owner_user_id": str(test_viewer_user.id)}
        ).status_code
        == 404
    )
    result = admin_client.post("/api/v1/agents", json=values)
    assert result.status_code == 201
    agent_id = result.json()["id"]
    result = admin_client.post(
        f"/api/v1/agents/{agent_id}/credentials", json={"name": "Agent key"}
    )
    assert result.status_code == 201
    issued = result.json()
    key = crud_api_key.get_by_key(db_session, key=issued["token"])
    actor = _authenticate_with_api_key(db_session, key, allow_managed_agent=True)
    assert actor.id is None and actor.username == values["display_name"]
    assert str(actor.principal_id) == agent_id
    choices = admin_client.get(f"{ROOT}/callers").json()
    assert any(c["id"] == agent_id and c["tool_set_id"] == set_id for c in choices)
    assert issued["token"] not in str(choices)
    exported = yaml.safe_load(
        export_policy_to_yaml(export_current_policy(db_session, test_user.account_id))
    )
    portable = exported["tool_sets"][0]
    assert portable["members"] == [{"server": "Support"}]
    assert portable["rules"] == [
        {"server": "Support", "tool_name": "read", "decision": "allow"}
    ]
    assert agent_id not in str(portable)
    portable["name"] = "Read-only investigation"
    policy = PolicyDocument.model_validate(
        {"metadata": {"name": "Tools"}, "tool_sets": [portable]}
    )
    applied = PolicyApplier(
        db_session, test_user.account_id, actor_id=test_user.id
    ).apply(policy)
    assert applied.success, applied.errors

    # Policy editors can restore a snapshot containing an unchanged tool set.
    # An editor without tool set authority cannot change its settings.
    with (
        patch.object(tool_sets, "can_manage", return_value=False),
        patch.object(
            tool_sets, "apply_policy_sets", wraps=tool_sets.apply_policy_sets
        ) as write_sets,
    ):
        assert (
            PolicyApplier(db_session, test_user.account_id, actor_id=test_user.id)
            .apply(policy)
            .success
        )
        modified = policy.model_copy(deep=True)
        modified.tool_sets[0].read_only = False
        rejected = PolicyApplier(
            db_session, test_user.account_id, actor_id=test_user.id
        ).apply(modified)
        assert not rejected.success and any(
            "administrator" in error for error in rejected.errors
        )
        write_sets.assert_not_called()

    def surface() -> tool_sets.ToolSurface:
        resolved = tool_sets.resolve(
            db_session, test_user.account_id, None, None, agent_id=actor.principal_id
        )
        assert resolved
        return resolved

    assert surface().decision(local.id, "read") == (
        "deny",
        portable["name"],
        "Read-only",
    )
    for hint, expected in (
        (True, True),
        ("true", False),
        (False, False),
        (None, False),
    ):
        crud_mcp_tool.replace_inventory(
            db_session,
            server_id=local.id,
            tools=[
                dict(
                    name="read",
                    description="Read",
                    input_schema={},
                    annotations={"readOnlyHint": hint} if hint is not None else None,
                    discovered_at="2026-12-11",
                )
            ],
        )
        db_session.commit()
        assert surface().allows(local.id, "read") is expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("set_action", "account_action", "gate"),
    [
        ("allow", "deny", False),
        ("allow", "require_approval", True),
        ("deny", "allow", False),
        ("require_approval", "deny", False),
        ("require_approval", "allow", True),
        ("require_approval", "require_approval", True),
    ],
)
async def test_set_decisions_before_builtin_dispatch(
    set_action: str,
    account_action: str,
    gate: bool,
    test_user: models.User,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Set denials short-circuit policy and an approved set cannot weaken an account."""
    from fastmcp import FastMCP
    from fastmcp.tools import Tool
    from preloop.models.db import session
    from preloop.services import approval_helper, dynamic_fastmcp, policy_evaluator

    name = "get_issue"
    caller = UserContext(str(test_user.id), str(test_user.account_id), "member")
    caller.tool_surface = tool_sets.ToolSurface(
        True, True, frozenset(), "Support", rules={(None, name): set_action}
    )
    server = DynamicFastMCP("fixture")
    server.set_user_context_provider(lambda: caller)
    factory = session.get_session_factory()
    monkeypatch.setattr(dynamic_fastmcp, "get_db", lambda: iter([factory()]))
    monkeypatch.setattr(
        session, "get_session_factory", lambda: lambda: nullcontext(db_session)
    )
    monkeypatch.setattr(
        server, "list_tools", AsyncMock(return_value=[Tool(name=name, parameters={})])
    )
    workflow_id = str(uuid4())
    account_workflow = str(uuid4())
    policy = AsyncMock(
        return_value=(
            account_action,
            account_workflow if account_action == "require_approval" else None,
            "Account rule",
        )
    )
    monkeypatch.setattr(policy_evaluator, "evaluate_policy_async", policy)
    monkeypatch.setattr(
        dynamic_fastmcp, "_resolve_approval_workflow_id", lambda *_: workflow_id
    )
    hold = AsyncMock(return_value=(False, "Approval declined"))
    monkeypatch.setattr(approval_helper, "require_approval", hold)
    dispatch = AsyncMock()
    monkeypatch.setattr(FastMCP, "call_tool", dispatch)
    result = await server.call_tool(name, {})
    assert result.is_error
    assert policy.await_count == int(set_action != "deny")
    assert hold.await_count == int(gate)
    if gate:
        assert hold.await_args.kwargs["workflow_id"] == (
            account_workflow if account_action == "require_approval" else workflow_id
        )
    dispatch.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("wrapper", "action", "decision"),
    [
        (True, "require_approval", "approved"),
        (True, "require_approval", "declined"),
        (True, "deny", None),
        (True, None, "approved"),
        (True, None, "declined"),
        (False, "require_approval", "approved"),
        (False, "require_approval", "declined"),
    ],
)
async def test_builtin_set_approval(
    wrapper: bool,
    action: str | None,
    decision: str | None,
    approval_db_engine: Engine,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validate a builtin decision through the SDK with and without a tool set."""
    from fastmcp import Client

    name = "add_comment" if action is None else "get_issue"

    from preloop.api.endpoints import mcp
    from preloop.models.crud import crud_approval_request, crud_approval_workflow
    from preloop.models.db.session import get_session_factory
    from preloop.services import dynamic_fastmcp_http, tool_set_access
    from preloop.services.approval_service import ApprovalService
    from preloop.services.initialize_mcp import initialize_mcp_with_tools

    def cleanup() -> None:
        """Remove the account shared by the independent approval sessions."""
        with Session(approval_db_engine) as db:
            crud_account.delete_where_in(db, column="id", values=[account_id])
            db.commit()

    with Session(approval_db_engine) as db:
        account_id = crud_account.create(db, obj_in={"organization_name": "Example"}).id
        request.addfinalizer(cleanup)
        user = crud_user.create(
            db,
            obj_in={
                "account_id": account_id,
                "username": f"member-{account_id}",
                "email": "member@example.com",
                "hashed_password": "unused",
                "is_active": True,
            },
        )
        user_id = user.id
        if decision is not None:
            grant_permission(db, user, "decide_approvals")
        workflow = crud_approval_workflow.create(
            db,
            account_id=str(account_id),
            obj_in={
                "approval_type": "standard",
                "name": "Review",
                "is_default": True,
                "approver_user_ids": [user_id],
            },
        )
        crud_tool_configuration.create(
            db,
            config_in=schemas.ToolConfigurationCreate(
                account_id=str(account_id),
                tool_source="builtin",
                tool_name=name,
                approval_workflow_id=workflow.id if wrapper else None,
                is_enabled=True,
            ),
        )
        caller = UserContext(str(user_id), str(account_id), "member", has_tracker=True)
        if action is not None:
            tool_sets.save(
                db,
                account_id,
                user_id,
                None,
                name="Support",
                slug="support",
                enabled=True,
                description="",
                include_builtins=True,
                members=set(),
                rules={(None, name): action},
            )
            caller.tool_set_slug = "support"
            caller.tool_surface = tool_sets.resolve(db, account_id, None, "support")

    async def decide(service: ApprovalService, row: models.ApprovalRequest) -> None:
        """Answer each new request before the first poll, including duplicates."""
        respond = (
            service.approve_request
            if decision == "approved"
            else service.decline_request
        )
        await respond(row.id, user_id=user_id, channel="console")

    server = initialize_mcp_with_tools()
    server.set_user_context_provider(lambda: caller)
    monkeypatch.setattr(
        dynamic_fastmcp_http, "get_current_user_context", lambda: caller
    )
    monkeypatch.setattr(tool_set_access, "get_session_factory", get_session_factory)
    monkeypatch.setattr(ApprovalService, "_broadcast_pending", decide)
    monkeypatch.setattr(ApprovalService, "send_notifications", AsyncMock())
    monkeypatch.setattr(ApprovalService, "_broadcast_approval_update", AsyncMock())
    monkeypatch.setattr(
        "preloop.services.approval_summary.generate_approval_summary",
        AsyncMock(return_value=None),
    )
    operation = AsyncMock()
    payload = (
        '{"comment_id":"42","status":"created","message":"Example"}'
        if name == "add_comment"
        else '{"title":"Example"}'
    )
    operation.return_value.model_dump_json = MagicMock(return_value=payload)
    monkeypatch.setattr(mcp, name, operation)
    progress = AsyncMock()
    args = (
        {"issue": "42"}
        if name == "get_issue"
        else {"target": "42", "comment": "Example"}
    )
    async with Client(server, progress_handler=progress) as client:
        await client.session.list_tools()
        result = await client.session.call_tool(name, args, progress_callback=progress)
    with Session(approval_db_engine) as db:
        requests = crud_approval_request.get_multi_by_account(
            db, account_id=str(account_id)
        )
    text = result.content[0].text
    if decision is None:
        assert "tool_set_denied" in text
        assert not requests
    else:
        assert len(requests) == 1, text
        if action is not None:
            assert requests[0].rule_context["tool_set"] == "Support"
        else:
            assert not result.is_error
            assert result.structured_content["result"] == text
            assert (
                result.structured_content["approval_outcomes"]
                == result.meta["preloop.dev/approval-outcomes"]
            )
        request_id = str(requests[0].id)
        assert requests[0].status == decision
        assert any(
            request_id in (call.args[2] or "") for call in progress.await_args_list
        )
        outcomes = result.meta["preloop.dev/approval-outcomes"]
        assert [(o["request_id"], o["status"]) for o in outcomes] == [
            (request_id, decision)
        ]
        assert request_id in result.content[-1].text
        if decision == "declined":
            assert "declined" in text
        else:
            assert text == payload
            assert result.structured_content["result"] == text
    if decision == "approved":
        if name == "get_issue":
            operation.assert_awaited_once_with("42", include=None)
        else:
            operation.assert_awaited_once()
    else:
        operation.assert_not_awaited()


@pytest.mark.parametrize("read_only", [None, frozenset()])
def test_status_is_caller_infrastructure(
    read_only: frozenset[tool_sets.Member] | None,
) -> None:
    """Only the builtin poller crosses active set selections."""
    status = "get_approval_status"
    surface = tool_sets.ToolSurface(
        True,
        False,
        frozenset(),
        read_only_tools=read_only,
        inherited=(
            tool_sets.ToolSurface(
                True, True, frozenset(), rules={(None, status): "deny"}
            ),
        ),
    )
    assert surface.decision(None, status)[0] == "allow"
    assert not surface.allows(uuid4(), status)
    assert not surface.allows(None, "ask_user")
    assert not surface.allows(None, "request_approval")


def test_execute_ceiling_and_presets(
    admin_client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """An inspected read can pass but no held write can cross a strict set."""
    from preloop.models.crud import tool_inventory
    from preloop.services import effective_access

    local = server(db_session, test_user)
    route = {"mcp_server_id": str(local.id), "tool_name": "execute"}
    crud_mcp_tool.replace_inventory(
        db_session,
        server_id=local.id,
        tools=[
            dict(
                name="execute",
                description="Execute",
                input_schema={
                    "type": "object",
                    "properties": {"code": {"type": "string"}},
                    "required": ["code"],
                },
                discovered_at="2026-12-10",
            )
        ],
    )
    db_session.commit()
    choices = tool_inventory.inventory(
        db_session, test_user, tools=True, server_id=local.id
    )
    assert choices["items"][0]["code_executor"] is True
    assert "input_schema" not in choices["items"][0]
    data = dict(name="Reports", slug="reports", members=[route], read_only=True)
    created = admin_client.post(ROOT, json=data).json()

    def surface() -> tool_sets.ToolSurface:
        """Resolve the current saved policy."""
        result = tool_sets.resolve(
            db_session, test_user.account_id, UUID(created["id"]), None
        )
        assert result
        return result

    assert not surface().allows(local.id, "execute")
    crud_tool_configuration.create(
        db_session,
        config_in=schemas.ToolConfigurationCreate(
            account_id=str(test_user.account_id),
            tool_name="desk_execute",
            tool_source="mcp",
            mcp_server_id=str(local.id),
            upstream_name="execute",
            custom_config={"code_inspection": "fetch"},
            is_enabled=True,
        ),
    )
    strict = surface()
    assert strict.allows(local.id, "execute")
    read = {"code": 'async () => fetch("/items")'}
    write = {"code": 'async () => fetch("/items", {method:"POST"})'}
    delete = {"code": 'async () => fetch("/items", {method:"DELETE"})'}
    assert strict.decision(local.id, "execute", read)[0] == "allow"
    for args in (write, delete, {}, {"code": "unknown()"}, {**read, "other": True}):
        assert strict.decision(local.id, "execute", args)[0] == "deny"
    path = ROOT + "/" + created["id"]
    for preset in (None, "code_writes", "code_no_delete"):
        rules = (
            [dict(route, decision="require_approval", preset=preset)] if preset else []
        )
        saved = admin_client.put(
            path,
            json=dict(data, read_only=False, approve_changes=not preset, rules=rules),
        )
        assert saved.status_code == 200
        current = surface()
        set_id = UUID(created["id"])
        stored = tool_sets.get_set(db_session, test_user.account_id, set_id)
        assert stored is not None
        sources = [tool_sets.AssignmentSource("member", "Direct", set_id)]
        proposal = effective_access.ProposedSet(
            set_id,
            stored.name,
            True,
            True,
            False,
            {(local.id, "execute")},
            {(local.id, "execute"): "require_approval"} if preset else {},
            approve_changes=not preset,
            presets=tool_sets.rule_presets(stored),
        )
        for settings in (None, proposal):
            preview = effective_access._surface(
                db_session, test_user.account_id, sources, settings
            )
            assert preview is not None
            for sample in (read, write, delete, {}):
                assert preview.decision(
                    local.id, "execute", sample
                ) == current.decision(local.id, "execute", sample)
        assert current.decision(local.id, "execute", read)[0] == "allow"
        assert current.decision(local.id, "execute", write)[0] == "require_approval"
        assert current.decision(local.id, "execute", {})[0] == "require_approval"
        assert current.decision(local.id, "execute", delete)[0] == (
            "deny" if preset == "code_no_delete" else "require_approval"
        )
