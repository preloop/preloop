"""Local acceptance test. Use a disposable migrated loopback database and NATS.

Compile with go test -c ./internal/cmd -o ../.venv/runner.test from cli.
Run PRELOOP_DISABLE_TELEMETRY=true PYTHONPATH=backend python scripts/test_runner_mcp.py
with PRELOOP_TEST_MCP_BINARY set to the absolute path of that test binary.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import urlsplit
from uuid import UUID, uuid4

os.environ["PRELOOP_DISABLE_TELEMETRY"] = "true"


def port() -> int:
    """Allocate a loopback test port."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def serve(number: int) -> None:
    """Run the actual socket and gateway endpoints without background workers."""
    import uvicorn
    from preloop.services.audit import start_audit, stop_audit
    from fastapi import FastAPI
    from preloop.api.endpoints import runners
    from preloop.services.mcp_http import get_mcp_lifespan_manager, setup_mcp_routes

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        start_audit()
        try:
            async with get_mcp_lifespan_manager():
                yield
        finally:
            stop_audit()

    app = FastAPI(lifespan=lifespan)
    app.include_router(runners.router, prefix="/api/v1")
    setup_mcp_routes(app)

    async def observe(scope: Any, receive: Any, send: Any) -> None:
        """Capture socket and HTTP message bodies without recording headers."""

        async def watch_receive() -> Any:
            event = await receive()
            if "body" in event or scope["type"] == "websocket":
                with Path(os.environ["PRELOOP_RUNNER_STATE_DIR"], "frames").open(
                    "a"
                ) as out:
                    print(event, file=out)
            return event

        async def watch_send(event: Any) -> None:
            if "body" in event or scope["type"] == "websocket":
                with Path(os.environ["PRELOOP_RUNNER_STATE_DIR"], "frames").open(
                    "a"
                ) as out:
                    print(event, file=out)
            await send(event)

        await app(scope, watch_receive, watch_send)

    uvicorn.run(observe, host="127.0.0.1", port=number, access_log=False)


slow_group = threading.Barrier(4, timeout=8)
interrupted = threading.Event()
release = threading.Event()
calls: list[str] = []


def rpc(req: dict[str, Any]) -> dict[str, Any]:
    """Synthetic JSON-RPC server for both transports."""
    result: dict[str, Any]
    method = req["method"]
    if method == "initialize":
        result = {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "example", "version": "1"},
        }
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": "echo",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"text": {"type": "string"}},
                    },
                    "annotations": {"readOnlyHint": True},
                }
            ]
        }
    elif method == "tools/call":
        value = req["params"]["arguments"]["text"]
        if value == "slow":
            slow_group.wait()
            time.sleep(0.5)
        if value == "secret":
            value = os.environ["SYNTHETIC_SECRET"]
        result = {"content": [{"type": "text", "text": "received-" + value}]}
    else:
        return {}
    return {"jsonrpc": "2.0", "id": req["id"], "result": result}


class LocalHandler(BaseHTTPRequestHandler):
    """Serve Streamable HTTP over a test-only loopback socket."""

    rejected: str | None = None

    def log_message(self, format: str, *args: Any) -> None:
        """Keep local request paths out of test output."""

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        """Respond to a POST with an MCP message or notification acknowledgement."""
        if self.rejected:
            self.send_response(401)
            self.send_header("X-Private", self.rejected)
            self.end_headers()
            self.wfile.write(self.rejected.encode())
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if request["method"] == "tools/call":
            value = request["params"]["arguments"]["text"]
            calls.append(value)
            if value == "interrupt":
                interrupted.set()
                release.wait(timeout=10)
        result = rpc(request)
        self.send_response(200 if result else 202)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        if result:
            try:
                self.wfile.write(json.dumps(result).encode())
            except (BrokenPipeError, ConnectionResetError):
                pass


