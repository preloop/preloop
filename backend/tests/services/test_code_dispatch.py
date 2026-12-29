"""Gateway integration with real route selection and two offline MCP servers."""

import asyncio
import json
import os
from typing import Any
from unittest.mock import AsyncMock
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

_real_context = dynamic_fastmcp_http.get_current_user_context


@pytest.fixture
def two_servers(
    approval_db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> tuple[Any, UserContext, AsyncMock, list[str]]:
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
                    },
                    {
                        "name": "close_issue",
                        "description": "Close one versioned issue",
                        "input_schema": {
                            "type": "object",
                            "properties": {
                                "version": {"type": "integer"},
                                "issue": {"type": "integer"},
                            },
                            "required": ["version", "issue"],
                        },
                        "discovered_at": "2026-01-01",
                    },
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
    return gateway, caller, upstream, list(allowed)


@pytest.mark.asyncio
async def test_two_server_join(
    two_servers: tuple[Any, UserContext, AsyncMock, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, caller, upstream, allowed = two_servers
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


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["plan", "interactive"])
@pytest.mark.skipif(
    os.environ.get("PRELOOP_TEST_MCP_WORKER") != "1",
    reason="Requires pinned Docker worker",
)
@pytest.mark.parametrize("changed", [False, True])
async def test_reviewed_changes(
    two_servers: tuple[Any, UserContext, AsyncMock, list[str]],
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    changed: bool,
) -> None:
    """Observe a real hold, approve it and prove a retry only returns a receipt."""
    gateway, caller, upstream, allowed = two_servers
    owner = UserContext(caller.user_id, caller.account_id, "member")
    caller.api_key_id = str(uuid4())
    monkeypatch.setenv(
        "PRELOOP_CODE_WRITES",
        json.dumps({caller.account_id: {allowed[0]: {"close_issue": "version"}}}),
    )
    policy = {
        "routes": {
            allowed[1]: {"linked": {"source": "crm", "destination": "internal"}},
            allowed[0]: {"close_issue": {"source": "report", "destination": "tracker"}},
        },
        "rules": {
            "input": {
                "internal": "allow",
                "tracker": "allow",
                "logs": "allow",
                "errors": "allow",
                "review": "allow",
                "model": "allow",
            },
            "crm": {
                "tracker": "approve",
                "logs": "allow",
                "errors": "allow",
                "review": "allow",
                "model": "allow",
            },
            "report": {"logs": "allow", "errors": "allow", "model": "allow"},
        },
    }
    monkeypatch.setenv("PRELOOP_CODE_POLICY", json.dumps({caller.account_id: policy}))
    effects = []

    async def close(name: str, args: dict, **kw: Any) -> UpstreamToolContent:
        if name == "linked":
            return UpstreamToolContent([], structured_content={"issue": 41})
        assert name == "close_issue" and kw["reviewed_write"]
        assert await kw["before_dispatch"]()
        effects.append(args)
        return UpstreamToolContent([], structured_content={"revision": 3})

    upstream.call_tool.side_effect = close
    execution_id = uuid4()
    async with Client(gateway) as client:
        found = await client.call_tool_mcp("search", {"query": "close_issue"})
        entry = next(
            t
            for t in json.loads(found.content[0].text)["tools"]
            if t["effect"] == "write"
        )
        listed = await client.call_tool_mcp("search", {"query": "linked"})
        read_id = json.loads(listed.content[0].text)["tools"][0]["id"]
        method = "propose" if mode == "plan" else "call"
        source = f"""async t => {{ const data = await t.call("{read_id}",{{issue:1}}); const r = await t.{method}("{entry["id"]}",{{issue:data.issue+1,version:2}}); return r?.revision ?? 0; }}"""
        payload = {"mode": mode, "request_id": str(execution_id), "source": source}
        task = asyncio.create_task(client.call_tool_mcp("execute", payload))
        async with asyncio.timeout(18):
            while not task.done():
                view = await mcp_code_trace.status(owner, execution_id)
                if view and view.approval:
                    assert not effects
                    assert view.approval.calls[0]["arguments"] == {
                        "issue": 42,
                        "version": 2,
                    }
                    if changed:
                        policy["rules"]["crm"]["tracker"] = "deny"
                        monkeypatch.setenv(
                            "PRELOOP_CODE_POLICY",
                            json.dumps({caller.account_id: policy}),
                        )
                    if changed:
                        hidden = await mcp_code_trace.status(owner, execution_id)
                        assert hidden and not hidden.approval
                        with pytest.raises(mcp_code_trace.TraceConflictError):
                            await mcp_code_trace.decide(
                                owner, execution_id, view.approval.digest, True
                            )
                    else:
                        await mcp_code_trace.decide(
                            owner, execution_id, view.approval.digest, True
                        )
                    break
                await asyncio.sleep(0.1)
            result = await task
        response = json.loads(result.content[0].text)
        if changed:
            assert response["state"] == "withheld" and "usage" not in response, response
            assert not effects
            assert upstream.call_tool.await_count == 1
            return
        assert response["usage"]["policy_approvals"] == 1
        assert response["state"] == "completed", response
        assert response["result"] == (0 if mode == "plan" else 3)
        duplicate = await client.call_tool_mcp("execute", payload)
        assert json.loads(duplicate.content[0].text)["duplicate"]
        assert effects == [{"issue": 42, "version": 2}]


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("PRELOOP_TEST_MCP_WORKER") != "1", reason="Local Docker")
@pytest.mark.parametrize(
    ("write", "scheduled"),
    [(False, False), (True, False), pytest.param(False, True, id="scheduled")],
)
async def test_promoted_dispatch(
    write: bool,
    scheduled: bool,
    two_servers: tuple[Any, UserContext, AsyncMock, list[str]],
    monkeypatch: pytest.MonkeyPatch,
    approval_db_engine: Engine,
) -> None:
    """Promote a completed workflow, activate and run with a fresh execution key."""
    from preloop.api.endpoints import mcp_code_flows as api
    from preloop.services import flow_execution_dispatcher as dispatcher
    from preloop.services import flow_trigger_service as triggers
    from preloop.services import mcp_code_flow_runtime as runtime
    from preloop.services.flow_execution_runner import claim_and_run_execution

    monkeypatch.setenv("PRELOOP_CODE_FLOWS", "1")
    gateway, caller, upstream, allowed = two_servers
    owner = UserContext(caller.user_id, caller.account_id, "member")
    if write:
        caller.api_key_id = str(uuid4())
        monkeypatch.setenv(
            "PRELOOP_CODE_WRITES",
            json.dumps({caller.account_id: {allowed[0]: {"close_issue": "version"}}}),
        )

    async def perform(name: str, args: dict, **kw: Any) -> UpstreamToolContent:
        if write:
            assert kw["reviewed_write"] and await kw["before_dispatch"]()
        return UpstreamToolContent([], structured_content={"items": [42]})

    async def approve(task: asyncio.Task[Any], key: UUID, issue: int) -> None:
        async with asyncio.timeout(18):
            while write and not task.done():
                view = await mcp_code_trace.status(owner, key)
                if view and view.approval:
                    assert upstream.call_tool.await_count == (0 if issue == 1 else 1)
                    assert view.approval.calls[0]["arguments"] == {
                        "issue": issue,
                        "version": 2,
                    }
                    await mcp_code_trace.decide(owner, key, view.approval.digest, True)
                    return
                await asyncio.sleep(0.05)

    upstream.call_tool.side_effect = perform
    async with Client(gateway) as client:
        found = await client.call_tool_mcp(
            "search", {"query": "close_issue" if write else "linked"}
        )
        key = json.loads(found.content[0].text)["tools"][0]["id"]
        source = f'async (tools, inputs) => tools.call("{key}", {{issue: inputs.issue ?? 1}})'
        if write:
            source = f'async (tools, inputs) => {{await tools.propose("{key}", {{issue: inputs.issue ?? 1, version:2}}); return true}}'
        original = uuid4()
        task = asyncio.create_task(
            client.call_tool_mcp(
                "execute",
                {
                    "source": source,
                    "request_id": str(original),
                    "mode": "plan" if write else "read",
                },
            )
        )
        await approve(task, original, 1)
        reply = await task
        assert json.loads(reply.content[0].text)["state"] == "completed"
    monkeypatch.setattr(dynamic_fastmcp_http, "get_current_user_context", _real_context)
    with Session(approval_db_engine) as db:
        user = crud.crud_user.get(db, id=UUID(caller.user_id))
        assert user
        draft = api.save_code_flow(
            execution_id=original,
            body=api.SaveRequest(
                name="Report",
                source=source,
                inputs={"issue": 17},
                schedule_config={"type": "cron", "expr": "0 8 * * *", "timezone": "UTC"}
                if scheduled
                else None,
            ),
            db=db,
            current_user=user,
        )
        assert not draft.is_enabled
        active = api.activate_code_flow(
            flow_id=draft.flow_id,
            body=api.Activation(revision=draft.revision, digest=draft.digest),
            db=db,
            current_user=user,
        )
        flow = crud.crud_flow.get(db, id=active.flow_id, account_id=user.account_id)
        assert flow and runtime.admit(db, flow, owner_id=user.id) == active.revision
        bus = AsyncMock()
        monkeypatch.setattr(triggers, "get_nats_client", AsyncMock(return_value=bus))
        monkeypatch.setattr(dispatcher, "flow_execution_worker_enabled", lambda: True)
        handoff = AsyncMock()
        monkeypatch.setattr(dispatcher, "dispatch_execute", handoff)
        if scheduled:
            tick = triggers.FlowTriggerService(db).run_scheduled_tick
            for revision in (None, draft.revision):
                assert (
                    await tick(flow.id, expected_code_revision=revision)
                    == "suppressed_disabled"
                )
            handoff.assert_not_awaited()
            assert (
                await tick(flow.id, expected_code_revision=active.revision)
                == "triggered"
            )
            receipt = {"id": str(handoff.await_args.args[0])}
        else:
            receipt = await triggers.FlowTriggerService(db).trigger_flow(
                flow_id=flow.id,
                authorization_context=triggers.AuthorizationContext(
                    account_id=user.account_id, db=db, user=user
                ),
                validate_manual_payload=True,
                evaluate_precheck=True,
            )
        handoff.assert_awaited_once()
        run = asyncio.create_task(
            claim_and_run_execution(receipt["id"], nats_client=bus)
        )
        await approve(run, UUID(receipt["id"]), 17)
        result = await run
        execution = crud.crud_flow_execution.get(
            db, id=UUID(receipt["id"]), account_id=user.account_id, refresh=True
        )
        assert execution.status == "SUCCEEDED", (
            result,
            execution.error_message,
            execution.model_output_summary,
        )
        if write:
            assert [x.args for x in upstream.call_tool.await_args_list] == [
                ("close_issue", {"issue": i, "version": 2}) for i in (1, 17)
            ]
            return
        assert [x.args for x in upstream.call_tool.await_args_list] == [
            ("linked", {"issue": 1}),
            ("linked", {"issue": 17}),
        ]


