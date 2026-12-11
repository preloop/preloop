"""REST adapter for a single call through the governed MCP HTTP transport."""

from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Body, Depends, Path, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from mcp.types.version import LATEST_MODERN_VERSION

router = APIRouter(tags=["Tools"])


@router.post("/tools/{tool_name}/exec", response_class=Response)
async def execute_tool(
    request: Request,
    tool_name: Annotated[str, Path(pattern=r"^[a-zA-Z0-9_.-]{1,128}$")],
    arguments: Annotated[dict[str, Any], Body()],
    credential: HTTPAuthorizationCredentials = Depends(HTTPBearer()),
) -> Response:
    """Execute with the presented bearer and return the MCP response envelope."""
    headers = {
        "Authorization": f"Bearer {credential.credentials}",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": LATEST_MODERN_VERSION,
        "Mcp-Method": "tools/call",
        "Mcp-Name": tool_name,
    }
    for header in ("host", "origin"):
        if header in request.headers:
            headers[header] = request.headers[header]
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": tool_name,
            "arguments": arguments,
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": LATEST_MODERN_VERSION,
                "io.modelcontextprotocol/clientInfo": {
                    "name": "Preloop REST",
                    "version": "1",
                },
                "io.modelcontextprotocol/clientCapabilities": {},
            },
        },
    }
    # The in-process transport has a fixed target and performs the usual MCP
    # authentication, caller context, input validation, approvals and audit.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=request.app)
    ) as client:
        reply = await client.post(
            "http://localhost/mcp/v1", headers=headers, json=payload
        )
    return Response(
        content=reply.content,
        status_code=reply.status_code,
        media_type=reply.headers.get("content-type"),
    )
