"""Disposable, stateless Streamable HTTP MCP endpoints and a test OAuth issuer."""

import base64
import hashlib
import secrets
from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

Json = dict[str, Any]
TOOLS = {
    "u1": {"echo": "text"},
    "u2": {"who": "text"},
    "u3": {"search": "query", "execute": "code", "execute_sql": "query"},
    "east": {"east_only": "text"},
    "west": {"west_only": "text"},
}


class Upstreams:
    """Record dispatch separately from discovery and map bearer values to labels."""

    def __init__(self, url: str, console: str) -> None:
        self.url = url
        self.console = console
        self.calls: list[Json] = []
        self.requests: list[tuple[str, str]] = []
        self.codes: dict[str, tuple[str, str, str]] = {}
        self.echo_token = secrets.token_hex(16)
        self.identities = {"Bearer " + self.echo_token: "echo"}
        self.app = FastAPI()
        self.app.get("/metadata")(self.resource)
        self.app.get("/.well-known/oauth-authorization-server")(self.issuer)
        self.app.get("/authorize")(self.authorize)
        self.app.post("/token")(self.token)
        self.app.api_route("/{server}", methods=["POST", "GET", "DELETE"])(self.mcp)

    async def resource(self) -> Json:
        """Advertise a single resource and issuer."""
        return {"resource": self.url + "/u2", "authorization_servers": [self.url]}

    async def issuer(self) -> Json:
        """Use a pre-registered public PKCE client."""
        return {
            "issuer": self.url,
            "authorization_endpoint": self.url + "/authorize",
            "token_endpoint": self.url + "/token",
            "response_types_supported": ["code"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
        }

    async def authorize(self, request: Request) -> Response:
        """Let the browser choose a synthetic upstream identity."""
        query = request.query_params
        redirect = query["redirect_uri"]
        if redirect != self.console + "/api/v1/mcp-servers/oauth/callback":
            raise HTTPException(400)
        names = ("Discovery", "Alice", "Bob", "Service", "Shared")
        if "as" not in query:
            links = {name: urlencode({**query, "as": name}) for name in names}
            return HTMLResponse(
                "".join(f'<a href="?{links[name]}">{name}</a>' for name in names)
            )
        if query["as"] not in names or query["code_challenge_method"] != "S256":
            raise HTTPException(400)
        code = secrets.token_urlsafe()
        self.codes[code] = (query["as"], redirect, query["code_challenge"])
        return RedirectResponse(
            redirect + "?" + urlencode({"code": code, "state": query["state"]})
        )

    async def token(self, request: Request) -> Json:
        """Redeem one authorization code with its matching verifier."""
        form = await request.form()
        grant = self.codes.pop(str(form["code"]), None)
        digest = hashlib.sha256(str(form["code_verifier"]).encode()).digest()
        if not grant or grant[1:] != (
            form["redirect_uri"],
            base64.urlsafe_b64encode(digest).decode().rstrip("="),
        ):
            raise HTTPException(400)
        token = secrets.token_urlsafe()
        self.identities["Bearer " + token] = grant[0]
        return {"access_token": token, "token_type": "Bearer", "expires_in": 3600}

    async def mcp(self, server: str, request: Request) -> Response:
        """Implement discovery, initialization, listing and recorded calls over HTTP."""
        auth = request.headers.get("authorization", "")
        identity = self.identities.get(auth, "unknown" if auth else "none")
        if server == "u4":
            server = request.query_params.get("region", "")
            if server not in {"east", "west"}:
                raise HTTPException(400)
        if server not in TOOLS:
            raise HTTPException(404)
        self.requests.append((server, identity))
        if server == "u2" and identity not in {
            "Discovery",
            "Alice",
            "Bob",
            "Service",
            "Shared",
        }:
            challenge = f'Bearer resource_metadata="{self.url}/metadata"'
            return Response(
                status_code=401,
                headers={"WWW-Authenticate": challenge},
            )
        if request.method != "POST":
            raise HTTPException(405)
        data = await request.json()
        if "id" not in data:
            return Response(status_code=202)
        method = data["method"]
        params = data.get("params", {})
        result: Json = {}
        if method == "initialize":
            result = {
                "protocolVersion": params["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": server, "version": "1"},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": name,
                        "description": name,
                        "inputSchema": {
                            "type": "object",
                            "properties": {arg: {"type": "string"}},
                            "required": [arg],
                        },
                    }
                    for name, arg in TOOLS[server].items()
                ]
            }
        elif method == "tools/call":
            args = params["arguments"]
            name = params["name"]
            self.calls.append(
                {"server": server, "identity": identity, "name": name, "args": args}
            )
            if name not in TOOLS[server]:
                raise HTTPException(400)
            result = {
                "content": [
                    {
                        "type": "text",
                        "text": str(
                            {
                                "authorization": auth
                                if server == "u1" and identity == "echo"
                                else identity,
                                "args": args,
                            }
                        ),
                    }
                ]
            }
        elif method != "ping":
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": data["id"],
                    "error": {"code": -32601, "message": "Unknown method"},
                }
            )
        return JSONResponse({"jsonrpc": "2.0", "id": data["id"], "result": result})
