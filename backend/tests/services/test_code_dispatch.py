"""Gateway integration with real route selection and two offline MCP servers."""

import json
import os
from unittest.mock import AsyncMock
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastmcp import Client
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from preloop.models import crud
from preloop.services import dynamic_fastmcp, dynamic_fastmcp_http, mcp_code_trace
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.initialize_mcp import initialize_mcp_with_tools
from preloop.services.mcp_client_pool import UpstreamToolContent


@pytest.mark.asyncio
async def test_two_server_join(
    approval_db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> None:
    """Check policy, correlation IDs and exact ordered upstream effects."""

    def cleanup() -> None:
        with Session(approval_db_engine) as db:
            crud.crud_account.delete_where_in(db, column="id", values=[account_id])
            db.commit()

    allowed = {}
    with Session(approval_db_engine) as db:
        account_id = crud.crud_account.create(
            db, obj_in={"organization_name": "Demo"}
        ).id
        request.addfinalizer(cleanup)
        user = crud.crud_user.create(
            db,
            obj_in={
                "account_id": account_id,
                "username": str(uuid4()),
                "email": f"{uuid4()}@example.com",
                "hashed_password": "unused",
                "is_active": True,
            },
        )
        caller = UserContext(str(user.id), str(account_id), "member")
        for label, name in (("Issues", "critical"), ("Git", "linked")):
            server = crud.crud_mcp_server.create(
                db,
                obj_in={
                    "account_id": account_id,
                    "name": label,
                    "url": f"https://example.com/{label}",
                },
            )
            allowed[str(server.id)] = [name]
            crud.crud_mcp_tool.replace_inventory(
                db,
                server_id=server.id,
                tools=[
                    {
                        "name": name,
                        "description": name,
                        "input_schema": {
                            "type": "object",
                            "properties": {"issue": {"type": "integer"}}
                            if name == "linked"
                            else {},
                        },
                        "discovered_at": "2026-01-01",
                    }
                ],
            )
        db.commit()
    caller.code_mode = True
    monkeypatch.setenv("PRELOOP_CODE_READS", json.dumps({str(account_id): allowed}))
    gateway = initialize_mcp_with_tools()
    gateway.set_user_context_provider(lambda: caller)
    monkeypatch.setattr(
        dynamic_fastmcp_http, "get_current_user_context", lambda: caller
    )
    pool = AsyncMock()
    monkeypatch.setattr(dynamic_fastmcp, "get_mcp_client_pool", lambda: pool)
    upstream = pool.get_client.return_value
    upstream.call_tool.side_effect = [
        UpstreamToolContent([], structured_content={"items": items})
        for items in ([1, 2], [], [321])
    ]
    if os.getenv("PRELOOP_TEST_MCP_WORKER") != "1":
        from preloop.services import mcp_code_worker

        monkeypatch.setattr(mcp_code_worker, "worker_available", lambda: True)

        async def replay(source: str, call: Any, *, tenant: str) -> list[int]:
            rows = await call(ids["Issues"], {})
            missing = []
            for item in rows["items"]:
                if not (await call(ids["Git"], {"issue": item}))["items"]:
                    missing.append(item)
            return missing

        monkeypatch.setattr(mcp_code_worker, "run_code", replay)
    async with Client(gateway) as client:
        assert sorted(t.name for t in await client.list_tools()) == [
            "execute",
            "search",
        ]
        found = await client.call_tool_mcp("search", {"query": ""})
        ids = {
            item["server"]: item["id"]
            for item in json.loads(found.content[0].text)["tools"]
        }
        source = f"""async tools => {{
            const rows = await tools.call("{ids["Issues"]}", {{}})
            const missing = []
            for (const issue of rows.items) {{
              if (!(await tools.call("{ids["Git"]}", {{issue}})).items.length) missing.push(issue)
            }}
            return missing
        }}"""
        request_id = str(uuid4())
        response = await client.call_tool_mcp(
            "execute", {"source": source, "request_id": request_id}
        )
        envelope = json.loads(response.content[0].text)
        assert envelope.get("result") == [1], envelope
        assert [c.args for c in upstream.call_tool.await_args_list] == [
            ("critical", {}),
            ("linked", {"issue": 1}),
            ("linked", {"issue": 2}),
        ]
        trace = await mcp_code_trace.status(caller, UUID(envelope["execution_id"]))
        assert trace and trace.state == "completed"
        assert [c.server_id for c in trace.children] == [
            list(allowed)[i] for i in (0, 1, 1)
        ]
        assert all(c.audit_id == c.id for c in trace.children)
        assert envelope["execution_id"] == request_id

        async def cancel_after_first(*args: Any, **kwargs: Any) -> UpstreamToolContent:
            status = await mcp_code_trace.status(caller, UUID(cancel_id), cancel=True)
            assert status and status.cancel_requested
            return UpstreamToolContent([], structured_content={"items": [1]})

        cancel_id = str(uuid4())
        upstream.call_tool.side_effect = cancel_after_first
        cancelled = await client.call_tool_mcp(
            "execute", {"source": source, "request_id": cancel_id}
        )
        assert json.loads(cancelled.content[0].text)["state"] == "cancelled"
        assert upstream.call_tool.await_count == 4
        monkeypatch.setattr(
            "preloop.services.policy_evaluator.evaluate_policy_async",
            AsyncMock(return_value=("deny", None, "blocked")),
        )
        denied = await client.call_tool_mcp("execute", {"source": source})
        blocked = json.loads(denied.content[0].text)
        assert blocked["error"] == "denied"
        stopped = await mcp_code_trace.status(caller, UUID(blocked["execution_id"]))
        assert stopped and stopped.children[0].policy == "denied"
        assert upstream.call_tool.await_count == 4
        monkeypatch.setattr(
            gateway, "_halt_dispatch_denial", AsyncMock(return_value="halt")
        )
        assert (await client.call_tool_mcp("execute", {"source": source})).is_error
        assert upstream.call_tool.await_count == 4


@pytest.mark.asyncio
async def test_selector(monkeypatch: pytest.MonkeyPatch) -> None:
    from preloop.services import mcp_code_gateway
    from preloop.services.mcp_http import MCPPathRewriteMiddleware

    monkeypatch.setattr(mcp_code_gateway, "available", lambda: True)
    app = AsyncMock()
    middleware = MCPPathRewriteMiddleware(app)
    for slug in ("discovery", "discovery-team", "code"):
        await middleware(
            {"type": "http", "path": f"/mcp/v1/sets/{slug}/code"},
            AsyncMock(),
            AsyncMock(),
        )
        assert app.await_args.args[0]["preloop.tool_set_slug"] == slug
        assert app.await_args.args[0]["preloop.code_mode"]
