"""Authorization and transport tests for local tools."""

import hashlib
import hmac
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models import models
from preloop.models.crud import crud_flow_runner, crud_mcp_server
from preloop.services.mcp_client_pool import MCPClientPool, MCPDiscoveryUnavailableError
from preloop.services.policy.schema import MCPServerDefinition
from preloop.services.runner_mcp import can_use, binding, RunnerTarget
from tests.permission_helpers import grant_permission


@pytest.fixture(autouse=True, params=[False, True], ids=["open", "blocked"])
def internal_addresses(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A runner keeps its local servers when the backend may not reach any."""
    monkeypatch.setattr(settings, "outbound_block_private_targets", request.param)


def test_private_even_for_account_agents() -> None:
    account, owner = uuid4(), uuid4()
    server = SimpleNamespace(
        transport="runner", account_id=account, owner_user_id=owner, runner_shared=False
    )
    caller = SimpleNamespace(
        user_id=str(owner), account_id=str(account), runtime_principal_type="mcp_oauth"
    )
    assert can_use(server, caller)
    caller.managed_agent_id = str(uuid4())
    assert not can_use(server, caller)
    caller.user_id = str(uuid4())
    assert not can_use(server, caller)
    server.runner_shared = True
    assert can_use(server, caller)
    caller.account_id = str(uuid4())
    assert not can_use(server, caller)
    server.owner_user_id = None
    caller.account_id = str(account)
    assert not can_use(server, caller)


def test_policy_reference_only() -> None:
    values = dict(
        name="local", url="", transport="runner", server_id=uuid4(), runner_id=uuid4()
    )
    definition = MCPServerDefinition.model_validate(values)
    assert (
        MCPServerDefinition.model_validate_json(definition.model_dump_json())
        == definition
    )
    for changes in (
        {"url": "http://localhost:9000"},
        {"runner_id": None},
        {"auth_config": {"token": "synthetic"}},
    ):
        with pytest.raises(ValidationError):
            MCPServerDefinition.model_validate(values | changes)


def test_registration_and_rotation(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for permission in (
        "create_mcp_servers",
        "manage_mcp_servers",
        "view_mcp_servers",
        "edit_mcp_servers",
    ):
        grant_permission(db_session, test_user, permission)
    key = hashlib.sha256(uuid4().bytes).hexdigest()
    runner = crud_flow_runner.create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id,
            registered_by_user_id=test_user.id,
            name="Laptop",
            token_hash=key,
            capabilities={"mcp_proxy_version": 1},
        ),
    )
    url = f"/api/v1/runners/{runner.id}/mcp"
    entry = uuid4()
    body = {"id": str(entry), "name": "demo", "proof": "0" * 64}
    assert client.post(url, json=body).status_code == 403
    body["proof"] = hmac.new(
        key.encode(), f"mcp-v1/{runner.id}/{entry}/demo".encode(), "sha256"
    ).hexdigest()
    assert client.post(url, json=body | {"command": "whoami"}).status_code == 422
    response = client.post(url, json=body)
    assert response.status_code == 200, response.text
    server = crud_mcp_server.get(db_session, id=entry)
    assert server and server.url == "" and server.owner_user_id == test_user.id
    assert not server.runner_shared
    from preloop.models.crud import crud_api_key, server_access
    from preloop.services.dynamic_mcp_server import UserContext
    from preloop.services.runner_mcp import target

    for personal in (True, False):
        issued, _ = crud_api_key.issue(
            db_session,
            obj_in=dict(
                account_id=test_user.account_id,
                user_id=test_user.id,
                name="Personal" if personal else "Shared",
                scopes=["mcp:read", "mcp:write"],
                context_data={"interactive_member_id": str(test_user.id)}
                if personal
                else {},
            ),
        )
        context = UserContext(
            str(test_user.id),
            str(test_user.account_id),
            "Example",
            api_key_id=str(issued.id),
        )
        context.private_member_id = server_access.key_member(db_session, context)
        if personal:
            assert target(db_session, server, context).user_id == test_user.id
        else:
            with pytest.raises(PermissionError):
                target(db_session, server, context)
    assert binding(db_session, server, test_user.account_id, test_user.id) == runner
    assert not binding(db_session, server, uuid4(), test_user.id)
    assert not binding(db_session, server, test_user.account_id, uuid4())
    path = f"/api/v1/mcp-servers/{entry}"
    from unittest.mock import AsyncMock

    probe = AsyncMock(return_value={})
    monkeypatch.setattr("preloop.api.endpoints.mcp_servers._check_sign_in", probe)
    proposal = {"name": "demo", "url": "http://localhost:9000"}
    assert client.post(
        "/api/v1/mcp-servers/check",
        json=proposal | {"name": "another", "transport": "runner"},
    ).is_error
    assert client.post(path + "/impact", json=proposal).is_error
    probe.assert_not_awaited()
    assert client.put(path, json={"url": "http://localhost:9000"}).is_error
    assert client.put(path + "/runner-access", json={"shared": True}).is_error
    assert client.put(
        path + "/runner-access",
        json={"shared": True, "acknowledge_machine_access": True},
    ).is_success
    db_session.refresh(server)
    assert server.runner_shared
    previous = server.grant_revision
    assert client.put(
        path, json={"name": "Documents", "tool_prefix": "docs"}
    ).is_success
    assert client.put(url, json=body).status_code == 403
    body["proof"] = hmac.new(
        key.encode(), f"mcp-v1/{runner.id}/{entry}/demo/replace".encode(), "sha256"
    ).hexdigest()
    updated = client.put(url, json=body)
    assert updated.is_success
    db_session.refresh(server)
    assert updated.json() == {"id": str(entry), "revision": str(server.runner_revision)}
    assert server.grant_revision != previous
    assert server.runner_shared and server.name == "Documents"
    assert server.tool_prefix == "docs" and server.runner_local_name == "demo"
    assert server.last_scan_at is None and server.status == "error"
    assert client.get(path).json()["runner_local_name"] == "demo"
    runner.token_hash = hashlib.sha256(uuid4().bytes).hexdigest()
    db_session.flush()
    assert not binding(db_session, server, test_user.account_id, test_user.id)
    assert not crud_mcp_server.runner_machines(
        db_session, account_id=test_user.account_id, server_ids=[server.id]
    )


@pytest.mark.asyncio
async def test_offline_never_uses_http() -> None:
    pool = MCPClientPool()
    with pytest.raises(ValueError):
        await pool.get_client(str(uuid4()), "http://localhost:9000", transport="runner")
    target = RunnerTarget(uuid4(), uuid4(), uuid4(), uuid4(), "Laptop", None)
    client = await pool.get_client(
        str(target.server_id), "", transport="runner", runner_target=target
    )
    with pytest.raises(MCPDiscoveryUnavailableError, match="Laptop.*did not run"):
        await client.call_tool("echo", {})


def test_round_trip_and_code_reads(db_session: Session, test_user: models.User) -> None:
    """An exported policy cannot create or replace a local binding."""
    from preloop.services.policy.loader import PolicyApplier, export_current_policy
    from preloop.services.runner_mcp import generation
    from preloop.models.crud import crud_mcp_tool
    from preloop.services import mcp_code_reads

    db = db_session
    key = hashlib.sha256(uuid4().bytes).hexdigest()
    runner = crud_flow_runner.create(
        db,
        obj_in=dict(
            account_id=test_user.account_id,
            registered_by_user_id=test_user.id,
            name="Laptop",
            token_hash=key,
        ),
    )
    server = crud_mcp_server.create(
        db,
        obj_in=dict(
            name="documents",
            account_id=test_user.account_id,
            owner_user_id=test_user.id,
            runner_id=runner.id,
            runner_generation=generation(key),
            transport="runner",
            url="",
            tool_prefix="desk",
        ),
    )
    crud_mcp_tool.replace_inventory(
        db,
        server_id=server.id,
        tools=[
            dict(
                name="list_documents",
                input_schema={"type": "object"},
                annotations={"readOnlyHint": True},
                description="List documents",
                discovered_at="2026-01-01T00:00:00",
            )
        ],
    )
    db.commit()
    assert any(
        choice.name == "list_documents"
        for choice in mcp_code_reads.settings(db, test_user).tools
    )
    from preloop.models.crud import tool_sets

    selection = tool_sets.save(
        db,
        test_user.account_id,
        test_user.id,
        None,
        name="Public tools",
        slug="public-tools",
        description="",
        enabled=True,
        include_builtins=False,
        members={(None, "ask_user")},
    )
    preview = tool_sets.project_assignment(
        db,
        test_user.account_id,
        kind="users",
        subject_id=str(test_user.id),
        user_id=None,
        target=selection.id,
        previous=None,
    )
    assert preview["blocked"]["server"] != server.name
    tool_sets.save(
        db,
        test_user.account_id,
        test_user.id,
        selection.id,
        name="Public tools",
        slug="public-tools",
        description="",
        enabled=True,
        include_builtins=False,
        members={(server.id, "list_documents")},
    )
    viewer = SimpleNamespace(
        account_id=test_user.account_id, id=uuid4(), is_active=True
    )
    sanitized = export_current_policy(db, test_user.account_id, viewer=viewer)
    assert not sanitized.mcp_servers and not sanitized.tool_sets
    tool_sets.remove(db, test_user.account_id, selection.id)
    assert not export_current_policy(db, test_user.account_id).mcp_servers
    policy = export_current_policy(db, test_user.account_id, viewer=test_user)
    assert policy.mcp_servers and policy.mcp_servers[0].runner_id == runner.id
    assert (
        key not in policy.model_dump_json()
        and generation(key) not in policy.model_dump_json()
    )
    applier = PolicyApplier(
        db, test_user.account_id, actor_id=test_user.id, viewer=test_user
    )
    assert applier.apply(policy).success
    db.refresh(server)
    assert server.tool_prefix == "desk" and not server.runner_shared
    policy.mcp_servers[0].runner_id = uuid4()
    with pytest.raises(ValueError):
        applier._apply_mcp_servers(policy.mcp_servers, False)
    test_user.is_active = False
    db.flush()
    assert not binding(db, server, test_user.account_id, test_user.id)
    test_user.is_active = True
    db.flush()
    crud_flow_runner.delete(db, id=runner.id)
    db.refresh(server)
    assert not binding(db, server, test_user.account_id, test_user.id)
    assert not export_current_policy(db, test_user.account_id).mcp_servers


@pytest.mark.asyncio
async def test_old_peer_and_oversize() -> None:
    """Reject unsupported and oversized requests before contacting NATS."""
    from preloop.services.runner_mcp import LIMIT

    ids = uuid4(), uuid4(), uuid4(), uuid4()
    with pytest.raises(MCPDiscoveryUnavailableError, match="Update the runner"):
        await RunnerTarget(*ids, "Laptop", "current", compatible=False).request(
            "tools/list"
        )
    with pytest.raises(MCPDiscoveryUnavailableError, match="too large"):
        await RunnerTarget(*ids, "Laptop", "current").request(
            "tools/call", name="demo", arguments={"text": "a" * LIMIT}
        )


@pytest.mark.asyncio
async def test_bridge_requires_live_socket() -> None:
    """A sleepy machine gets no arguments and no call on reconnect."""
    import asyncio
    import json
    import time
    from unittest.mock import AsyncMock

    from preloop.services.runner_mcp import RunnerMCPBridge

    socket = AsyncMock()
    bridge = RunnerMCPBridge(socket, uuid4(), uuid4(), "socket", "hash")
    message = AsyncMock()
    request: dict[str, Any] = {
        "mcp": {
            "version": 1,
            "entry": str(uuid4()),
            "expires": time.time() + 8,
            "method": "tools/call",
            "name": "echo",
            "arguments": {"text": "private"},
        },
        "scan": False,
        "user": str(uuid4()),
    }
    message.data = json.dumps(request).encode()
    await asyncio.wait_for(bridge.dispatch(message), 3)
    assert json.loads(message.respond.await_args.args[0]) == {"error": "offline"}
    probe = socket.send_json.await_args.args[0]
    assert set(probe) == {"type", "request_id"}
    assert probe["type"] == "mcp_probe"
    bridge.response({**probe, "type": "mcp_ready"})
    assert not bridge.pending and not bridge.probes
    socket.send_json.assert_awaited_once()
    request["mcp"]["command"] = "unexpected"
    message.data = json.dumps(request).encode()
    await bridge.dispatch(message)
    assert json.loads(message.respond.await_args.args[0]) == {"error": "refused"}
    socket.send_json.assert_awaited_once()
    await bridge.close()


@pytest.mark.parametrize("transport", ["runner", "http-streaming", "rest-api"])
def test_private_runner_management(
    client: TestClient, db_session: Session, test_user: models.User, transport: str
) -> None:
    """A manager cannot inspect, govern or remove a peer's private server."""
    from preloop.models.crud import (
        crud_tool_access_rule,
        crud_tool_configuration,
        crud_user,
    )
    from preloop.models.schemas.tool_configuration import ToolConfigurationCreate
    from preloop.services.runner_mcp import generation

    for permission in (
        "view_mcp_servers",
        "create_mcp_servers",
        "delete_mcp_servers",
        "edit_mcp_servers",
        "manage_mcp_servers",
        "view_tools",
        "manage_tools",
        "manage_policies",
    ):
        grant_permission(db_session, test_user, permission)
    owner = crud_user.create(
        db_session,
        obj_in=dict(
            id=uuid4(),
            account_id=test_user.account_id,
            username="machine-owner",
            email="owner@example.com",
            is_active=True,
            email_verified=True,
        ),
    )
    key = hashlib.sha256(uuid4().bytes).hexdigest()
    runner = crud_flow_runner.create(
        db_session,
        obj_in=dict(
            account_id=owner.account_id,
            registered_by_user_id=owner.id,
            name="Laptop",
            token_hash=key,
        ),
    )
    server = crud_mcp_server.create(
        db_session,
        obj_in=dict(
            name="documents",
            account_id=owner.account_id,
            owner_user_id=owner.id,
            runner_id=runner.id if transport == "runner" else None,
            runner_generation=generation(key) if transport == "runner" else None,
            transport=transport,
            only_me=transport != "runner",
            url="" if transport == "runner" else "https://example.com/mcp",
        ),
    )
    path = f"/api/v1/mcp-servers/{server.id}"
    scope = dict(tool_name="read", tool_source="mcp", mcp_server_id=str(server.id))
    config = crud_tool_configuration.create(
        db_session,
        config_in=ToolConfigurationCreate(account_id=str(owner.account_id), **scope),
    )
    rule = crud_tool_access_rule.create(
        db_session,
        obj_in=dict(
            account_id=owner.account_id, tool_configuration_id=config.id, action="deny"
        ),
    )
    configs = "/api/v1/tool-configurations"
    config_path = f"{configs}/{config.id}"
    rule_path = f"/api/v1/access-rules/{rule.id}"

    responses = {
        "catalog": client.get(path + "/catalog-entry"),
        "starter": client.post(path + "/starter-rules", json={"rule_ids": ["read"]}),
        "suggest": client.post(path + "/rule-suggestions", json={}),
        "save": client.post(
            path + "/rule-suggestions/save",
            json={"rules": [{"tool": "read", "action": "deny"}]},
        ),
        "access": client.put(path + "/runner-access", json={"shared": False}),
        "oauth": client.post(path + "/oauth/authorize-token"),
        "disconnect": client.post(path + "/oauth/disconnect"),
        "configure": client.post(configs, json=scope),
        "config": client.get(config_path),
        "config edit": client.put(config_path, json={"is_enabled": False}),
        "rules": client.get(config_path + "/access-rules"),
        "rule edit": client.put(rule_path, json={"action": "allow"}),
        "rule removal": client.delete(rule_path),
        "config removal": client.delete(config_path),
        "delete": client.delete(path),
    }
    assert {name: r.status_code for name, r in responses.items()} == dict.fromkeys(
        responses, 404
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [
        "auth",
        "refused_connection",
        "missing",
        "exited",
        "timeout",
        "protocol",
        "too_large",
        "synthetic-private",
        "upstream",
    ],
)
async def test_fixed_scan_diagnostics(
    code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only listed scan reasons may cross the socket or reach a caller."""
    import asyncio
    import json
    from unittest.mock import AsyncMock

    from preloop.services.runner_mcp import RunnerMCPBridge

    bridge = RunnerMCPBridge(AsyncMock(), uuid4(), uuid4(), "socket", "hash")
    future = bridge.pending["scan"] = asyncio.get_running_loop().create_future()
    bridge.response(
        {
            "type": "mcp_response",
            "request_id": "scan",
            "error": code,
            "detail": "synthetic-private",
        }
    )
    expected = "upstream" if code == "synthetic-private" else code
    assert future.result() == {"error": expected}
    nc = AsyncMock()
    nc.request.return_value = SimpleNamespace(data=json.dumps(future.result()).encode())
    monkeypatch.setattr(
        "preloop.services.runner_mcp._connect", AsyncMock(return_value=nc)
    )
    target = RunnerTarget(uuid4(), uuid4(), uuid4(), uuid4(), "Laptop", "current")
    with pytest.raises(MCPDiscoveryUnavailableError) as failure:
        await target.request("tools/list")
    assert "synthetic-private" not in str(failure.value)
    assert ("rescan" in str(failure.value).lower()) == (expected != "upstream")
    with pytest.raises(MCPDiscoveryUnavailableError, match="may have run"):
        await target.request("tools/call")


@pytest.mark.asyncio
async def test_cached_scan_and_replacement_race(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A late listing cannot re-enable a replacement or mask its next error."""
    from unittest.mock import AsyncMock

    from preloop.services import mcp_tool_discovery, runner_mcp

    key = hashlib.sha256(uuid4().bytes).hexdigest()
    runner = crud_flow_runner.create(
        db_session,
        obj_in=dict(
            account_id=test_user.account_id,
            registered_by_user_id=test_user.id,
            name="Laptop",
            token_hash=key,
        ),
    )
    server = crud_mcp_server.create(
        db_session,
        obj_in=dict(
            name="documents",
            account_id=test_user.account_id,
            owner_user_id=test_user.id,
            runner_id=runner.id,
            runner_generation=runner_mcp.generation(key),
            transport="runner",
            url="",
            last_scan_at="2026-01-01T00:00:00",
        ),
    )
    client = AsyncMock()
    pool = AsyncMock()
    pool.get_client.return_value = client
    monkeypatch.setattr(mcp_tool_discovery, "get_mcp_client_pool", lambda: pool)
    for code in ("auth", "missing"):
        client.list_tools.side_effect = MCPDiscoveryUnavailableError(
            runner_mcp.SCAN_ADVICE[code]
        )
        with pytest.raises(MCPDiscoveryUnavailableError) as caught:
            await mcp_tool_discovery.scan_mcp_server_tools(
                server.id, db_session, user=test_user
            )
        assert str(caught.value) == runner_mcp.SCAN_ADVICE[code]
        assert server.status == "active" and server.last_scan_at

    async def replace_before_return() -> list[Any]:
        """Simulate an update after the websocket reply but before publication."""
        locked = crud_mcp_server.get(db_session, id=server.id, for_update=True)
        assert locked
        crud_mcp_server.replace_runner_settings(
            db_session, locked, runner_mcp.generation(key), "documents"
        )
        return []

    client.list_tools.side_effect = replace_before_return
    with pytest.raises(MCPDiscoveryUnavailableError, match="settings changed"):
        await mcp_tool_discovery.scan_mcp_server_tools(
            server.id, db_session, user=test_user
        )
    db_session.refresh(server)
    assert server.last_scan_at is None and server.status == "error"
