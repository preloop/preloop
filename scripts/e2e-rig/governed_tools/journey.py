"""Opt-in acceptance tests. Run serially against a disposable test instance."""

import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import ssl
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
import pytest_asyncio
import uvicorn
from mcp.shared.exceptions import MCPError
from playwright.async_api import async_playwright

from stack import API, FAKE, URL, Stack
from upstreams import Upstreams

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def stack(request: pytest.FixtureRequest) -> AsyncIterator[Stack]:
    """Start the fakes and retain only synthetic evidence outside the checkout."""
    assert os.environ.get("PRELOOP_DISABLE_TELEMETRY") == "true"
    evidence = Path(os.environ["JOURNEY_EVIDENCE"]).resolve()
    assert not evidence.is_relative_to(Path(__file__).resolve().parents[3])
    evidence.mkdir(parents=True, exist_ok=True)
    fake = Upstreams(FAKE, URL)
    server = uvicorn.Server(
        uvicorn.Config(
            fake.app,
            host=os.getenv("JOURNEY_BIND", "127.0.0.1"),
            port=int(os.getenv("JOURNEY_PORT", urlsplit(FAKE).port or 19371)),
            log_level="error",
            access_log=False,
        )
    )
    running = asyncio.create_task(server.serve())
    try:
        while not server.started:
            if running.done():
                await running
                raise RuntimeError("Fake failed to start")
            await asyncio.sleep(0.05)
        async with (
            httpx.AsyncClient(base_url=API, timeout=40) as http,
            async_playwright() as pw,
        ):
            browser = await pw.chromium.launch()
            page = await browser.new_page(color_scheme="dark")
            page.set_default_timeout(15000)
            s = Stack(http, page, fake)
            s.owner = await s.member(register=True)
            await page.context.add_init_script(
                f"if(location.origin === {json.dumps(URL)}) "
                f"localStorage.setItem('accessToken',{json.dumps(s.owner.session)})"
            )
            try:
                yield s
            finally:
                for task in s.tasks:
                    task.cancel()
                await asyncio.gather(*s.tasks, return_exceptions=True)
                name = request.node.name
                rows = (await s.api("audit-logs?limit=100"))["logs"]
                events = [
                    {
                        "id": r["id"],
                        "action": r["action"],
                        "resource": r["resource_id"],
                        "status": r["status"],
                        "details": {
                            k: v
                            for k, v in (r["details"] or {}).items()
                            if k
                            in {
                                "tool_name",
                                "tool_args",
                                "policy_decision",
                                "error_code",
                                "error_reason",
                                "rule_matched",
                                "reason_code",
                                "tool_set",
                                "tool_set_rule",
                                "upstream_identity",
                                "api_key_id",
                            }
                        },
                    }
                    for r in rows
                    if r["action"] in {"tool_call", "policy_decision"}
                    or "approval" in r["action"]
                ]
                (evidence / (name + ".json")).write_text(
                    json.dumps(
                        {
                            "calls": fake.calls,
                            "requests": fake.requests,
                            "audit": events,
                        },
                        indent=2,
                    )
                )
                if "/console/" not in page.url:
                    await page.goto(URL + "/console/tools")
                    await page.wait_for_load_state("domcontentloaded")
                    await asyncio.sleep(1)
                await page.screenshot(path=evidence / (name + ".png"))
                await browser.close()
    finally:
        server.should_exit = True
        await running


async def test_01_default(stack: Stack) -> None:
    """A newly connected server lists and runs tools by default."""
    await stack.add("u1")
    assert "echo" in await stack.names()
    await stack.allowed("u1", "echo", {"text": "default"}, "echo")


async def test_02_decisions(stack: Stack) -> None:
    """Approve once and decline once in the console."""
    await stack.add("u1")
    await stack.rule()
    for approve in (True, False):
        args = {"text": "approved" if approve else "declined"}
        rid, task = await stack.held("echo", args)
        await stack.decide(rid, approve)
        await task
        await stack.audit("echo", "executed" if approve else "declined", args=args)
        assert stack.fake.calls == [
            dict(server="u1", identity="echo", name="echo", args={"text": "approved"})
        ]