def main(directory: Path, stack: ExitStack) -> None:
    """Exercise two independent API workers and one real runner."""
    import httpx
    from preloop.models import models, schemas
    from preloop.models.crud import (
        crud_account,
        crud_user,
        crud_mcp_server,
        crud_flow_runner,
        crud_tool_configuration,
        crud_tool_access_rule,
        crud_audit_log,
    )
    from preloop.models.db.session import get_session_factory
    from preloop.services.mcp_tool_discovery import scan_mcp_server_tools
    from preloop.services.runner_mcp import online, generation
    from tests.api.test_mcp_oauth_tool_auth import sign_in
    from tests.permission_helpers import grant_permission

    start = datetime.now(UTC).replace(tzinfo=None)
    secret = uuid4().hex
    db = stack.enter_context(get_session_factory()())
    accounts = [
        crud_account.create(db, obj_in={"organization_name": "Demo", "is_active": True})
        for _ in range(2)
    ]

    def member(i: int) -> models.User:
        name = "member" + uuid4().hex[:12]
        user = crud_user.create(
            db,
            obj_in=dict(
                account_id=accounts[i].id,
                email=name + "@example.com",
                username=name,
                is_active=True,
                email_verified=True,
                hashed_password="unused",
                user_source="local",
            ),
        )
        for permission in (
            "view_tools",
            "view_mcp_servers",
            "execute_tools",
            "approve_requests",
        ):
            grant_permission(db, user, permission)
        return user

    owner, other, foreign = member(0), member(0), member(1)
    from preloop.services.policy.schema import SensitiveDataConfig
    from preloop.services.sensitive_data.policy_store import (
        replace_sensitive_data_config,
    )

    replace_sensitive_data_config(
        db,
        str(owner.account_id),
        SensitiveDataConfig.model_validate(
            {
                "rules": [
                    {
                        "id": "redact-email",
                        "on": ["tool.args"],
                        "types": ["email"],
                        "action": "redact",
                        "redact_upstream": True,
                    }
                ]
            }
        ),
    )
    db.commit()
    tokens = [sign_in(db, user) for user in (owner, other, foreign)]
    token = uuid4().hex
    key = hashlib.sha256(token.encode()).hexdigest()
    runner = crud_flow_runner.create(
        db,
        obj_in=dict(
            name="Laptop",
            account_id=owner.account_id,
            registered_by_user_id=owner.id,
            token_hash=key,
            capabilities={"mcp_proxy_version": 1},
        ),
    )
    servers = [
        crud_mcp_server.create(
            db,
            obj_in=dict(
                name=name,
                tool_prefix=name,
                owner_user_id=owner.id,
                account_id=owner.account_id,
                runner_id=runner.id,
                runner_generation=generation(key),
                transport="runner",
                url="",
            ),
        )
        for name in ("local", "loop")
    ]
    db.commit()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), LocalHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    stack.callback(httpd.server_close)
    stack.callback(httpd.shutdown)
    (directory / "runner.json").write_text(
        json.dumps({"id": str(runner.id), "token": token})
    )
    entries: list[dict[str, Any]] = [
        {
            "command": sys.executable,
            "args": [str(Path(__file__).resolve()), "child"],
            "env": {"SYNTHETIC_SECRET": secret},
        },
        {"url": f"http://127.0.0.1:{httpd.server_port}/mcp"},
    ]
    (directory / "runner.json.mcp").write_text(
        json.dumps(
            {
                str(s.id): dict(
                    id=str(s.id),
                    name=s.name,
                    proof=hmac.new(
                        key.encode(),
                        f"mcp-v1/{runner.id}/{s.id}/{s.name}".encode(),
                        "sha256",
                    ).hexdigest(),
                    **e,
                )
                for s, e in zip(servers, entries, strict=True)
            }
        )
    )
    logs = stack.enter_context((directory / "events").open("w+b"))

    def start_process(args: list[str], **env: str) -> subprocess.Popen[bytes]:
        proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=logs,
            stderr=logs,
            env={**os.environ, "PRELOOP_RUNNER_STATE_DIR": str(directory), **env},
        )

        def stop() -> None:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

        stack.callback(stop)
        return proc

    workers = [port(), port()]
    for number in workers:
        start_process([sys.executable, __file__, "serve", str(number)])

    def wait_for(check: Any) -> None:
        for _ in range(300):
            if check():
                return
            time.sleep(0.1)
        raise AssertionError("timed out waiting for isolated worker")

    def ready(number: int) -> bool:
        with socket.socket() as sock:
            return sock.connect_ex(("127.0.0.1", number)) == 0

    wait_for(lambda: all(ready(n) for n in workers))

    def connect(number: int) -> subprocess.Popen[bytes]:
        proc = start_process(
            [os.environ["PRELOOP_TEST_MCP_BINARY"], "-test.run=^TestRunnerMCPSocket$"],
            PRELOOP_TEST_MCP_SOCKET=f"ws://127.0.0.1:{number}/api/v1/runners/{runner.id}/ws",
        )
        wait_for(lambda: online(crud_flow_runner.get_fresh(db, runner_id=runner.id)))
        return proc

    def disconnect(proc: subprocess.Popen[bytes]) -> None:
        assert proc.stdin
        proc.stdin.write(b"sleep\n")
        proc.stdin.flush()
        wait_for(
            lambda: not online(crud_flow_runner.get_fresh(db, runner_id=runner.id))
        )
        proc.stdin.write(b"wake\n")
        proc.stdin.flush()
        assert proc.wait(8) == 0

    proc = connect(workers[0])
    LocalHandler.rejected = secret
    try:
        assert not asyncio.run(scan_mcp_server_tools(servers[1].id, db, user=owner))
        assert "--ask-token" in (servers[1].last_error or "")
    finally:
        LocalHandler.rejected = None
    for s in servers:
        tools = asyncio.run(scan_mcp_server_tools(s.id, db, user=owner))
        assert [t.name for t in tools] == ["echo"], s.last_error
        config = crud_tool_configuration.create(
            db,
            config_in=schemas.ToolConfigurationCreate.model_validate(
                dict(
                    tool_name=s.name + "_echo",
                    upstream_name="echo",
                    tool_source="mcp",
                    mcp_server_id=str(s.id),
                    account_id=str(owner.account_id),
                    justification_mode="off",
                )
            ),
        )
        crud_tool_access_rule.create(
            db,
            obj_in=dict(
                account_id=owner.account_id,
                tool_configuration_id=config.id,
                condition_expression="true",
                condition_type="cel",
                action="allow",
            ),
        )
    client = stack.enter_context(httpx.Client(timeout=40, trust_env=False))

    def invoke(name: str = "", value: str = "demo", user: int = 0) -> str:
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call" if name else "tools/list",
            "params": {"name": name, "arguments": {"text": value}} if name else {},
        }
        reply = client.post(
            f"http://127.0.0.1:{workers[1]}/mcp/v1",
            json=request,
            headers={
                "Host": "localhost",
                "Authorization": "Bearer " + tokens[user],
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-11-25",
            },
        )
        assert secret not in reply.text
        assert reply.status_code == 200, reply.status_code
        return reply.text

    assert "local_echo" in invoke()
    for i in [1, 2]:
        assert "local_echo" not in invoke(user=i)
        assert "received-demo" not in invoke("local_echo", user=i)
    for name in ["local_echo", "loop_echo"]:
        result = invoke(name)
        assert "received-demo" in result, result[:400]
    address = "jane.doe@example.com"
    redacted = invoke("local_echo", f"mail {address}")
    assert "received-mail" in redacted and address not in redacted
    assert "received-" not in invoke("local_echo", "secret")
    crud_mcp_server.update(db, db_obj=servers[1], obj_in={"runner_shared": True})
    assert "loop_echo" in invoke(user=1)
    assert "received-shared" in invoke("loop_echo", "shared", user=1)
    assert "loop_echo" not in invoke(user=2)
    assert "received-shared" not in invoke("loop_echo", "shared", user=2)
    crud_mcp_server.update(db, db_obj=servers[1], obj_in={"runner_shared": False})
    assert "loop_echo" not in invoke(user=1)
    assert "received-revoked" not in invoke("loop_echo", "revoked", user=1)
    crud_tool_access_rule.create(
        db,
        obj_in=dict(
            account_id=owner.account_id,
            tool_configuration_id=config.id,
            condition_expression='args.text == "blocked"',
            condition_type="cel",
            action="deny",
            priority=-2,
        ),
    )
    assert "received-blocked" not in invoke("loop_echo", "blocked")
    assert calls == ["demo", "shared"]
    with ThreadPoolExecutor(4) as threads:
        now = time.monotonic()
        results = list(threads.map(lambda _: invoke("local_echo", "slow"), range(4)))
        assert all("received-slow" in value for value in results)
        assert time.monotonic() - now < 10
    from preloop.models.crud import crud_approval_request, crud_approval_workflow
    from preloop.services.approval_service import ApprovalService
    from preloop.models.db.session import get_async_session_factory

    workflow = crud_approval_workflow.create(
        db,
        account_id=str(owner.account_id),
        obj_in=dict(
            name="Review",
            approval_type="standard",
            blocking_wait_seconds=15,
            timeout_seconds=300,
        ),
    )
    crud_tool_access_rule.create(
        db,
        obj_in=dict(
            account_id=owner.account_id,
            tool_configuration_id=config.id,
            condition_expression='args.text == "held"',
            condition_type="cel",
            action="require_approval",
            priority=-1,
            approval_workflow_id=workflow.id,
        ),
    )

    def pending() -> Any:
        db.expire_all()
        return crud_approval_request.get_multi_by_account(
            db, account_id=owner.account_id, tool_name="loop_echo", limit=1
        )

    async def approve(request_id: UUID) -> None:
        async with get_async_session_factory()() as session:
            await ApprovalService(session, "http://127.0.0.1").approve_request(
                request_id, channel="console"
            )

    # A new endpoint on the very same socket invalidates a held approval,
    # including after a successful scan with the same tool names.
    with ThreadPoolExecutor(1) as pool:
        held = pool.submit(invoke, "loop_echo", "held")
        wait_for(lambda: pending() or held.done())
        request_id = pending()[0].id
        server = crud_mcp_server.get(db, id=servers[1].id, for_update=True)
        assert server
        revision = crud_mcp_server.replace_runner_settings(
            db, server, generation(key), "loop"
        )
        allowlist = directory / "runner.json.mcp"
        saved = json.loads(allowlist.read_text())
        entry = saved[str(server.id)]
        entry["url"] += "/updated"
        entry["revision"] = str(revision)
        entry["proof"] = hmac.new(
            key.encode(),
            f"mcp-v1/{runner.id}/{server.id}/loop/{revision}".encode(),
            "sha256",
        ).hexdigest()
        allowlist.write_text(json.dumps(saved))
        assert "received-demo" not in invoke("loop_echo")
        assert asyncio.run(scan_mcp_server_tools(server.id, db, user=owner))
        asyncio.run(approve(request_id))
        assert "received-held" not in held.result()
        assert "received-blocked" not in invoke("loop_echo", "blocked")
        assert calls == ["demo", "shared"]

    with ThreadPoolExecutor(1) as pool:
        held = pool.submit(invoke, "loop_echo", "held")
        wait_for(lambda: pending()[0].id != request_id or held.done())
        assert pending()[0].id != request_id
        request = pending()[0]
        disconnect(proc)
        asyncio.run(approve(request.id))
        result = held.result()
        assert "did not run" in result and "received-held" not in result, result[:400]
    now = time.monotonic()
    assert "loop_echo" in invoke()
    result = invoke("local_echo")
    assert "Laptop" in result and "did not run" in result, result[:400]
    assert time.monotonic() - now < 3
    proc = connect(workers[1])
    assert "received-demo" in invoke("local_echo")
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(invoke, "loop_echo", "interrupt")
        try:
            assert interrupted.wait(8)
            disconnect(proc)
            assert "may have run" in running.result()
        finally:
            release.set()
    proc = connect(workers[0])
    assert "received-resumed" in invoke("loop_echo", "resumed")
    disconnect(proc)
    assert calls == ["demo", "shared", "interrupt", "resumed"]
    audit = crud_audit_log.get_by_account(
        db,
        account_id=owner.account_id,
        start_date=start,
        end_date=datetime.now(UTC).replace(tzinfo=None),
        limit=200,
    )
    assert any(row.action == "tool_call" for row in audit), [
        row.action for row in audit
    ]
    assert any(row.action == "policy_allow" for row in audit)
    assert secret not in str([vars(row) for row in [runner, *servers, *audit, *tools]])
    for file in ("events", "frames"):
        captured = (directory / file).read_bytes()
        assert secret.encode() not in captured
        assert b"synthetic-child-stderr" not in captured
    # Inspect the complete disposable database without logging its contents.
    url = urlsplit(os.environ["DATABASE_URL"])
    dump = subprocess.run(
        [
            "pg_dump",
            "--data-only",
            "--no-password",
            "--host=127.0.0.1",
            f"--port={url.port or 5432}",
            f"--username={url.username or 'postgres'}",
            f"--dbname={url.path.lstrip('/')}",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    if secret.encode() in dump.stdout:
        raise AssertionError("Private value persisted")
    print("Runner MCP acceptance passed")


if __name__ == "__main__":
    if sys.argv[1:2] == ["child"]:
        print("diagnostic", flush=True)
        print("synthetic-child-stderr", file=sys.stderr, flush=True)

        def answer(line: str) -> None:
            if response := rpc(json.loads(line)):
                sys.stdout.write(json.dumps(response) + "\n")
                sys.stdout.flush()

        with ThreadPoolExecutor(4) as threads:
            for line in sys.stdin:
                threads.submit(answer, line)
    elif sys.argv[1:2] == ["serve"]:
        serve(int(sys.argv[2]))
    else:
        assert all(
            urlsplit(os.environ[k]).hostname == "127.0.0.1"
            for k in ["DATABASE_URL", "NATS_URL"]
        )
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            main(Path(temp), stack)
