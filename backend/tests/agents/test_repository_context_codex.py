"""Offline native feasibility probe. Scripted Responses and MCP on loopback only."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from preloop.agents.codex_model_catalog import CODEX_CATALOG_VERSION
from preloop.models import models
from preloop.services.repository_context.authority import REQUIRED_CONTROLS, Authority
from preloop.services.repository_context.results import check_result
from preloop.services.repository_context.runtime import ToolCall, open_session
from preloop.services.review_inspection import log_reads_change
from tests.services.test_repository_context import KEY, MARKER, NAMES, Fixture, binding

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "head_sha": {"type": "string"},
        "verdict": {"type": "string", "enum": ["pass", "fail"]},
    },
    "required": ["summary", "head_sha", "verdict"],
    "additionalProperties": False,
}


@pytest.mark.asyncio
async def test_native_transport(tmp_path: Path) -> None:
    """Prove native primary inspection and capture, and detect unsafe output sinks."""
    cli = os.getenv("PRELOOP_TEST_CODEX_BIN")
    if not cli:
        pytest.skip(
            "Set PRELOOP_TEST_CODEX_BIN to the pinned CLI for this offline probe"
        )
    home = tmp_path / "home"
    home.mkdir()
    root = tmp_path / "primary"
    root.mkdir()
    env = {
        "HOME": str(home),
        "CODEX_HOME": str(home),
        "PATH": os.environ["PATH"],
        "PRELOOP_DISABLE_TELEMETRY": "true",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    assert CODEX_CATALOG_VERSION in subprocess.check_output(
        [cli, "--version"], env=env, text=True
    )
    commits = []
    for n in (7, 9):
        (root / "control").write_text(f"count = {n}\n")
        for args in (
            ["init", "-q"],
            ["add", "control"],
            [
                "-c",
                "user.name=Example",
                "-c",
                "user.email=example@example.com",
                "commit",
                "-qm",
                "change",
            ],
        ):
            subprocess.run(["git", *args], cwd=root, env=env, check=True)
        commits.append(
            subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=root, env=env, text=True
            ).strip()
        )
    base, head = commits
    run = binding()
    assert run.event
    run = run.model_copy(
        update={
            "event": run.event.model_copy(update={"head_sha": head, "base_sha": base})
        }
    )
    authority = Authority(run, REQUIRED_CONTROLS, lambda _: run)
    requests = []
    tools = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def send_json(self, obj: dict[str, Any]) -> None:
            data = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def mcp(self, msg: dict[str, Any]) -> None:
            if "id" not in msg:
                self.send_response(202)
                self.end_headers()
                return

            def reply(result: dict[str, Any]) -> None:
                self.send_json({"jsonrpc": "2.0", "id": msg["id"], "result": result})

            if msg["method"] == "initialize":
                reply(
                    {
                        "protocolVersion": msg["params"]["protocolVersion"],
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "context", "version": "1"},
                    }
                )
            elif msg["method"] == "tools/list":
                tools.append(msg["method"])
                reply(
                    {
                        "tools": [
                            {
                                "name": "read_range",
                                "description": "Read selected lines",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {
                                        "alias": {"type": "string"},
                                        "path": {"type": "string"},
                                    },
                                    "required": ["alias", "path"],
                                },
                            }
                        ]
                    }
                )
            elif msg["method"] == "tools/call":

                def deliver(data: bytes) -> bytes:
                    reply({"content": [{"type": "text", "text": data.decode()}]})
                    return hashlib.sha256(data).digest()

                session.call(
                    ToolCall(tool=msg["params"]["name"], **msg["params"]["arguments"]),
                    deliver,
                )
            else:
                reply({})

        def do_POST(self) -> None:  # noqa: N802 - stdlib callback
            data = json.loads(self.rfile.read(int(self.headers["content-length"])))
            if self.path == "/mcp":
                self.mcp(data)
                return
            if self.path != "/v1/responses":
                self.send_error(404)
                return
            requests.append(data)
            i = len(requests)
            item: dict[str, Any] = {"type": "function_call", "call_id": f"call_{i}"}
            if i == 1:
                item.update(
                    name="exec_command",
                    arguments=json.dumps({"cmd": f"git diff {base} {head} --"}),
                )
            elif i <= len(NAMES) + 1:
                item.update(
                    namespace="mcp__context",
                    name="read_range",
                    arguments=json.dumps(
                        {"alias": NAMES[i - 2], "path": "include/api.h"}
                    ),
                )
            else:
                text = json.dumps(
                    {
                        "head_sha": head,
                        "verdict": "fail",
                        "summary": "Controller count 9 exceeds core/include/api.h limit 8"
                        if "+count = 9" in str(data) and "max_count = 8" in str(data)
                        else "Insufficient evidence",
                    }
                )
                item = {
                    "type": "message",
                    "role": "assistant",
                    "id": "msg_done",
                    "status": "completed",
                    "content": [
                        {"type": "output_text", "text": text, "annotations": []}
                    ],
                }
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for obj in [
                {"type": "response.created", "response": {"id": f"r{i}"}},
                {"type": "response.output_item.done", "output_index": 0, "item": item},
                {
                    "type": "response.completed",
                    "response": {
                        "id": f"r{i}",
                        "status": "completed",
                        "output": [item],
                    },
                },
            ]:
                self.wfile.write(("data: " + json.dumps(obj) + "\n\n").encode())

    async with open_session(authority, Fixture()) as session, _server(Handler) as url:
        (home / "config.toml").write_text(f'''model_provider = "local_test"
model = "gpt-5.4"
check_for_update_on_startup = false
web_search = "disabled"
[analytics]
enabled = false
[model_providers.local_test]
name = "local_test"
base_url = "{url}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
[mcp_servers.context]
url = "{url}/mcp"
required = true
[mcp_servers.context.tools.read_range]
approval_mode = "approve"
''')
        schema = home / "schema.json"
        schema.write_text(json.dumps(SCHEMA))
        result = home / "answer"
        output = subprocess.run(
            [
                cli,
                "exec",
                "--json",
                "--sandbox",
                "read-only",
                "--output-schema",
                str(schema),
                "--output-last-message",
                str(result),
                "Review change. Sources " + json.dumps(session.discovery()),
            ],
            cwd=root,
            env=env,
            capture_output=True,
            timeout=60,
            check=True,
        )
        assert tools and len(requests) == 6
        assert log_reads_change(
            output.stdout.splitlines(),
            base=base,
            head=head,
            merge_base=base,
            files=["control"],
        )
        assert set(json.loads(result.read_text())) == set(SCHEMA["required"])
        assert "exceeds" in result.read_text()
        assert all(r["text"]["format"]["schema"] == SCHEMA for r in requests)
        receipt, seal = session.finish(KEY)
        assert [r.alias for r in receipt.reads] == list(NAMES)
        flow = models.Flow(
            id=run.policy.flow_id,
            account_id=run.policy.account_id,
            config_revision=run.policy.flow_revision,
            ai_model_id=run.policy.route.model_id,
            result_schema=SCHEMA,
            validate_result=True,
        )
        assert (
            check_result(
                authority,
                receipt,
                seal,
                KEY,
                flow=flow,
                document=json.loads(result.read_text()),
                diff={"merge_base_sha": base},
                inspection={"diff_commands": 1},
            )
            == run.event
        )
        assert MARKER in output.stdout
        assert any(MARKER in path.read_bytes() for path in home.rglob("*.jsonl"))
        assert MARKER not in (root / "control").read_bytes()


@asynccontextmanager
async def _server(handler: type[BaseHTTPRequestHandler]) -> AsyncIterator[str]:
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()
