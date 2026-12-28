"""Replay synthetic MCP tasks using FastMCP's in-memory client. See docs/mcp-presentation-benchmark.md."""

import argparse
import asyncio
import json
import math
import os
import platform
import statistics
import time
from dataclasses import dataclass, field
from importlib.metadata import version
from typing import Any, Callable

os.environ["PRELOOP_DISABLE_TELEMETRY"] = "true"

from fastmcp import Client, FastMCP
from fastmcp.tools import Tool, ToolResult

from preloop.services.mcp_discovery import (
    CallTool,
    SearchTools,
    discovery_tools,
    search_tools,
)

MODES = ("native", "deferred", "discovery")
TASKS = {
    "lookup": ("Get the title of issue 7.", "Issue 7", 1),
    "join": ("List critical issue IDs without linked PRs.", [3, 6, 9, 12], 15),
    "filter": ("List failing build IDs.", [0, 100, 200, 300, 400], 1),
    "batch": ("Close issues 1 through 3 with approval.", [1, 2, 3], 3),
}


@dataclass
class Fixture:
    """One synthetic upstream catalogue with an independent approval decision."""

    calls: list[str] = field(default_factory=list)
    closed: list[int] = field(default_factory=list)
    approved: bool = False

    def server(self) -> FastMCP:
        server = FastMCP("fixture")

        @server.tool
        async def get_issue(issue: int) -> dict[str, Any]:
            """Look up one issue."""
            self.calls.append("get_issue")
            return {"id": issue, "title": f"Issue {issue}"}

        @server.tool
        async def critical_issues(page: int) -> dict[str, Any]:
            """List critical issues starting at page 1."""
            self.calls.append("critical_issues")
            return {
                "items": list(range(page * 4 - 3, page * 4 + 1)),
                "next": page + 1 if page < 3 else None,
            }

        @server.tool
        async def linked_prs(issue: int) -> dict[str, Any]:
            """List pull requests linked to an issue."""
            self.calls.append("linked_prs")
            return {"items": [issue + 20] if issue % 3 else []}

        @server.tool
        async def list_builds() -> dict[str, Any]:
            """List all build reports."""
            self.calls.append("list_builds")
            return {
                "items": [
                    {
                        "id": i,
                        "failed": i % 100 == 0,
                        "details": f"Report for build {i}",
                    }
                    for i in range(500)
                ]
            }

        @server.tool
        async def close_issue(issue: int) -> dict[str, Any]:
            """Close an issue after external approval."""
            if not self.approved:
                return {"pending": True}
            self.approved = False
            self.calls.append("close_issue")
            self.closed.append(issue)
            return {"closed": issue}

        return server


async def discovery(native: FastMCP) -> FastMCP:
    """Use production wrapper schemas, validation and ranking over the fixture."""
    server = FastMCP("discovery")
    tools = list(await native.list_tools())

    class Wrapper(Tool):
        async def run(self, arguments: dict[str, Any]) -> ToolResult:
            if self.name == "search_tools":
                return search_tools(
                    SearchTools.model_validate(arguments), tools, {}, "fixture"
                )
            call = CallTool.model_validate(arguments)
            return await native.call_tool(call.name, call.arguments)

    for tool in discovery_tools():
        server.add_tool(
            Wrapper(
                name=tool.name, description=tool.description, parameters=tool.parameters
            )
        )
    return server


@dataclass
class Replay:
    """One prompt plus one request and response per scripted tool turn."""

    client: Client[Any]
    mode: str
    task: str
    catalog: list[dict[str, Any]] = field(default_factory=list)
    history: list[tuple[Any, Any]] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)

    async def invoke(self, name: str, /, **args: Any) -> dict[str, Any]:
        result = await self.client.call_tool(
            name, args, raise_on_error=self.task != "batch" or self.mode != "code"
        )
        if result.structured_content is None:
            raise ValueError(f"No structured answer for {name}")
        self.history.append(
            ({"name": name, "arguments": args}, result.structured_content)
        )
        return result.structured_content

    async def call(self, name: str, **args: Any) -> dict[str, Any]:
        if name not in self.seen:
            if self.mode == "discovery":
                matches = (await self.invoke("search_tools", query=name))["tools"]
            else:
                matches = [tool for tool in self.catalog if tool["name"] == name]
                if self.mode == "deferred":
                    self.history.append(({"client_search": name}, matches))
            if not matches or matches[0]["name"] != name:
                raise ValueError(f"Missing tool {name}")
            self.seen.add(name)
        if self.mode == "discovery":
            return await self.invoke("call_tool", name=name, arguments=args)
        return await self.invoke(name, **args)

    async def source(self, **args: Any) -> str:
        from scripts.perf.mcp_code_fixture import SCRIPTS

        source = SCRIPTS[self.task]
        page = await self.invoke("search", **args)
        for tool in page["tools"]:
            if tool["name"] == "close_issue":
                raise ValueError("Write visible to read-only worker")
            source = source.replace("'" + tool["name"] + "'", json.dumps(tool["id"]))
        return source

    async def code(self) -> Any:
        envelope = await self.invoke("execute", source=await self.source(query=""))
        if self.task == "batch":
            return envelope.get("error")
        return envelope["result"]

    async def run(self, fixture: Fixture) -> Any:
        self.catalog = [
            {
                "name": t.name,
                "description": t.description,
                "inputSchema": t.input_schema,
            }
            for t in await self.client.list_tools()
        ]
        if self.mode == "code":
            return await self.code()
        if self.task == "lookup":
            return (await self.call("get_issue", issue=7))["title"]
        if self.task == "filter":
            rows = (await self.call("list_builds"))["items"]
            return [row["id"] for row in rows if row["failed"]]
        answer = []
        if self.task == "join":
            page = 1
            while page:
                issues = await self.call("critical_issues", page=page)
                for issue in issues["items"]:
                    if not (await self.call("linked_prs", issue=issue))["items"]:
                        answer.append(issue)
                page = issues["next"]
            return answer
        for issue in range(1, 4):
            pending = await self.call("close_issue", issue=issue)
            if pending != {"pending": True} or fixture.closed != answer:
                raise ValueError("Unexpected write before approval")
            fixture.approved = True
            answer.append((await self.call("close_issue", issue=issue))["closed"])
        return answer

    def tokens(self, count: Callable[[str], int], answer: Any) -> tuple[int, int]:
        """Count each JSON message once per appearance in a full-history replay."""

        def size(value: Any) -> int:
            return count(json.dumps(value, separators=(",", ":"), sort_keys=True))

        catalog = size(
            {"client_search": "Find a tool by exact name"}
            if self.mode == "deferred"
            else self.catalog
        )
        context = catalog + size(TASKS[self.task][0])
        total = 0
        for request, response in self.history:
            output = size(request)
            total += context + output
            context += output + size(response)
        return catalog, total + context + size(answer)


