"""Discovery must use the authenticated catalogue and the real approval path."""

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from fastmcp import Client
from fastmcp.tools import Tool
from mcp.types import TextContent
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from preloop.models import crud, schemas
from preloop.models.crud import tool_sets
from preloop.models.db.session import get_async_db_session
from preloop.services import dynamic_fastmcp, dynamic_fastmcp_http
from preloop.services.approval_service import ApprovalService
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.initialize_mcp import initialize_mcp_with_tools
from preloop.services.mcp_client_pool import UpstreamToolContent
from preloop.services.mcp_discovery import SearchTools, search_tools
from tests.permission_helpers import grant_permission
from tests.services.test_proxied_tool_error_audit import _setup


def _catalogue(*sources: str) -> tuple[list[Tool], dict[str, str]]:
    """Load synthetic snapshots of tool names, descriptions and parameter names."""
    path = Path(__file__).parent / "fixtures" / "mcp_discovery_catalogues.json"
    records = json.loads(path.read_text())
    tools = []
    servers = {}
    for source in sources:
        for name, description, parameters in records[source]:
            schema = {
                "type": "object",
                "properties": {key: {"type": "string"} for key in parameters},
            }
            tools.append(Tool(name=name, description=description, parameters=schema))
            servers[name] = source
    return tools, servers


def test_hosting_catalogue_search() -> None:
    """Rank identifiers, inflections and misspellings in a large hosting API."""
    tools, servers = _catalogue("Hosting")
    assert len(tools) == 300
    for query, expected in (
        ("list_deployments", "list_deployments"),
        ("deploying", "get_deployment"),
        ("domains", "verify_domain"),
        ("git branch", "get_project"),
        ("rollback target", "get_deployment"),
        ("deploymnts", "list_deployments"),
    ):
        result = search_tools(SearchTools(query=query), tools, servers, "Built-in")
        page = json.loads(result.content[0].text)
        assert expected in [t["name"] for t in page["tools"]], query
        assert len(page["tools"]) <= 10


def test_meeting_catalogue_search() -> None:
    """Find recordings across servers, keeping fallback within the visible subset."""
    tools, servers = _catalogue("Conference", "Notebook", "Calendar")
    page = search_tools(SearchTools(query="meeting notes"), tools, servers, "Built-in")
    names = {t["name"] for t in json.loads(page.content[0].text)["tools"]}
    assert {"get_transcript", "list_calls", "search_notes", "list_meetings"} <= names
    allowed = [t for t in tools if t.name != "get_transcript"]
    query = SearchTools(query="transcrpt", server="Conference")
    result = search_tools(query, allowed, servers, "Built-in")
    matches = json.loads(result.content[0].text)["tools"]
    assert matches and all(t["server"] == "Conference" for t in matches)
    assert all(t["name"] != "get_transcript" for t in matches)
    assert not json.loads(search_tools(query, [], servers, "Built-in").content[0].text)[
        "tools"
    ]


@pytest.mark.asyncio
async def test_search_visible_catalogue() -> None:
    """Match intent words in names, descriptions and servers with bounded pages."""
    caller = UserContext(str(uuid4()), str(uuid4()), "member")
    caller.discovery_mode = True
    caller.mcp_tools_cache = [
        Tool(name="listMeetingNotes", parameters={}),
        Tool(name="lookup", description="Find meeting notes", parameters={}),
        Tool(name="records", parameters={}),
        *[Tool(name=f"notes_{n}", parameters={}) for n in range(12)],
    ]
    caller.mcp_proxy_server_names = {"lookup": "Archive", "records": "Meeting Notes"}
    gateway = dynamic_fastmcp.DynamicFastMCP("example")
    gateway.set_user_context_provider(lambda: caller)
    assert [t.name for t in await gateway.list_tools()] == ["search_tools", "call_tool"]
    result = await gateway.call_tool("search_tools", {"query": "Meeting notes"})
    page = json.loads(result.content[0].text)
    assert len(page["tools"]) == page["next_offset"] == 10
    assert {t["name"] for t in page["tools"][:3]} == {
        "listMeetingNotes",
        "lookup",
        "records",
    }
    result = await gateway.call_tool(
        "search_tools", {"query": "notes", "server": "archive"}
    )
    assert [t["name"] for t in json.loads(result.content[0].text)["tools"]] == [
        "lookup"
    ]
    result = await gateway.call_tool(
        "search_tools", {"query": "meeting notes", "offset": 10}
    )
    assert len(json.loads(result.content[0].text)["tools"]) == 5
    malformed: list[tuple[str, dict[str, object]]] = [
        ("listMeetingNotes", {}),
        ("search_tools", {"query": "notes", "offset": -1}),
        ("call_tool", {"name": "meeting_notes", "arguments": []}),
    ]
    for operation, arguments in malformed:
        assert (await gateway.call_tool(operation, arguments)).is_error
    caller.api_key_scopes = ("mcp:write",)
    assert not await gateway.list_tools()
    assert (await gateway.call_tool("search_tools", {"query": "notes"})).is_error


