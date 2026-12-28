"""Standalone benchmark fixture. Use real Code Mode and substitute only local infrastructure."""

import json
import os
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import AsyncMock, Mock, patch

from fastmcp import FastMCP
from fastmcp.tools import Tool, ToolResult

from preloop.services import mcp_code_gateway as gateway
from preloop.services import mcp_code_trace as traces
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.mcp_code_catalog import CodeCatalog

ACCOUNT = "00000000-0000-4000-8000-000000000001"
READS = ["get_issue", "critical_issues", "linked_prs", "list_builds"]
SCRIPTS = {
    "lookup": "async tools => (await tools.call('get_issue',{issue:7})).title",
    "filter": """async tools => (await tools.call('list_builds',{})).items
.filter(row => row.failed).map(row => row.id)""",
    "join": """async tools => {
  let page = 1, missing = [];
  while (page) {
    const issues = await tools.call('critical_issues',{page});
    for (const issue of issues.items) {
      const prs = await tools.call('linked_prs',{issue});
      if (!prs.items.length) missing.push(issue);
    }
    page = issues.next;
  }
  return missing;
}""",
    "batch": """async tools => {
  for (const issue of [1,2,3]) await tools.call('close_issue',{issue});
}""",
}


async def code_server(native: FastMCP, calls: list[str]) -> FastMCP:
    """Expose gateway wrappers with synthetic routes and in-memory trace storage."""
    server = FastMCP("code")
    caller = UserContext("member", ACCOUNT, "member")
    tools = list(await native.list_tools())
    caller.mcp_proxy_server_names = {tool.name: "fixture" for tool in tools}
    caller.mcp_proxied_tools = {
        tool.name: SimpleNamespace(
            exposed_name=tool.name, name=tool.name, server=SimpleNamespace(id="fixture")
        )
        for tool in tools
    }

    async def catalog(effects: dict[tuple[str | None, str], str]) -> CodeCatalog:
        return CodeCatalog.build(
            caller, tools, builtin_server="Builtins", effects=effects
        )

    async def dispatch(name: str, args: dict[str, Any], **kwargs: Any) -> ToolResult:
        return await native.call_tool(name, args)

    async def memory(operation: Callable[[None], Any]) -> Any:
        return operation(None)

    harness = Mock()
    harness._api_key_scope_allowed.return_value = True
    harness._halt_dispatch_denial = AsyncMock(return_value=None)
    harness._code_catalog = catalog
    harness.call_tool = dispatch
    allow = json.dumps({ACCOUNT: {"fixture": READS}})

    class Wrapper(Tool):
        async def run(self, arguments: dict[str, Any]) -> ToolResult:
            storage = Mock()
            storage.get.side_effect = lambda *a, **kw: storage.create.call_args.args[1]
            with (
                patch.dict(os.environ, PRELOOP_CODE_READS=allow),
                patch.object(traces, "_run", memory),
                patch.object(traces, "storage", storage),
            ):
                result = await gateway.handle(harness, caller, self.name, arguments)
            if self.name == "execute" and result.structured_content:
                row = storage.create.call_args.args[1]
                check_receipts(row, result.structured_content, calls)
            return result

    for tool in gateway.wrappers():
        server.add_tool(
            Wrapper(
                name=tool.name, description=tool.description, parameters=tool.parameters
            )
        )
    return server


def check_receipts(row: Any, envelope: dict[str, Any], calls: list[str]) -> None:
    """Reconcile the execution and each ordered child with the fixture."""
    children = row.children
    denied = envelope.get("error") == "denied"
    if (
        str(row.id) != envelope["execution_id"]
        or row.state != envelope["state"]
        or row.usage != envelope["usage"]
        or row.usage["calls"] != len(children)
        or len(children) != len(calls) + int(denied)
        or (denied and children[-1]["state"] != "denied")
    ):
        raise ValueError("Execution receipt mismatch")
    for index, name in enumerate(calls):
        child = children[index]
        if (
            child["tool_name"] != name
            or child["sequence"] != index + 1
            or child["state"] != "completed"
            or child["audit_id"] != child["id"]
            or child["server_id"] != "fixture"
            or not child["tool_id"]
        ):
            raise ValueError("Child receipt mismatch")