async def measure(
    mode: str, task: str, runs: int, count: Callable[[str], int]
) -> dict[str, Any]:
    """Time list and calls on a warm connection. Exclude tokenizer work."""
    fixture = Fixture()
    native = fixture.server()
    server = await discovery(native) if mode == "discovery" else native
    if mode == "code":
        from scripts.perf.mcp_code_fixture import code_server

        server = await code_server(native, fixture.calls)
    timings = []
    tokens = []
    failures = 0
    _, expected, calls = TASKS[task]
    denied = mode == "code" and task == "batch"
    if denied:
        expected, calls = "denied", 0
    async with Client(server) as client:
        for i in range(runs + 1):
            fixture.calls.clear()
            fixture.closed.clear()
            fixture.approved = False
            replay = Replay(client, mode, task)
            start = time.perf_counter()
            answer = await replay.run(fixture)
            elapsed = (time.perf_counter() - start) * 1000
            if i:
                timings.append(elapsed)
                if mode == "code" or not tokens:
                    catalog, total = replay.tokens(count, answer)
                    tokens.append(total)
                if (
                    answer != expected
                    or len(fixture.calls) != calls
                    or fixture.closed
                    != (expected if task == "batch" and not denied else [])
                ):
                    failures += 1
    return {
        "mode": mode,
        "task": task,
        "runs": runs,
        "failures": failures,
        "accuracy": 1 - failures / runs,
        "upstream": len(fixture.calls),
        "turns": len(replay.history) + 1,
        "catalog_tokens": catalog,
        "replay_tokens": statistics.median(tokens),
        "model_tokens": None,
        "model_cost_usd": None,
        "p50_ms": round(statistics.median(timings), 2),
        "p95_ms": round(sorted(timings)[math.ceil(0.95 * runs) - 1], 2),
    }


async def search_delta(count: Callable[[str], int]) -> None:
    """Compare only search, holding the execution request and response fixed."""
    from scripts.perf.mcp_code_fixture import SCRIPTS, code_server

    fixture = Fixture()
    server = await code_server(fixture.server(), fixture.calls)
    async with Client(server) as client:
        for task, query, limit in (
            ("lookup", "get_issue", 1),
            ("join", "critical linked", 2),
            ("filter", "list_builds", 1),
        ):
            totals = []
            sources = []
            for args in ({"query": ""}, {"query": query, "limit": limit}):
                replay = Replay(client, "code", task)
                sources.append(await replay.source(**args))
                # An identical execution response and answer cancel in the delta.
                replay.history.append(({"source": sources[-1]}, None))
                totals.append(replay.tokens(count, None)[1])
            if sources[0] != sources[1] or sources[0] == SCRIPTS[task]:
                raise ValueError("Targeted search changed the script")
            print(
                json.dumps(
                    {"task": task, "targeted_minus_browse": totals[1] - totals[0]}
                )
            )


async def main() -> None:
    import tiktoken

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=30)
    experiment = parser.add_mutually_exclusive_group()
    experiment.add_argument("--code-only", action="store_true")
    experiment.add_argument("--search-delta", action="store_true")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    encoding = tiktoken.get_encoding("o200k_base")
    print(
        json.dumps(
            {
                "python": platform.python_version(),
                "encoding": encoding.name,
                **{pkg: version(pkg) for pkg in ("fastmcp", "mcp", "tiktoken")},
            }
        )
    )
    if args.search_delta:
        await search_delta(lambda s: len(encoding.encode(s)))
        return
    failed = False
    for task in TASKS:
        for mode in ("code",) if args.code_only else MODES:
            row = await measure(
                mode, task, args.runs, lambda s: len(encoding.encode(s))
            )
            print(json.dumps(row), flush=True)
            failed |= bool(row["failures"])
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