async def test_03_rename(stack: Stack) -> None:
    """A renamed prefix must retain the original server rule."""
    sid = await stack.add("u1")
    await stack.rule()
    await stack.api("mcp-servers/" + sid, {"tool_prefix": "new"}, method="PUT")
    assert "new_echo" in await stack.names()
    rid, task = await stack.held("new_echo", {"text": "rename"})
    await stack.decide(rid, False)
    await task
    await stack.audit("new_echo", "declined")
    assert not stack.fake.calls


async def test_04_long_argument(stack: Stack) -> None:
    """Replace the catch-all with a prefix rule created from an actual past call."""
    await stack.add("u1")
    await stack.require_editor()
    path = await stack.rule()
    original = (await stack.api(path))[0]
    prefix = "report-"
    text = prefix + "x" * (5000 - len(prefix))
    rid, task = await stack.held("echo", {"text": text})
    await stack.decide(rid, False)
    await task
    await stack.page.goto(
        URL + "/console/rule-editor?from_approval=" + rid + "&step=when"
    )
    editor = stack.page.locator("tool-rule-page")
    await editor.get_by_label("Match text", exact=True).check()
    await editor.locator(".argument select").select_option("startsWith")
    await editor.get_by_label("Text to match").fill(prefix)
    for label in ("Continue", "Ask", "Check rule", "Save rule"):
        await editor.get_by_role("button", name=label, exact=True).click()
    await editor.wait_for(state="hidden")
    saved = [r for r in await stack.api(path) if r["id"] != original["id"]]
    assert len(saved) == 1 and "startsWith" in saved[0]["condition_expression"]
    await stack.api("access-rules/" + original["id"], method="DELETE")
    await stack.allowed("u1", "echo", {"text": "other"}, "echo")
    args = {"text": prefix + "different"}
    rid, task = await stack.held("echo", args)
    assert (await stack.api("approval-requests/" + rid))["rule_context"][
        "rule_id"
    ] == saved[0]["id"]
    await stack.decide(rid, False)
    await task
    await stack.audit("echo", "declined", args=args)
    assert len(stack.fake.calls) == 1


async def test_05_code(stack: Stack) -> None:
    """Verify the fetch profile and the code.writes preset including uncertainty."""
    await stack.add("u3")
    assert {"execute", "search"} <= await stack.names()
    await stack.rule("u3", "execute", code=True)
    for code, write in [
        ('async () => fetch("/items", {method:"GET"})', False),
        ('async () => fetch("/items", {method:"POST"})', True),
        (
            'async () => { const result = await fetch("/items"); '
            "return result.map(x => x.name); }",
            False,
        ),
        (
            'async () => { const r = await fetch("/items"); '
            "return r.result.map(a => Boolean(a.id)); }",
            False,
        ),
        (
            'async () => { const r = await fetch("/items"); const Boolean = fetch; '
            'return r.result.map(a => Boolean(a.id, {method:"POST"})); }',
            True,
        ),
        ('async () => fetch("/items", {method: atob("UE9TVA==")})', True),
    ]:
        args = {"code": code}
        if write:
            rid, task = await stack.held("execute", args)
            await stack.decide(rid, False)
            await task
            await stack.audit("execute", "declined", args=args)
        else:
            await stack.allowed("u3", "execute", args, "none")
    assert len(stack.fake.calls) == 3


async def test_inspected_set_ceiling(stack: Stack) -> None:
    """Reject writes and uncertain code without an approval, even under a rule."""
    sid = await stack.add("u3")
    await stack.rule("u3", "execute", code=True)
    scope = dict(
        name="Review",
        slug="review",
        include_builtins=False,
        read_only=True,
        members=[{"mcp_server_id": sid}],
    )
    group = await stack.api("tool-sets", scope)
    await stack.api(
        "tool-sets/keys/" + stack.owner.key_id,
        {"tool_set_id": group["id"]},
        method="PUT",
    )
    assert {"execute", "get_approval_status"} <= await stack.names()
    await stack.allowed(
        "u3", "execute", {"code": 'async () => fetch("/items")'}, "none"
    )
    for code in ('async () => fetch("/items",{method:"POST"})', "unknown()"):
        assert "denied" in await stack.call("execute", {"code": code})
    assert not await stack.api("approval-requests")
    assert len(stack.fake.calls) == 1
    await stack.api(
        "tool-sets/" + group["id"],
        dict(scope, read_only=False, approve_changes=True),
        method="PUT",
    )
    rid, task = await stack.held("execute", {"code": "unknown()"})
    await stack.decide(rid, False)
    await task
    assert len(stack.fake.calls) == 1


