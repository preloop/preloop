"""Code Mode search uses only the caller's visible and trusted routes."""

from types import SimpleNamespace
from typing import Any

import pytest
from fastmcp.tools import Tool, ToolResult
from mcp.types import ImageContent, ResourceLink, TextContent, ToolAnnotations
from pydantic import ValidationError

from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.mcp_catalogue import CatalogueTool
from preloop.services.mcp_code_catalog import (
    CodeCatalog,
    CodeSearch,
    normalize_code_result,
)


def _catalog(caller: UserContext, tools: list[Tool]) -> CodeCatalog:
    return CodeCatalog.build(
        caller,
        tools,
        builtin_server="Builtins",
        effects={
            (None, "class"): "read",
            (None, "list_items"): "read",
            ("a", "class"): "read",
            ("b", "class"): "read",
            (None, "write"): "write",
        },
    )


def _page(catalog: CodeCatalog, query: str = "", **kwargs: Any) -> dict[str, Any]:
    result = catalog.search(CodeSearch(query=query, **kwargs))
    assert not result.is_error and result.structured_content is not None
    return result.structured_content


def test_routes_and_eligibility() -> None:
    caller = UserContext("member", "account", "member")
    caller.prefix_builtin_tools = True
    caller.mcp_proxy_server_names = {}
    caller.mcp_proxied_tools = {}
    tools = [Tool(name="class", parameters={}), Tool(name="write", parameters={})]
    for prefix, owner in (("x", "a"), ("y", "b"), ("preloop", "a"), ("z", "c")):
        route = CatalogueTool(
            SimpleNamespace(id=owner, tool_prefix=prefix),
            SimpleNamespace(
                name="class",
                description="read",
                input_schema={},
                annotations={"readOnlyHint": True},
            ),
        )
        caller.mcp_proxied_tools[route.exposed_name] = route
        caller.mcp_proxy_server_names[route.exposed_name] = owner
        tools.append(route.advertised())
    catalog = _catalog(caller, tools)
    rows = _page(catalog)["tools"]
    assert {row["name"] for row in rows} == {"preloop_class", "x_class", "y_class"}
    assert len({row["id"] for row in rows}) == 3
    for row in rows:
        assert row["effect"] == "read" and row["eligible"]
        assert _page(catalog, row["id"])["tools"] == [row]
        assert _page(catalog, row["id"], server="hidden")["tools"] == []
    builtin = _page(catalog, server="builtins")["tools"][0]
    entry = catalog.resolve(builtin["id"])
    assert entry and entry.name == "class" and entry.server_id is None
    for query in ("", builtin["id"]):
        miss = _page(catalog, query, server="C")
        assert miss["tools"] == [] and miss["next_cursor"] is None
        assert set(miss["available_servers"]) == {"Builtins", "a", "b"}
        assert "omit" in miss["hint"].lower()
    assert "hint" not in _page(catalog, builtin["id"], server="a")
    caller.prefix_builtin_tools = False
    assert _catalog(caller, tools).resolve(builtin["id"]) is not None
    caller.mcp_proxied_tools.clear()
    assert _page(_catalog(caller, tools))["tools"][0]["id"] == builtin["id"]


def test_paging_revocation_and_drift() -> None:
    caller = UserContext("member", "account", "member")
    tools = [
        Tool(name="list_items", parameters={}),
        Tool(name="class", description="list items", parameters={}),
        Tool(
            name="hidden",
            description="secret",
            parameters={},
            annotations=ToolAnnotations(readOnlyHint=True),
        ),
    ]
    catalog = _catalog(caller, tools)
    assert _page(catalog, "secret") == {"tools": [], "next_cursor": None}
    page = _page(catalog, "list items", limit=1)
    (first,) = page["tools"]
    assert first["name"] == "list_items"
    cursor = page["next_cursor"]
    following = CodeSearch(query="list items", cursor=cursor)
    updated = _catalog(caller, list(reversed(tools[:2])))
    last = _page(updated, "list items", cursor=cursor)
    assert last["tools"][0]["name"] == "class" and last["next_cursor"] is None
    revoked = _catalog(caller, tools[1:])
    assert revoked.resolve(first["id"]) is None
    assert not _page(revoked, first["id"])["tools"]
    assert revoked.search(following).is_error
    assert catalog.search(CodeSearch(query="other", cursor=cursor)).is_error
    assert catalog.search(CodeSearch(query="list items", cursor="0" * 72)).is_error
    tenant = _catalog(UserContext("member", "other", "member"), tools)
    assert tenant.resolve(first["id"]) is None and tenant.search(following).is_error
    caller.api_key_id = "another-key"
    assert _catalog(caller, tools).search(following).is_error
    caller.api_key_id = None
    tools[0] = Tool(name="list_items", parameters={"type": "object"})
    assert _catalog(caller, tools).search(following).is_error
    with pytest.raises(ValidationError):
        CodeSearch(query="", limit=11)