@pytest.mark.asyncio
async def test_discovered_call_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    """Policy sees the target and can refuse it before upstream dispatch."""
    caller = UserContext(str(uuid4()), str(uuid4()), "member")
    caller.discovery_mode = True
    gateway, upstream, _, _ = _setup(monkeypatch, caller)
    evaluate = AsyncMock(return_value=("deny", None, "Blocked"))
    monkeypatch.setattr(
        "preloop.services.policy_evaluator.evaluate_policy_async", evaluate
    )
    result = await gateway.call_tool(
        "call_tool", {"name": "safe_tool", "arguments": {"ok": "yes"}}
    )
    assert result.is_error
    assert evaluate.await_args is not None
    assert evaluate.await_args.kwargs["tool_name"] == "safe_tool"
    assert evaluate.await_args.kwargs["tool_args"] == {"ok": "yes"}
    upstream.call_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_discovered_approval(
    approval_db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> None:
    """Persist the held target, then poll the same request directly and by discovery."""

    def cleanup() -> None:
        """Remove the shared test account after all approval sessions close."""
        with Session(approval_db_engine) as db:
            crud.crud_account.delete_where_in(db, column="id", values=[account_id])
            db.commit()

    with Session(approval_db_engine) as db:
        account_id = crud.crud_account.create(
            db, obj_in={"organization_name": "Example"}
        ).id
        request.addfinalizer(cleanup)
        user = crud.crud_user.create(
            db,
            obj_in={
                "account_id": account_id,
                "username": str(uuid4()),
                "email": "member@example.com",
                "hashed_password": "unused",
                "is_active": True,
            },
        )
        user_id = user.id
        grant_permission(db, user, "decide_approvals")
        server_id = crud.crud_mcp_server.create(
            db,
            obj_in={
                "account_id": account_id,
                "name": "Archive",
                "url": "https://example.com/mcp",
            },
        ).id
        crud.crud_mcp_tool.replace_inventory(
            db,
            server_id=server_id,
            tools=[
                {
                    "name": "publish",
                    "description": "Share meeting notes",
                    "input_schema": {
                        "type": "object",
                        "properties": {"topic": {"type": "string"}},
                    },
                    "discovered_at": "2026-01-01",
                }
            ],
        )
        workflow = crud.crud_approval_workflow.create(
            db,
            account_id=str(account_id),
            obj_in={
                "approval_type": "standard",
                "name": "Review",
                "is_default": True,
                "approver_user_ids": [user_id],
                "async_approval_enabled": True,
                "blocking_wait_seconds": 1,
            },
        )
        crud.crud_tool_configuration.create(
            db,
            config_in=schemas.ToolConfigurationCreate.model_validate(
                {
                    "account_id": str(account_id),
                    "tool_source": "mcp",
                    "tool_name": "publish",
                    "upstream_name": "publish",
                    "mcp_server_id": str(server_id),
                    "justification_mode": "required",
                    "approval_workflow_id": workflow.id,
                }
            ),
        )
        tool_sets.save(
            db,
            account_id,
            user_id,
            None,
            name="Notes",
            slug="notes",
            enabled=True,
            description="",
            include_builtins=False,
            members={(server_id, "publish")},
            rules={(server_id, "publish"): "require_approval"},
        )
        caller = UserContext(str(user_id), str(account_id), "member")
        caller.tool_set_slug = "notes"
        caller.tool_surface = tool_sets.resolve(db, account_id, None, "notes")
    caller.discovery_mode = True
    gateway = initialize_mcp_with_tools()
    gateway.set_user_context_provider(lambda: caller)
    monkeypatch.setattr(
        dynamic_fastmcp_http, "get_current_user_context", lambda: caller
    )
    pool = AsyncMock()
    monkeypatch.setattr(dynamic_fastmcp, "get_mcp_client_pool", lambda: pool)
    monkeypatch.setattr(ApprovalService, "send_notifications", AsyncMock())
    monkeypatch.setattr(ApprovalService, "_broadcast_pending", AsyncMock())
    monkeypatch.setattr(
        "preloop.services.approval_summary.generate_approval_summary",
        AsyncMock(return_value=None),
    )
    audit = MagicMock()
    monkeypatch.setattr(
        "preloop.plugins.base.get_plugin_manager",
        lambda: MagicMock(get_service=MagicMock(return_value=audit)),
    )
    async with Client(gateway) as client:
        found = await client.call_tool_mcp("search_tools", {"query": "meeting notes"})
        schema = json.loads(found.content[0].text)["tools"][0]["inputSchema"]
        assert "justification" in schema["required"]
        args = {"topic": "planning"}
        target = {"name": "publish", "arguments": args}
        missing = await client.call_tool_mcp("call_tool", target)
        assert "justification" in missing.content[0].text
        audit.reset_mock()
        target["arguments"] = {**args, "justification": "Share the agenda"}
        held = await client.call_tool_mcp("call_tool", target)
        pending = json.loads(held.content[0].text)
        assert pending["status"] == "pending_approval"
        poll = {"request_id": pending["request_id"]}
        with Session(approval_db_engine) as db:
            rows = crud.crud_approval_request.get_multi_by_account(
                db, account_id=str(account_id)
            )
            assert len(rows) == 1
            row = rows[0]
            assert str(row.id) == poll["request_id"]
            assert (row.tool_name, row.tool_args, row.agent_reasoning) == (
                "publish",
                args,
                "Share the agenda",
            )
        assert any(
            call.kwargs["tool_name"] == "publish" and call.kwargs["tool_args"] == args
            for call in audit.log_tool_call_async.call_args_list
        )
        caller.oauth_client_id = "another-client"
        refused = await client.call_tool_mcp(
            "call_tool", {"name": "get_approval_status", "arguments": poll}
        )
        assert "access denied" in json.loads(refused.content[0].text)["error"]
        caller.oauth_client_id = None
        status = await client.call_tool_mcp(
            "call_tool", {"name": "get_approval_status", "arguments": poll}
        )
        caller.discovery_mode = False
        direct = await client.call_tool_mcp("get_approval_status", poll)
        assert (
            json.loads(status.content[0].text)["status"]
            == json.loads(direct.content[0].text)["status"]
            == "pending"
        )
        pool.get_client.assert_not_awaited()

        monkeypatch.setattr(ApprovalService, "_broadcast_approval_update", AsyncMock())
        async with get_async_db_session() as session:
            await ApprovalService(session, "https://example.com").approve_request(
                UUID(poll["request_id"]), user_id=user_id, channel="console"
            )
        caller.discovery_mode = True
        upstream = pool.get_client.return_value
        upstream.call_tool.return_value = UpstreamToolContent(
            [TextContent(type="text", text="published")]
        )
        for _ in range(2):
            approved = await client.call_tool_mcp(
                "call_tool", {"name": "get_approval_status", "arguments": poll}
            )
            assert "published" in approved.content[0].text
        upstream.call_tool.assert_awaited_once()
        assert upstream.call_tool.await_args.args == ("publish", args)


@pytest.mark.asyncio
@pytest.mark.parametrize("with_set", [False, True])
async def test_member_catalogue_intersects_own_inventory(
    monkeypatch: pytest.MonkeyPatch, with_set: bool
) -> None:
    """A member can discover only tools advertised to their connection."""
    from preloop.models import models

    gateway = dynamic_fastmcp.DynamicFastMCP("example")
    server = models.MCPServer(
        id=uuid4(),
        name="Records",
        tool_prefix="records",
        url="https://example.com/mcp",
        auth_type="oauth",
        connection_mode="per_member",
    )
    pairs = [
        (
            server,
            models.MCPTool(
                name=name, input_schema={"type": "object", "properties": {}}
            ),
        )
        for name in ("list_reports", "list_accounts")
    ]
    monkeypatch.setattr(dynamic_fastmcp, "get_db", lambda: iter([MagicMock()]))
    monkeypatch.setattr(
        dynamic_fastmcp.crud_account, "get", MagicMock(return_value=None)
    )
    monkeypatch.setattr(
        dynamic_fastmcp.crud_tool_configuration,
        "get_multi_by_account",
        MagicMock(return_value=[]),
    )
    monkeypatch.setattr(
        "preloop.services.mcp_tool_discovery._get_proxied_tools_sync",
        MagicMock(return_value=pairs),
    )
    pool = AsyncMock()
    monkeypatch.setattr(dynamic_fastmcp, "get_mcp_client_pool", lambda: pool)
    account = str(uuid4())
    for allowed in ("list_reports", "list_accounts"):
        caller = UserContext(str(uuid4()), account, "member")
        if with_set:
            caller.tool_surface = tool_sets.ToolSurface(
                True, False, frozenset({(server.id, None)})
            )
        gateway.set_user_context_provider(lambda caller=caller: caller)
        config = {
            "server_id": str(server.id),
            "connection_id": str(uuid4()),
            "auth_type": "oauth",
        }
        snapshot = dynamic_fastmcp.GrantDispatchSnapshot(
            account,
            "records_list_reports",
            server.name,
            "list_reports",
            config,
            identity={"mode": "member", "connection_id": config["connection_id"]},
        )
        monkeypatch.setattr(
            dynamic_fastmcp,
            "_prepare_grant_dispatch",
            AsyncMock(return_value=(snapshot, None)),
        )
        pool.get_client.return_value.list_tools.return_value = [
            Tool(name=allowed, parameters={})
        ]
        visible = await gateway.list_tools()
        assert [t.name for t in visible] == [f"records_{allowed}"]
        pool.get_client.assert_awaited_with(**config)
        caller.discovery_mode = True
        result = await gateway.call_tool("search_tools", {"query": "list"})
        assert [t["name"] for t in json.loads(result.content[0].text)["tools"]] == [
            f"records_{allowed}"
        ]


@pytest.mark.asyncio
async def test_prefix_is_a_caller_local_projection() -> None:
    """Search and list retain upstream routes and never modify the cached tools."""
    caller = UserContext(str(uuid4()), str(uuid4()), "member")
    caller.mcp_tools_cache = [
        Tool(name=name, parameters={})
        for name in ("get_issue", "preloop_example", "remote", "preloop_remote")
    ]
    caller.mcp_proxy_server_names = {"remote": "Remote", "preloop_remote": "Remote"}
    gateway = dynamic_fastmcp.DynamicFastMCP("example")
    gateway.set_user_context_provider(lambda: caller)
    caller.prefix_builtin_tools = True
    listed = [t.name for t in await gateway.list_tools()]
    assert listed == [
        "preloop_get_issue",
        "preloop_example",
        "remote",
        "preloop_remote",
    ]
    caller.discovery_mode = True
    result = await gateway.call_tool("search_tools", {"query": "preloop_get_issue"})
    assert json.loads(result.content[0].text)["tools"][0]["name"] == listed[0]
    caller.discovery_mode = caller.prefix_builtin_tools = False
    assert (await gateway.list_tools())[0].name == "get_issue"


@pytest.mark.asyncio
async def test_prefix_header_check_uses_builtin_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check the selected built-in even when an upstream shares its alias."""
    caller = UserContext(str(uuid4()), str(uuid4()), "member")
    caller.prefix_builtin_tools = True
    gateway = dynamic_fastmcp.DynamicFastMCP("example")
    gateway.set_user_context_provider(lambda: caller)
    public = "preloop_get_issue"
    builtin = Tool(name="get_issue", parameters={"type": "object"})
    caller.mcp_proxy_server_names = {public: "Remote"}
    caller.mcp_proxied_tools = {public: MagicMock()}
    visible = [builtin, Tool(name=public, parameters={})]
    monkeypatch.setattr(gateway, "_invocation_tools", AsyncMock(return_value=visible))
    headers = AsyncMock(side_effect=[False, True])
    monkeypatch.setattr(gateway, "_may_declare_param_headers", headers)
    monkeypatch.setattr(dynamic_fastmcp, "_member_listed", lambda _: True)
    inventory = AsyncMock(return_value=set())
    monkeypatch.setattr(dynamic_fastmcp, "_member_inventory", inventory)

    checked = await gateway._header_check_tools(public)
    headers.assert_awaited_with(caller.account_id, builtin.name)
    assert [(tool.name, tool.parameters) for tool in checked] == [
        (public, builtin.parameters)
    ]
    inventory.assert_not_awaited()


def test_unknown_server_suggests_only_visible_names() -> None:
    """A local alias can be corrected without listing filtered-out routes."""
    tools = [Tool(name="lookup", parameters={})]
    routes = {"lookup": "Archive", "other": "Hidden"}
    result = search_tools(SearchTools(query="", server="local"), tools, routes, "Core")
    page = json.loads(result.content[0].text)
    assert page == result.structured_content
    assert page["tools"] == [] and page["available_servers"] == ["Archive"]
    assert "omit" in page["hint"].lower()
    valid = search_tools(SearchTools(query="", server="ARCHIVE"), tools, routes, "Core")
    assert "hint" not in json.loads(valid.content[0].text)