async def test_05_sql(stack: Stack) -> None:
    """Only complete reads reach the fake database tool without review."""
    await stack.add("u3")
    assert "execute_sql" in await stack.names()
    await stack.rule("u3", "execute_sql", expression="sql.writes")
    await stack.allowed(
        "u3",
        "execute_sql",
        {"query": "/* report */ WITH x AS (TABLE sales.orders) SELECT count(*) FROM x"},
        "none",
    )
    for query in ["SELECT 1; DELETE FROM sales.orders", "SELECT ???"]:
        args = {"query": query}
        rid, task = await stack.held("execute_sql", args)
        request = await stack.api("approval-requests/" + rid)
        inspection = request["rule_context"]["sql_inspection"]
        if "DELETE" in query:
            assert inspection["statements"][-1] == {
                "kind": "DELETE",
                "relations": ["sales.orders"],
            }
        else:
            assert not inspection["complete"]
        await stack.decide(rid, False)
        await task
        await stack.audit("execute_sql", "declined", args=args)
    assert len(stack.fake.calls) == 1


async def test_06_query(stack: Stack) -> None:
    """Two URLs on the same host must retain separate catalogues."""
    await stack.require_editor()
    for region in ("east", "west"):
        await stack.add(region)
    assert {"east_only", "west_only"} <= await stack.names()
    for region, sid in stack.servers.items():
        tools = await stack.api(f"mcp-servers/{sid}/tools")
        assert [t["name"] for t in tools] == [region + "_only"]
        await stack.allowed(region, region + "_only", {"text": region}, "none")


async def test_unprefixed_builtin_collision(stack: Stack) -> None:
    """A same-named upstream keeps its schema, approval rule and audit entry."""
    assert "search" not in await stack.names()
    await stack.add("u3")
    async with stack.client() as client:
        tools = [tool for tool in await client.list_tools() if tool.name == "search"]
    assert len(tools) == 1
    assert set(tools[0].input_schema["properties"]) == {"query"}
    await stack.allowed("u3", "search", {"query": "example"}, "none")

    path = await stack.rule("u3", "search")
    rule = (await stack.api(path))[0]
    args = {"query": "review this"}
    rid, task = await stack.held("search", args)
    request = await stack.api("approval-requests/" + rid)
    assert request["rule_context"]["rule_id"] == rule["id"]
    await stack.decide(rid, True)
    await task
    await stack.audit("search", "executed", args=args)
    assert stack.fake.calls[1:] == [
        dict(server="u3", identity="none", name="search", args=args)
    ]


async def test_07_tool_sets(stack: Stack) -> None:
    """Check both endpoints, REST, precedence and disabling a bound set."""
    await stack.require("tool-sets/callers")
    sid = await stack.add("u1")
    await stack.add("u3")
    unbound = await stack.api(
        "auth/api-keys", {"name": "unbound", "purpose": "mcp_client"}
    )
    config = {
        "name": "S1",
        "slug": "s1",
        "include_builtins": False,
        "members": [{"mcp_server_id": sid}],
    }
    set_id = (await stack.api("tool-sets", config))["id"]
    await stack.api("tool-sets", dict(config, name="Other", slug="other"))
    await stack.api(
        "tool-sets/keys/" + stack.owner.key_id, {"tool_set_id": set_id}, method="PUT"
    )
    assert await stack.names() == {"echo", "get_approval_status"}
    assert await stack.names(endpoint="/sets/s1") == {"echo", "get_approval_status"}
    with pytest.raises(MCPError) as error:
        await stack.names(endpoint="/sets/other")
    assert error.value.code == -32004
    response = await stack.http.post(
        "/api/v1/tools/execute/exec",
        headers={"Authorization": "Bearer " + stack.owner.key},
        json={"code": "read"},
    )
    assert response.status_code == 200
    payload = next(
        (
            line[5:]
            for line in response.text.splitlines()
            if line.startswith("data:") and '"result"' in line
        ),
        response.text,
    )
    refusal = json.loads(payload)["result"]
    assert refusal["isError"] and "tool_set_denied" in refusal["content"][0]["text"]
    row = await stack.audit("execute", "declined", reason="tool_set_denied")
    assert row["details"]["api_key_id"] == stack.owner.key_id
    assert not stack.fake.calls
    assert {"echo", "execute", "search"} <= await stack.names(unbound["key"])
    await stack.allowed("u3", "execute", {"code": "read"}, "none", unbound["key"])
    path = "tool-sets/" + set_id
    rule = {"mcp_server_id": sid, "tool_name": "echo", "decision": "deny"}
    await stack.api(path, dict(config, rules=[rule]), method="PUT")
    assert "tool_set_denied" in await stack.call("echo", {"text": "deny"})
    await stack.audit("echo", "declined", reason="tool_set_denied")
    await stack.rule()
    selection = await stack.api(
        path, dict(config, rules=[dict(rule, decision="allow")]), method="PUT"
    )
    assert selection["rules"] == [dict(rule, decision="allow")]
    rid, task = await stack.held("echo", {"text": "account"})
    await stack.decide(rid, False)
    await task
    await stack.audit("echo", "declined", args={"text": "account"})
    await stack.api(path, dict(config, enabled=False), method="PUT")
    assert not await stack.names()
    assert len(stack.fake.calls) == 1