def test_write_only_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    from preloop.services.mcp_code_gateway import routes

    account, server = str(uuid4()), str(uuid4())
    monkeypatch.setenv(
        "PRELOOP_CODE_WRITES",
        json.dumps({account: {server: {"close_issue": "version"}}}),
    )
    monkeypatch.delenv("PRELOOP_CODE_READS", raising=False)
    expected = {(server, "close_issue"): "versioned:version"}
    assert routes(account) == expected
    monkeypatch.setenv(
        "PRELOOP_CODE_READS", json.dumps({"other": {"builtin": ["get_issue"]}})
    )
    assert routes(account) == expected
    monkeypatch.setenv("PRELOOP_CODE_READS", json.dumps({account: []}))
    assert not routes(account)


def test_default_off_and_explicit_restrictions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from preloop.services.mcp_code_gateway import routes

    for suffix in ("READS", "WRITES", "RUNTIME"):
        monkeypatch.delenv("PRELOOP_CODE_" + suffix, raising=False)
    assert not routes("tenant")
    monkeypatch.setenv("PRELOOP_CODE_READS", "{}")
    assert not routes("tenant")
    monkeypatch.setenv("PRELOOP_CODE_READS", '{"tenant":{"builtin":["get_issue"]}}')
    assert routes("tenant") == {(None, "get_issue"): "read"}
    monkeypatch.setenv("PRELOOP_CODE_RUNTIME", "off")
    assert not routes("tenant")


