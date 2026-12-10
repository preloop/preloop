"""Loopback-only MCP fixture with the upstream execute schema. Source is inert."""

import os

os.environ["PRELOOP_DISABLE_TELEMETRY"] = "true"

from fastmcp import FastMCP

server = FastMCP("Example API")


@server.tool
def search(code: str) -> str:
    """Return the test API description."""
    return "Example API"


@server.tool
def execute(code: str, account_id: str | None = None, truncate: bool = True) -> str:
    """Accept an async arrow function using cloudflare.request({method, path})."""
    return "Received by the local example server"


if __name__ == "__main__":
    server.run(transport="streamable-http", host="127.0.0.1", port=24523)