async def member_oauth_token(stack: Stack) -> str:
    """Exchange a signed-in member's local consent for a PKCE MCP token."""
    redirect = "http://127.0.0.1:19371/callback"
    registered = await stack.http.post(
        "/oauth/register",
        json={"client_name": "Example client", "redirect_uris": [redirect]},
    )
    registered.raise_for_status()
    client_id = registered.json()["client_id"]
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    consent = await stack.api(
        "auth/oauth-consent",
        {
            "client_id": client_id,
            "redirect_uri": redirect,
            "code_challenge": base64.urlsafe_b64encode(digest).decode().rstrip("="),
            "scopes": "mcp:read mcp:write",
            "resource": URL + "/mcp/v1",
        },
    )
    code = parse_qs(urlsplit(consent["redirect_url"]).query)["code"][0]
    response = await stack.http.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "redirect_uri": redirect,
            "code": code,
            "code_verifier": verifier,
        },
    )
    response.raise_for_status()
    return response.json()["access_token"]


async def test_08_owner_credentials(stack: Stack) -> None:
    """Distinguish member sign-in from ordinary console key assignments."""
    sid = await stack.add("u2")
    await stack.sign_in(stack.owner, "Alice")
    oauth = await member_oauth_token(stack)
    row = await stack.allowed("u2", "who", {"text": "oauth"}, "Alice", oauth)
    assert row["details"]["upstream_identity"]["user_id"] == stack.owner.id
    key = await stack.api("auth/api-keys", {"name": "Example key"})
    assert "who" in await stack.names(key["key"])
    before = len(stack.fake.requests)
    result = await stack.call("who", {"text": "unassigned"}, key["key"])
    assert "This key has no connection assigned for u2" in result
    assert URL + "/console/settings/api-keys/" + key["id"] in result
    assert len(stack.fake.requests) == before
    await stack.audit("who", "declined", reason="assignment_required")
    path = f"upstream-connections/{sid}/assignments/key/{key['id']}"
    await stack.api(path, {"mode": "owner"}, method="PUT")
    await stack.allowed("u2", "who", {"text": "assigned"}, "Alice", key["key"])


async def test_builtin_set_approval(stack: Stack) -> None:
    """One console decision governs a builtin with its own configured workflow."""
    await stack.require("tool-sets/callers")
    name = "export_policy"
    flow = await stack.api(
        "approval-workflows",
        {
            "name": "Review",
            "approval_type": "standard",
            "approver_user_ids": [stack.owner.id],
            "is_default": True,
        },
    )
    config = await stack.api(
        "tool-configurations",
        {
            "account_id": stack.owner.account,
            "tool_name": name,
            "tool_source": "builtin",
            "is_enabled": True,
            "approval_workflow_id": flow["id"],
        },
    )
    assert config["approval_workflow_id"] == flow["id"]
    await stack.api(
        "tool-sets",
        {
            "name": "Reports",
            "slug": "reports",
            "include_builtins": False,
            "members": [{"tool_name": name}],
            "rules": [{"tool_name": name, "decision": "require_approval"}],
        },
    )
    expected = set()
    for approve in (True, False):
        rid, task = await stack.held(name, {}, endpoint="/sets/reports")
        await stack.decide(rid, approve)
        result = await asyncio.wait_for(task, timeout=15)
        assert rid in result
        assert ("tool_sets:" in result) == approve
        if not approve:
            assert "declined" in result
        expected.add(rid)
        rows = await stack.api("approval-requests")
        assert {r["id"] for r in rows if r["tool_name"] == name} == expected