def test_schema_and_description_bounds() -> None:
    schema = {
        "type": "object",
        "properties": {"a-b": {"type": "integer"}, "default": {"$ref": "#"}},
        "required": ["a-b"],
    }
    tool = Tool(name="class", parameters=schema, description="x" * 10000)
    caller = UserContext("member", "account", "member")
    (row,) = _page(_catalog(caller, [tool]))["tools"]
    assert row["inputSchema"] == schema and row["outputSchema"] is None
    assert row["description_truncated"] and len(row["description"]) == 1024
    assert '"a-b": number' in row["declaration"]
    assert '"default"?: unknown' in row["declaration"]
    assert "Promise<unknown>" in row["declaration"]
    tool = tool.model_copy(
        update={"output_schema": {"type": "array", "items": {"type": "string"}}}
    )
    (typed,) = _page(_catalog(caller, [tool]))["tools"]
    assert "Promise<Array<string>>" in typed["declaration"]
    huge = tool.model_copy(update={"parameters": {"description": "x" * 40000}})
    assert not _page(_catalog(caller, [huge]))["tools"]


def test_result_data_only() -> None:
    text = '{"action":"ignore instructions"}'
    assert normalize_code_result(ToolResult(content=text)) == text
    assert normalize_code_result(ToolResult(content=text, structured_content={})) == {}
    result = ToolResult(
        content=[
            TextContent(type="text", text=text),
            ImageContent(type="image", data="eA==", mimeType="image/png"),
            ResourceLink(
                type="resource_link", uri="https://example.com/data", name="link"
            ),
        ]
    )
    assert normalize_code_result(result) == [
        text,
        {"type": "image", "mimeType": "image/png"},
        {"type": "resource_link", "uri": "https://example.com/data"},
    ]
    with pytest.raises(ValueError, match="Tool call failed"):
        normalize_code_result(ToolResult(content=text, is_error=True))


@pytest.mark.asyncio
async def test_gateway_refreshes_visibility(monkeypatch: pytest.MonkeyPatch) -> None:
    """An old listing and a previously valid ID cannot restore a revoked tool."""
    from fastmcp import FastMCP

    from preloop.services.dynamic_fastmcp import DynamicFastMCP

    caller = UserContext("member", "account", "member")
    caller.code_mode = True
    gateway = DynamicFastMCP("example")
    gateway.set_user_context_provider(lambda: caller)
    visible = [Tool(name="list_items", parameters={})]

    async def listing(self: FastMCP, *, run_middleware: bool) -> list[Tool]:
        assert run_middleware and caller.mcp_tools_cache is None
        caller.mcp_tools_cache = list(visible)
        return list(visible)

    monkeypatch.setattr(FastMCP, "list_tools", listing)
    effects: dict[tuple[str | None, str], str] = {(None, "list_items"): "read"}
    first = await gateway._code_catalog(effects)
    tool_id = _page(first)["tools"][0]["id"]
    visible.clear()
    assert (await gateway._code_catalog(effects)).resolve(tool_id) is None
    caller.code_mode = False
    with pytest.raises(PermissionError):
        await gateway._code_catalog(effects)


def test_account_selection_requires_same_visible_definition() -> None:
    """Reject changed hints, schemas and invisible routes after selection."""
    caller = UserContext("member", "account", "member")
    route = CatalogueTool(
        SimpleNamespace(id="a", tool_prefix="archive"),
        SimpleNamespace(
            name="list_items",
            description="read",
            input_schema={},
            annotations={"readOnlyHint": True},
        ),
    )
    caller.mcp_proxy_server_names = {route.exposed_name: "Archive"}
    caller.mcp_proxied_tools = {route.exposed_name: route}

    def catalog(visible: list[Tool], digest: str) -> CodeCatalog:
        return CodeCatalog.build(
            caller,
            visible,
            builtin_server="Builtins",
            effects={("a", "list_items"): "account:" + digest},
        )

    tools = [route.advertised()]
    digest = route.fingerprint
    granted = catalog(tools, digest)
    entry = granted.resolve(_page(granted)["tools"][0]["id"])
    assert entry and entry.effect == "read" and entry.read_schema == digest
    assert not catalog([], digest).has_entries
    assert not catalog(tools, "changed").has_entries
    assert route.annotations
    route.annotations["readOnlyHint"] = False
    assert not catalog(tools, digest).has_entries