def test_runtime_off_overrides_saved_flow_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    from preloop.services.mcp_code_flows import enabled

    monkeypatch.setenv("PRELOOP_CODE_FLOWS", "1")
    monkeypatch.setenv("PRELOOP_CODE_RUNTIME", "off")
    assert not enabled()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason",
    [
        "deny",
        "require_approval",
        "sensitive",
        "tool_set",
        "assignment",
        "credential",
        "revoked",
        "max_calls",
        "max_bytes",
        "allow",
    ],
)
async def test_batch_checks(
    two_servers: tuple[Any, UserContext, AsyncMock, list[str]],
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
) -> None:
    """Check policy for each child, including siblings queued behind a budget."""
    from unittest.mock import Mock

    from preloop.services import mcp_code_worker, policy_evaluator

    gateway, caller, upstream, servers = two_servers
    monkeypatch.setattr(mcp_code_worker, "worker_available", lambda: True)
    upstream.call_tool.return_value = UpstreamToolContent(
        [], structured_content={"items": [12345]}
    )
    if reason in {"max_bytes", "max_calls"}:
        sinks = dict(logs="allow", errors="allow", internal="allow", model="allow")
        policy = {
            "routes": {
                servers[1]: {"linked": {"source": "records", "destination": "internal"}}
            },
            "rules": {"input": sinks, "records": sinks},
            reason: 1 if reason == "max_calls" else 23,
        }
        monkeypatch.setenv(
            "PRELOOP_CODE_POLICY", json.dumps({caller.account_id: policy})
        )
    if reason in {"deny", "require_approval"}:
        monkeypatch.setattr(
            policy_evaluator,
            "evaluate_policy_async",
            AsyncMock(return_value=(reason, uuid4(), "rule")),
        )
    if reason == "sensitive":
        monkeypatch.setattr(
            dynamic_fastmcp, "_load_sensitive_data_policy", lambda account: ({}, {})
        )
        monkeypatch.setattr(
            dynamic_fastmcp,
            "_evaluate_sensitive_tool_target",
            Mock(return_value=Mock(action="deny")),
        )
        monkeypatch.setattr(
            dynamic_fastmcp, "_sensitive_denial_text", Mock(return_value="denied")
        )
    if reason == "tool_set":
        monkeypatch.setattr(
            gateway, "_tool_set_refusal", AsyncMock(return_value="outside tool set")
        )
    if reason == "assignment":
        monkeypatch.setattr(
            gateway,
            "_restricted_runtime_denial",
            AsyncMock(return_value="assignment removed"),
        )

    if reason == "credential":
        pool = dynamic_fastmcp.get_mcp_client_pool()
        pool.get_client.side_effect = PermissionError("credential revoked")

    async def replay(source: str, call: Any, *, tenant: str) -> object:
        if reason == "revoked":
            monkeypatch.setenv("PRELOOP_CODE_READS", "{}")
        results = await asyncio.gather(
            *(call(tool_id, {"issue": i}) for i in range(2)), return_exceptions=True
        )
        for value in results:
            if isinstance(value, BaseException):
                raise value
        return results

    monkeypatch.setattr(mcp_code_worker, "run_code", replay)
    async with Client(gateway) as client:
        found = await client.call_tool_mcp("search", {"query": "linked"})
        tool_id = json.loads(found.content[0].text)["tools"][0]["id"]
        result = await client.call_tool_mcp("execute", {"source": "async t => 1"})
        envelope = json.loads(result.content[0].text)
        assert bool(envelope.get("error")) == (reason != "allow")
        assert upstream.call_tool.await_count == (
            2 if reason == "allow" else int(reason.startswith("max_"))
        )
        trace = await mcp_code_trace.status(caller, UUID(envelope["execution_id"]))
        assert trace
        if reason == "allow":
            assert len({c.audit_id for c in trace.children}) == 2
            assert all(c.audit_id == c.id for c in trace.children)