async def test_08_members(stack: Stack) -> None:
    """Exercise personal, missing, machine and shared grants in one account."""
    sid = await stack.add("u2")
    a, b, c = stack.owner, await stack.member(), await stack.member()
    await stack.sign_in(a, "Alice")
    await stack.sign_in(b, "Bob")
    for n in range(20):
        for caller, identity in ((a, "Alice"), (b, "Bob")):
            row = await stack.allowed(
                "u2", "who", {"text": f"{identity}-{n}"}, identity, caller.key
            )
            assert row["details"]["upstream_identity"]["user_id"] == caller.id
    before = len(stack.fake.requests)
    result = await stack.call("who", {"text": "missing"}, c.key)
    assert URL + "/console/tools?connect=" + sid in result
    assert len(stack.fake.requests) == before
    await stack.audit("who", "declined", reason="sign_in_required")
    agent = (await stack.api("agents", {"display_name": "Example worker"}))["id"]
    credential = await stack.api(f"agents/{agent}/credentials", {"name": "worker"})
    path = f"upstream-connections/{sid}/assignments/agent/{agent}"
    await stack.api(path, {"mode": "service"}, method="PUT")
    await stack.sign_in(a, "Service", path)
    service = await stack.allowed(
        "u2", "who", {"text": "machine"}, "Service", credential["token"]
    )
    assert service["details"]["upstream_identity"]["mode"] == "service"
    await stack.api(
        "mcp-servers/" + sid,
        {"connection_mode": "shared"},
        method="PUT",
        expected=(422,),
    )
    assert (await stack.api("mcp-servers/" + sid))["connection_mode"] == "per_member"
    await stack.sign_in(a, "Shared", action="shared-authorize-token")
    assert (await stack.api("mcp-servers/" + sid))["connection_mode"] == "shared"
    await stack.allowed("u2", "who", {"text": "after switch"}, "Shared", c.key)


async def test_09_excluded_member(stack: Stack) -> None:
    """An assignment must stop dispatch before any member credential is used."""
    await stack.require("tool-sets/callers")
    await stack.add("u2")
    sid = await stack.add("u1")
    b = await stack.member()
    await stack.sign_in(stack.owner, "Alice")
    await stack.sign_in(b, "Bob")
    await stack.allowed("u2", "who", {"text": "before"}, "Bob", b.key)
    group = await stack.api(
        "tool-sets",
        {
            "name": "S1",
            "slug": "s1",
            "include_builtins": False,
            "members": [{"mcp_server_id": sid}],
        },
    )
    await stack.api(
        "tool-sets/principals/users/" + b.id, {"tool_set_id": group["id"]}, method="PUT"
    )
    access = await stack.api("tool-sets/mine", token=b.session)
    assert [(a["slug"], a["source"]) for a in access["assignments"]] == [
        ("s1", "member")
    ]
    summary = await stack.api("tools/summary", token=b.session)
    available = {row["name"] for row in summary if row["in_tool_sets"]}
    assert available == await stack.names(b.key)
    start = len(stack.fake.requests)
    result = await stack.call("who", {"text": "after"}, b.key)
    assert "tool_set_denied" in result
    row = await stack.audit("who", "declined", reason="tool_set_denied")
    assert row["details"]["api_key_id"] == b.key_id
    assert not row["details"].get("upstream_identity")
    assert not stack.fake.requests[start:] and len(stack.fake.calls) == 1


async def test_agent_polls_own_approval(stack: Stack) -> None:
    """Two credentials for one agent cannot retrieve each other's decisions."""
    sid = await stack.add("u1")
    await stack.rule(workflow={"async_approval_enabled": True})
    group = await stack.api(
        "tool-sets",
        dict(
            name="Reports",
            slug="reports",
            members=[dict(mcp_server_id=sid, tool_name="echo")],
            include_builtins=False,
        ),
    )
    agent = await stack.api(
        "agents",
        dict(
            display_name="Worker", owner_user_id=stack.owner.id, tool_set_id=group["id"]
        ),
    )
    path = f"agents/{agent['id']}/credentials"
    key = (await stack.api(path, {"name": "First"}))["token"]
    other = (await stack.api(path, {"name": "Second"}))["token"]
    assert await stack.names(key) == {"echo", "get_approval_status"}
    rid, task = await stack.held("echo", {"text": "approve"}, key)
    assert rid in await asyncio.wait_for(task, 10)
    args = {"request_id": rid}
    assert "pending" in await stack.call("get_approval_status", args, key)
    assert "access denied" in await stack.call("get_approval_status", args, other)
    await stack.decide(rid, True)
    assert "approved" in await stack.call("get_approval_status", args, key)
    assert "access denied" in await stack.call("get_approval_status", args, other)
    assert len(stack.fake.calls) == 1


