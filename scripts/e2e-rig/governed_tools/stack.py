"""Public clients for the governed tool journeys."""

import asyncio
import json
import os
import secrets
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from playwright.async_api import Page

from journey_requirements import missing_feature
from upstreams import Json, Upstreams

URL = os.getenv("JOURNEY_URL", "http://127.0.0.1:5173").rstrip("/")
API = os.getenv("JOURNEY_API", URL).rstrip("/")
FAKE = os.getenv("JOURNEY_FAKE", "http://127.0.0.1:19371").rstrip("/")


@dataclass
class Member:
    """Independent interactive session and personal MCP credential."""

    id: str
    account: str
    session: str = field(repr=False)
    key_id: str
    key: str = field(repr=False)


class Stack:
    """One new account per test, including separate owner and caller sessions."""

    def __init__(self, http: httpx.AsyncClient, page: Page, fake: Upstreams) -> None:
        self.http = http
        self.page = page
        self.fake = fake
        self.tasks: list[asyncio.Task[str]] = []
        self.owner: Member
        self.servers: dict[str, str] = {}

    async def api(
        self,
        path: str,
        data: Json | None = None,
        *,
        method: str = "",
        token: str | None = None,
        expected: tuple[int, ...] = (200, 201, 204),
    ) -> Any:
        """Fail on unexpected HTTP responses without exposing request credentials."""
        verb = method or ("GET" if data is None else "POST")
        bearer = self.owner.session if token is None else token
        response = await self.http.request(
            verb,
            "/api/v1/" + path,
            json=data,
            headers={"Authorization": "Bearer " + bearer} if bearer else {},
        )
        if response.status_code not in expected:
            raise AssertionError(f"{verb} {path} returned {response.status_code}")
        return response.json() if response.content else None

    async def member(self, *, register: bool = False) -> Member:
        """Register a fresh account or add a member through the users API."""
        name = "journey" + secrets.token_hex(6)
        login = {"username": name, "password": "Aa1!" + secrets.token_urlsafe(18)}
        await self.api(
            "auth/register" if register else "users",
            dict(login, email=name + "@example.com"),
            token="" if register else None,
        )
        session = (await self.api("auth/token/json", login, token=""))["access_token"]
        user = await self.api("auth/users/me", token=session)
        key = await self.api(
            "auth/api-keys", {"name": name, "purpose": "mcp_client"}, token=session
        )
        return Member(user["id"], user["account_id"], session, key["id"], key["key"])

    async def require(self, path: str) -> None:
        """Skip only a missing feature route, never an authorization failure."""
        response = await self.http.get(
            "/api/v1/" + path, headers={"Authorization": "Bearer " + self.owner.session}
        )
        if response.status_code in (404, 405):
            missing_feature(f"This build lacks GET /api/v1/{path}")
        response.raise_for_status()

    async def require_editor(self) -> None:
        """Check the catalog API field shipped with long arguments and URL variants."""
        catalog = await self.api("mcp-servers/catalog")
        if catalog and "endpoint_options" not in catalog[0]:
            missing_feature("This build lacks the MCP catalog endpoint_options field")
        assert catalog

    async def add(self, server: str, *, prefix: str = "") -> str:
        """Connect a server by URL, with explicit rescan after OAuth discovery."""
        path = "u4?region=" + server if server in ("east", "west") else server
        data: Json = {
            "name": server,
            "url": FAKE + "/" + path,
            "tool_prefix": prefix or None,
        }
        if server == "u1":
            data.update(auth_type="bearer", auth_config={"token": self.fake.echo_token})
        if server == "u2":
            await self.require("upstream-connections")
            data.update(
                auth_type="oauth",
                connection_mode="per_member",
                auth_config={"client_id": "test-client"},
            )
        result = await self.api("mcp-servers", data)
        sid = self.servers[server] = str(result["id"])
        assert result["status"] != "error", f"{server} connection failed"
        if server == "u2":
            await self.sign_in(self.owner, "Discovery", "mcp-servers/" + sid + "/oauth")
        await self.api(f"mcp-servers/{sid}/scan", {})
        return sid

    async def sign_in(
        self,
        user: Member,
        identity: str,
        path: str = "",
        action: str = "authorize-token",
    ) -> None:
        """Follow real browser redirects and redeem a browser-bound OAuth code."""
        sid = self.servers["u2"]
        path = path or "upstream-connections/" + sid
        ticket = await self.api(f"{path}/{action}", {}, token=user.session)
        await self.page.goto(
            URL
            + f"/api/v1/mcp-servers/{sid}/oauth/authorize?code="
            + ticket["authorize_token"]
        )
        await self.page.get_by_role("link", name=identity, exact=True).click()
        await self.page.wait_for_url("**/console/tools**")
        assert (
            "result=connected" in self.page.url or "setup_mcp=success" in self.page.url
        )

    def client(self, key: str = "", endpoint: str = "") -> Client:
        """Construct a new authenticated Streamable HTTP session."""
        transport = StreamableHttpTransport(
            API + "/mcp/v1" + endpoint,
            headers={"Authorization": "Bearer " + (key or self.owner.key)},
        )
        return Client(transport, timeout=100)

    async def names(self, key: str = "", endpoint: str = "") -> set[str]:
        """Fetch the caller's effective catalogue."""
        async with self.client(key, endpoint) as client:
            return {tool.name for tool in await client.list_tools()}

    async def call(
        self, name: str, args: Json, key: str = "", endpoint: str = ""
    ) -> str:
        """Use the SDK and retain tool errors for negative assertions."""
        async with self.client(key, endpoint) as client:
            result = await client.call_tool(name, args, raise_on_error=False)
            return " ".join(getattr(c, "text", "") for c in result.content)

    async def rule(
        self,
        server: str = "u1",
        name: str = "echo",
        *,
        workflow: Json | None = None,
        code: bool = False,
        expression: str | None = None,
    ) -> str:
        """Attach an approval rule to the server's stable tool identity."""
        flow = await self.api(
            "approval-workflows",
            {
                "name": "Review",
                "approval_type": "standard",
                "approver_user_ids": [self.owner.id],
                "is_default": True,
                **(workflow or {}),
            },
        )
        config = await self.api(
            "tool-configurations",
            {
                "account_id": self.owner.account,
                "tool_name": name,
                "tool_source": "mcp",
                "mcp_server_id": self.servers[server],
                "custom_config": {"code_inspection": "fetch"} if code else {},
            },
        )
        path = f"tool-configurations/{config['id']}/access-rules"
        await self.api(
            path,
            {
                "action": "require_approval",
                "approval_workflow_id": flow["id"],
                "condition_expression": "code.writes" if code else expression,
            },
        )
        return path

    async def audit(
        self,
        name: str,
        status: str,
        *,
        args: Json | None = None,
        reason: str = "",
        action: str = "tool_call",
    ) -> Json:
        """Wait for the asynchronous audit writer, matching this exact operation."""
        for _ in range(40):
            rows: list[Json] = (await self.api("audit-logs?limit=100"))["logs"]
            for row in rows:
                d = row["details"] or {}
                if (
                    row["action"] == action
                    and row["resource_id"] == name
                    and row["status"] == status
                    and (
                        not args
                        or all(
                            d.get("tool_args", {}).get(k) == v for k, v in args.items()
                        )
                    )
                    and reason in json.dumps(d)
                ):
                    return row
            await asyncio.sleep(0.2)
        raise AssertionError(f"Missing {name} {status} {reason} audit record")

    async def allowed(
        self, server: str, name: str, args: Json, identity: str, key: str = ""
    ) -> Json:
        """Require one exact upstream dispatch and its successful audit record."""
        start = len(self.fake.calls)
        async with self.client(key) as client:
            await client.call_tool(name, args)
        assert self.fake.calls[start:] == [
            dict(server=server, name=name, identity=identity, args=args)
        ]
        return await self.audit(name, "executed", args=args)

    async def held(
        self, name: str, args: Json, key: str = "", *, endpoint: str = ""
    ) -> tuple[str, asyncio.Task[str]]:
        """Keep blocking MCP calls live while checking the actual approval queue."""
        start = len(self.fake.calls)
        task = asyncio.create_task(self.call(name, args, key, endpoint))
        self.tasks.append(task)
        for _ in range(60):
            for row in await self.api("approval-requests"):
                if (
                    row["status"] == "pending"
                    and row["tool_name"] == name
                    and row["tool_args"].items() >= args.items()
                ):
                    assert len(self.fake.calls) == start
                    return row["id"], task
            if task.done():
                await task
            await asyncio.sleep(0.2)
        raise AssertionError(f"No pending approval for {name}")

    async def decide(self, request: str, approve: bool) -> None:
        """Decide through the console and check persisted status."""
        await self.page.goto(URL + "/console/approval/" + request)
        await self.page.locator(
            "sl-button.approve" if approve else "sl-button.deny"
        ).click()
        if not approve:
            await self.page.get_by_role("button", name="Deny", exact=True).last.click()
        for _ in range(40):
            record = await self.api("approval-requests/" + request)
            if record["status"] == ("approved" if approve else "declined"):
                return
            await asyncio.sleep(0.25)
        raise AssertionError("Console decision did not persist")
