"""Small MCP surface for searching a caller's already filtered tool list."""

import json
import re
from typing import Any

from fastmcp.tools import Tool, ToolResult
from pydantic import BaseModel, Field

PAGE_SIZE = 10


class SearchTools(BaseModel, extra="forbid", strict=True):
    """Search tool names, descriptions and server names for intent words.

    Return up to ten matching tools and input schemas. Use an empty query to
    browse, an exact server name to narrow results and next_offset to continue.
    """

    query: str = Field(max_length=512)
    server: str | None = None
    offset: int = Field(default=0, ge=0)


class CallTool(BaseModel, extra="forbid", strict=True):
    """Run one tool returned by search_tools with its exact name and arguments.

    Include any required justification inside arguments. For a pending approval,
    use call_tool with name get_approval_status and arguments containing request_id.
    """

    name: str = Field(min_length=1)
    arguments: dict[str, Any]


def discovery_tools() -> list[Tool]:
    """Describe the two protocol operations without registering shared tools."""
    return [
        Tool(name=name, description=model.__doc__, parameters=model.model_json_schema())
        for name, model in (("search_tools", SearchTools), ("call_tool", CallTool))
    ]


def _words(text: str) -> set[str]:
    """Split identifiers and prose into case-insensitive search terms."""
    split = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    return set(re.findall(r"[^\W_]+", split.casefold()))


def search_tools(
    search: SearchTools,
    tools: list[Tool],
    servers: dict[str, str],
    builtin_server: str,
) -> ToolResult:
    """Rank matches by exact name and number of distinct query terms found.

    Args:
        search: Validated search arguments.
        tools: Tools visible to this caller, with their advertised schemas.
        servers: Proxy routes for this caller only.
        builtin_server: Display name for the gateway's built-in tools.

    Returns:
        One page in both text and structured MCP representations.
    """
    query = search.query.strip().casefold()
    terms = _words(search.query)
    matches = []
    for tool in tools:
        server = servers.get(tool.name, builtin_server)
        if search.server is not None and server.casefold() != search.server.casefold():
            continue
        name = tool.name.casefold()
        words = _words(f"{tool.name} {tool.description or ''} {server}")
        score = len(terms & words)
        if query and not score and name != query:
            continue
        matches.append((name != query, -score, name, tool, server))
    matches.sort(key=lambda match: match[:3])
    end = search.offset + PAGE_SIZE
    page = {
        "tools": [
            {
                "name": tool.name,
                "server": server,
                "description": tool.description or "",
                "inputSchema": tool.parameters,
            }
            for _, _, _, tool, server in matches[search.offset : end]
        ],
        "next_offset": end if end < len(matches) else None,
    }
    return ToolResult(content=json.dumps(page), structured_content=page)