async def test_10_restart(stack: Stack, restart_api: Callable[[], None]) -> None:
    """Replay once, then prove exclusions and revoked grants prevent stale approvals."""
    await stack.require("tool-sets/callers")
    sid = await stack.add("u2")
    b = await stack.member()
    await stack.sign_in(b, "Bob")
    await stack.rule("u2", "who", workflow={"async_approval_enabled": True})
    config = {
        "name": "S1",
        "slug": "s1",
        "include_builtins": False,
        "members": [{"mcp_server_id": sid}],
    }
    group = await stack.api("tool-sets", config)
    await stack.api(
        "tool-sets/keys/" + b.key_id, {"tool_set_id": group["id"]}, method="PUT"
    )
    assert {"get_approval_status", "who"} <= await stack.names(b.key)
    pending = {}
    for case in ("valid", "restricted", "revoked"):
        rid, task = await stack.held("who", {"text": case}, b.key)
        assert rid in await asyncio.wait_for(task, 10)
        await stack.audit("who", "pending_approval", args={"text": case})
        assert "access denied" in await stack.call(
            "get_approval_status", {"request_id": rid}
        )
        pending[case] = rid
    await asyncio.to_thread(restart_api)
    for case, rid in pending.items():
        await stack.decide(rid, True)
        if case == "restricted":
            await stack.api(
                "tool-sets/" + group["id"],
                dict(config, members=[], read_only=True),
                method="PUT",
            )
        if case == "revoked":
            await stack.api("tool-sets/" + group["id"], config, method="PUT")
            await stack.api(
                "upstream-connections/" + sid, method="DELETE", token=b.session
            )
        for _ in range(2):
            await stack.call("get_approval_status", {"request_id": rid}, b.key)
        assert stack.fake.calls == [
            dict(server="u2", name="who", identity="Bob", args={"text": "valid"})
        ]
        replay = await stack.audit(
            rid,
            "executed" if case == "valid" else "failed",
            action="approval_tool_executed",
        )
        if case == "valid":
            assert replay["details"]["upstream_identity"]["user_id"] == b.id
        if case == "revoked":
            await stack.audit(
                "who", "declined", args={"text": case}, reason="sign_in_required"
            )
        if case == "restricted":
            await stack.audit("who", "declined", reason="tool_set_denied")


