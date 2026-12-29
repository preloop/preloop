"""Small MCP surface for searching a caller's already filtered tool list."""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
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


def discovery_tools(note: str | None = None) -> list[Tool]:
    """Describe the two protocol operations without registering shared tools.

    Args:
        note: The account's connection note. ``search_tools`` repeats it for
            clients that ignore server instructions: here the tool names that
            would hint at a service are hidden until the agent searches.

    Returns:
        Tools built for this one listing.
    """
    search = SearchTools.__doc__ or ""
    if note:
        search = f"{search.rstrip()}\n\nNote from this account:\n{note}"
    return [
        Tool(name=name, description=text, parameters=model.model_json_schema())
        for name, model, text in (
            ("search_tools", SearchTools, search),
            ("call_tool", CallTool, CallTool.__doc__),
        )
    ]


def _words(text: str) -> set[str]:
    """Split identifiers and prose into case-insensitive search terms."""
    split = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    return set(re.findall(r"[^\W_]+", split.casefold()))


@lru_cache(maxsize=16_384)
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


@lru_cache(maxsize=16_384)
def _trigrams(word: str) -> frozenset[str]:
    """Include word boundaries so short identifiers also have a fingerprint."""
    padded = f" {word} "
    return frozenset(padded[i : i + 3] for i in range(len(word)))


def _similarity(query: frozenset[str], word: str) -> float:
    """Score one word by shared character trigrams."""
    grams = _trigrams(word)
    return len(query & grams) / len(query | grams)


@dataclass(frozen=True, slots=True)
class SearchTerms:
    """What a tool contributes to a search, independent of query and caller."""

    words: frozenset[str]
    stems: frozenset[str]
    name_stems: frozenset[str]
    param_stems: frozenset[str]


def index_tool(tool: Tool) -> SearchTerms:
    """Split one tool's name, parameters and description into search terms."""
    names = _words(tool.name)
    properties = tool.parameters.get("properties")
    params = _words(" ".join(properties)) if isinstance(properties, dict) else set()
    words = names | params | _words(tool.description or "")
    return SearchTerms(
        words=frozenset(words),
        stems=frozenset(map(_stem, words)),
        name_stems=frozenset(map(_stem, names)),
        param_stems=frozenset(map(_stem, params)),
    )


def _terms_of(tool: Tool) -> SearchTerms:
    """Reuse the terms a shared tool already carries."""
    known = getattr(tool, "search_terms", None)
    return known() if callable(known) else index_tool(tool)


def server_hint(server: str | None, visible: Iterable[str]) -> dict[str, Any]:
    """Suggest upstream names only from the caller's final tool list."""
    if server is None:
        return {}
    names = set(visible)
    if any(name.casefold() == server.casefold() for name in names):
        return {}
    return {
        "hint": (
            "No visible server matches this filter. Omit server and search again "
            "or use an available server name. Client aliases can differ."
        ),
        "available_servers": sorted(names),
    }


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
    results = rank_tools(search, tools, servers, builtin_server)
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
        **server_hint(
            search.server, (servers.get(tool.name, builtin_server) for tool in tools)
        ),
    }
    return ToolResult(content=json.dumps(page), structured_content=page)


def rank_tools(
    search: SearchTools,
    tools: list[Tool],
    servers: dict[str, str],
    builtin_server: str,
    *,
    suggest: bool = True,
) -> list[tuple[Tool, str]]:
    """Rank the supplied visible tools before applying presentation-specific paging."""
    query = search.query.strip().casefold()
    terms = {_stem(word) for word in _words(search.query)}
    matches = []
    suggestions = []
    server_words: dict[str, tuple[set[str], set[str]]] = {}
    for tool in tools:
        server = servers.get(tool.name, builtin_server)
        if search.server is not None and server.casefold() != search.server.casefold():
            continue
        name = tool.name.casefold()
        found = _terms_of(tool)
        if server not in server_words:
            words = _words(server)
            server_words[server] = (words, {_stem(word) for word in words})
        words, stems = server_words[server]
        coverage = sum(term in found.stems or term in stems for term in terms)
        if terms and not coverage and name != query:
            if suggest:
                suggestions.append((found.words | words, tool, server))
            continue
        # A domain tool outranks a DNS tool with a domain parameter.
        name_hits = len(terms & found.name_stems)
        param_hits = len(terms & found.param_stems)
        rank = (name != query, -coverage, -name_hits, -param_hits, name)
        matches.append((rank, tool, server))

    matches.sort(key=lambda row: row[0])
    results = [(tool, server) for _, tool, server in matches]
    if not results and suggestions:
        # Only the already filtered candidates can contribute suggestions.
        grams = _trigrams(query)
        scores = {
            word: _similarity(grams, word)
            for word in frozenset().union(*(row[0] for row in suggestions))
        }
        suggestions.sort(
            key=lambda row: (
                -max((scores[word] for word in row[0]), default=0.0),
                row[1].name,
            )
        )
        results = [(tool, server) for _, tool, server in suggestions[:PAGE_SIZE]]
    return results
