"""Small MCP surface for searching a caller's already filtered tool list."""

import json
import re
from typing import Any

from fastmcp.tools import Tool, ToolResult
from pydantic import BaseModel, Field

PAGE_SIZE = 10


class SearchTools(BaseModel, extra="forbid", strict=True):
    """Search tool and parameter names, descriptions and server names.

    Return up to ten matches or closest suggestions with schemas. Use an empty
    query to browse, an exact server name to filter and next_offset to continue.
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


def _stem(word: str) -> str:
    """Fold common English plurals and verb forms in tool identifiers."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith(("ches", "shes", "sses", "xes", "zzes", "aliases", "statuses")):
        word = word[:-2]
    elif len(word) > 3 and not word.endswith(("ss", "us", "is")):
        word = word.removesuffix("s")
    for ending in ("ing", "ed", "ment"):
        if word.endswith(ending) and len(word) >= len(ending) + 3:
            word = word[: -len(ending)]
            if word[-1] == word[-2] and word[-1] in "bdgmnprt":
                word = word[:-1]
            break
    return word.removesuffix("e") if len(word) > 4 else word


def _trigrams(word: str) -> set[str]:
    """Include word boundaries so short identifiers also have a fingerprint."""
    padded = f" {word} "
    return {padded[i : i + 3] for i in range(len(word))}


def _similarity(query: set[str], words: set[str]) -> float:
    """Score the closest single word by shared character trigrams."""
    return max(
        (len(query & grams) / len(query | grams) for grams in map(_trigrams, words)),
        default=0.0,
    )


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
    terms = {_stem(word) for word in _words(search.query)}
    matches = []
    suggestions = []
    for tool in tools:
        server = servers.get(tool.name, builtin_server)
        if search.server is not None and server.casefold() != search.server.casefold():
            continue
        name = tool.name.casefold()
        names = _words(tool.name)
        properties = tool.parameters.get("properties")
        params = _words(" ".join(properties)) if isinstance(properties, dict) else set()
        words = names | params | _words(f"{tool.description or ''} {server}")
        coverage = len(terms.intersection(map(_stem, words)))
        if terms and not coverage and name != query:
            suggestions.append((words, tool, server))
            continue
        # A domain tool outranks a DNS tool with a domain parameter.
        name_hits = len(terms.intersection(map(_stem, names)))
        param_hits = len(terms.intersection(map(_stem, params)))
        rank = (name != query, -coverage, -name_hits, -param_hits, name)
        matches.append((rank, tool, server))

    matches.sort(key=lambda row: row[0])
    results = [(tool, server) for _, tool, server in matches]
    if not results and suggestions:
        # Only the already filtered candidates can contribute suggestions.
        grams = _trigrams(query)
        suggestions.sort(key=lambda row: (-_similarity(grams, row[0]), row[1].name))
        results = [(tool, server) for _, tool, server in suggestions[:PAGE_SIZE]]
    end = search.offset + PAGE_SIZE
    page = {
        "tools": [
            {
                "name": tool.name,
                "server": server,
                "description": tool.description or "",
                "inputSchema": tool.parameters,
            }
            for tool, server in results[search.offset : end]
        ],
        "next_offset": end if end < len(results) else None,
    }
    return ToolResult(content=json.dumps(page), structured_content=page)