async def test_11_chat(stack: Stack) -> None:
    """Pair an approver and send a signed click using the delivered card itself."""
    await stack.add("u1")
    suffix = secrets.token_hex(6).upper()
    workspace, channel = "T" + suffix, "C" + suffix
    secret = secrets.token_hex(24)
    ca = ssl.create_default_context(cafile=os.environ["JOURNEY_CHAT_CA"])
    async with httpx.AsyncClient(
        base_url=os.environ["JOURNEY_CHAT"], verify=ca
    ) as provider:
        assert (await provider.get("/cards/" + channel)).json() == []
        conn = await stack.api(
            "chat/connections",
            {
                "provider": "slack",
                "workspace_id": workspace,
                "verification_secret": secret,
                "bot_token": secrets.token_hex(16),
                "bot_user_id": "UBOT",
            },
        )
        cid = conn["id"]

        async def send(body: bytes, kind: str) -> None:
            """Sign the unmodified provider payload exactly as in the ingress tests."""
            stamp = str(int(time.time()))
            signature = hmac.new(
                secret.encode(), f"v0:{stamp}:".encode() + body, hashlib.sha256
            )
            res = await stack.http.post(
                "/api/v1/chat/ingress/" + cid,
                content=body,
                headers={
                    "Content-Type": kind,
                    "X-Slack-Request-Timestamp": stamp,
                    "X-Slack-Signature": "v0=" + signature.hexdigest(),
                },
            )
            res.raise_for_status()

        proof = await stack.api(f"chat/connections/{cid}/link-code", {})
        event = {
            "type": "message",
            "channel_type": "im",
            "channel": "DEXAMPLE",
            "user": "UEXAMPLE",
            "text": "link " + proof["code"],
        }
        await send(
            json.dumps(
                {
                    "team_id": workspace,
                    "event_id": "E" + suffix,
                    "api_app_id": "AEXAMPLE",
                    "event": event,
                }
            ).encode(),
            "application/json",
        )
        for _ in range(60):
            rows = (await stack.api("chat/connections"))["connections"]
            if any(
                row["id"] == cid and row["linked"] and row["worker_ready"]
                for row in rows
            ):
                break
            await asyncio.sleep(0.5)
        else:
            pytest.fail("The chat worker did not link the signed-in approver")
        destination = {"connection_id": cid, "channel_id": channel, "dms": False}
        await stack.rule(workflow={"channel_configs": {"slack_bot": destination}})
        args = {"text": "chat"}
        rid, task = await stack.held("echo", args)
        for _ in range(60):
            cards = (await provider.get("/cards/" + channel)).json()
            if cards:
                break
            await asyncio.sleep(0.5)
        assert len(cards) == 1 and rid in json.dumps(cards)
        card = cards[0]
        (button,) = [
            b
            for block in card["blocks"]
            for b in block.get("elements", [])
            if b.get("action_id") == "approve"
        ]
        assert not stack.fake.calls
        click = {
            "type": "block_actions",
            "team": {"id": workspace},
            "api_app_id": "AEXAMPLE",
            "user": {"id": "UEXAMPLE"},
            "trigger_id": suffix,
            "actions": [button],
            "channel": {"id": channel},
            "container": {
                "type": "message",
                "channel_id": channel,
                "message_ts": card["ts"],
            },
        }
        await send(
            urlencode({"payload": json.dumps(click)}).encode(),
            "application/x-www-form-urlencoded",
        )
        await asyncio.wait_for(task, 40)
        await stack.audit("echo", "executed", args=args)
        assert stack.fake.calls == [
            dict(server="u1", identity="echo", name="echo", args=args)
        ]


async def test_policy_proposal(stack: Stack) -> None:
    """An MCP key can propose but only the console session can apply."""
    await stack.require("policies/proposals")
    names = {
        "propose_policy_change",
        "simulate_policy",
        "get_policy_proposal",
        "list_policy_proposals",
    }
    assert not names.intersection(await stack.names())
    for name in sorted(names):
        await stack.api(
            "tool-configurations",
            dict(
                account_id=stack.owner.account,
                tool_name=name,
                tool_source="builtin",
                is_enabled=True,
            ),
        )
    await stack.api(
        "tool-sets",
        dict(
            name="Policy assistant",
            slug="policy-assistant",
            include_builtins=False,
            members=[{"tool_name": n} for n in sorted(names)],
        ),
    )
    endpoint = "/sets/policy-assistant"
    assert names.issubset(await stack.names(endpoint=endpoint))
    async with stack.client(endpoint=endpoint) as client:
        change = {
            "operations": [{"op": "set_default", "defaults": {"unknown_tools": "deny"}}]
        }
        await client.call_tool("simulate_policy", change)
        result = await client.call_tool("propose_policy_change", change)
        proposal = json.loads(result.content[0].text)
        assert proposal["status"] == "pending"
        pid = proposal["id"]
        path = f"policies/proposals/{pid}"
        for suffix in ("apply", "decline"):
            await stack.api(
                f"{path}/{suffix}", {}, token=stack.owner.key, expected=(401, 403)
            )
        for verb in ("approve", "decline", "decide"):
            await stack.api(
                f"approval-requests/{pid}/{verb}",
                {"approved": True},
                token=stack.owner.key,
                expected=(401, 403, 404),
            )
        batch = await stack.api(
            "approval-requests/decide-batch",
            {"ids": [pid], "approved": True},
            token=stack.owner.key,
            expected=(200, 401, 403, 404),
        )
        assert not batch.get("succeeded")
        queue = await stack.api("policies/proposals")
        assert any(row["id"] == pid and row["status"] == "pending" for row in queue)
        assert (await stack.api(f"{path}/apply", {}))["status"] == "applied"
        result = await client.call_tool("get_policy_proposal", {"proposal_id": pid})
        assert json.loads(result.content[0].text)["status"] == "applied"
