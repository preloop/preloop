"""Authenticated transports and the real outbound SDK against a synthetic peer."""

import json
from concurrent.futures import ThreadPoolExecutor
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import httpx2 as httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp.types.version import LATEST_MODERN_VERSION
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from preloop.api.app import create_app
from preloop.api.auth.jwt import create_access_token
from preloop.models import crud, models
from preloop.models.crud import tool_sets
from preloop.services.mcp_http import get_mcp_lifespan_manager
from tests.services.test_mcp_outbound_protocol import Peer, install_peer


def rpc(client: TestClient, path: str, bearer: str, label: str) -> dict[str, Any]:
    """Exercise tool exec or the MCP HTTP/set entry point with the same caller."""
    headers = {"Authorization": "Bearer " + bearer}
    args: dict[str, Any] = {"region": label}
    name = "echo"
    if path.endswith("/discovery"):
        args = {"name": name, "arguments": args}
        name = "call_tool"
    if path.startswith("/api"):
        response = client.post(path, headers=headers, json=args)
    else:
        response = client.post(
            path,
            headers={
                **headers,
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": LATEST_MODERN_VERSION,
                "Mcp-Method": "tools/call",
                "Mcp-Name": name,
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": name,
                    "arguments": args,
                    "_meta": {
                        "io.modelcontextprotocol/protocolVersion": LATEST_MODERN_VERSION,
                        "io.modelcontextprotocol/clientInfo": {
                            "name": "fixture",
                            "version": "1",
                        },
                        "io.modelcontextprotocol/clientCapabilities": {},
                    },
                },
            },
        )
    assert response.status_code == 200
    if response.headers["content-type"].startswith("text/event-stream"):
        return json.loads(
            next(l[6:] for l in response.text.splitlines() if l.startswith("data: "))
        )["result"]
    return response.json()["result"]


def test_authenticated_routes_never_use_discovery(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Interleave real member calls, including a key, scoped URL, REST and flow."""
    monkeypatch.setenv("PRELOOP_DISABLE_TELEMETRY", "true")
    monkeypatch.setenv("TESTING", "true")
    peer = Peer()
    install_peer(monkeypatch, peer)
    with Session(db_engine) as db:
        account = crud.crud_account.create(
            db, obj_in={"organization_name": "Example workspace"}
        )
        account_id = account.id
        people = [
            crud.crud_user.create(
                db,
                obj_in={
                    "username": str(uuid4()),
                    "email": f"{uuid4()}@example.com",
                    "hashed_password": "unused",
                    "account_id": account_id,
                    "email_verified": True,
                },
            )
            for _ in range(2)
        ]
        a, b = people
        crud.crud_account.update(db, db_obj=account, obj_in={"primary_user_id": a.id})
        server = crud.crud_mcp_server.create(
            db,
            obj_in={
                "account_id": account_id,
                "name": "Example",
                "url": "https://upstream.example.com/mcp",
                "auth_type": "bearer",
                "auth_config": {"token": "discovery"},
            },
        )
        server_id = server.id
        crud.crud_mcp_tool.replace_inventory(
            db,
            server_id=server_id,
            tools=[
                {
                    "name": "echo",
                    "description": "Echo",
                    "input_schema": {
                        "type": "object",
                        "properties": {"region": {"type": "string"}},
                    },
                    "discovered_at": "2026-01-01",
                }
            ],
        )
        tool_sets.save(
            db,
            account_id,
            a.id,
            None,
            name="Example",
            slug="example",
            description="",
            enabled=True,
            include_builtins=False,
            members={(server_id, "echo")},
        )
        browser_a, browser_b = (
            create_access_token({"sub": str(member.id), "scopes": []})
            for member in people
        )

        def issue(label: str, context: dict[str, Any]) -> tuple[models.ApiKey, str]:
            return crud.crud_api_key.issue(
                db,
                obj_in={
                    "account_id": account_id,
                    "user_id": b.id,
                    "name": label,
                    "scopes": ["mcp:read", "mcp:write"],
                    "context_data": context,
                },
            )

        personal_row, personal = issue("Personal", {"interactive_member_id": str(b.id)})
        machine, key = issue("Worker", {})
        _, inventory_key = crud.crud_api_key.issue(
            db,
            obj_in={
                "account_id": account_id,
                "user_id": b.id,
                "name": "Inventory",
                "scopes": ["view_mcp_servers"],
            },
        )
        flow_row, flow = issue(
            "Flow", {"flow_execution_id": str(uuid4()), "allowed_mcp_tools": ["echo"]}
        )
        machine_id, member_id, admin_id = machine.id, b.id, a.id
        personal_id = personal_row.id
        flow_id = flow_row.id
    app = create_app()
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with original(app), get_mcp_lifespan_manager():
            yield

    app.router.lifespan_context = lifespan
    try:
        with TestClient(app, base_url="http://localhost:8000") as client:
            ah = {"Authorization": "Bearer " + browser_a}
            bh = {"Authorization": "Bearer " + browser_b}
            kh = {"Authorization": "Bearer " + key}
            path = "/api/v1/upstream-connections/" + str(server_id)
            server_path = "/api/v1/mcp-servers/" + str(server_id)
            switch = {"connection_mode": "per_member"}
            assert client.put(server_path, headers=bh, json=switch).status_code == 403
            switched = client.put(server_path, headers=ah, json=switch)
            assert switched.status_code == 200
            assert switched.json()["member_connection_state"] == "disconnected"
            assert (
                client.put(
                    path + "/token", headers=kh, json={"token": "unwanted"}
                ).status_code
                == 403
            )
            for endpoint, token in [
                ("/mcp", personal),
                ("/mcp/v1/sets/example", personal),
                ("/mcp/v1/sets/example/discovery", personal),
            ]:
                result = rpc(client, endpoint, token, "missing")
                assert (
                    result["isError"]
                    and result["structuredContent"]["code"]
                    == "upstream_sign_in_required"
                )
                assert str(server_id) in result["structuredContent"]["connect_url"]
            assert not peer.calls
            assert (
                client.put(path + "/token", headers=ah, json={"token": "A"}).status_code
                == 204
            )
            for headers, expected in [(ah, "connected"), (bh, "disconnected")]:
                listed = client.get("/api/v1/mcp-servers", headers=headers).json()
                detail = client.get(server_path, headers=headers).json()
                for row in [
                    next(s for s in listed if s["id"] == str(server_id)),
                    detail,
                ]:
                    assert row["member_connection_state"] == expected
                    assert row["connection_state"] is None
            assert (
                client.put(path + "/token", headers=bh, json={"token": "B"}).status_code
                == 204
            )
            # The key owner is connected, but the key needs its own assignment.
            inventory_headers = {"Authorization": "Bearer " + inventory_key}
            for endpoint in ["/api/v1/mcp-servers", server_path]:
                response = client.get(endpoint, headers=inventory_headers)
                assert response.status_code == 200
                data = response.json()
                row = data[0] if isinstance(data, list) else data
                assert row["id"] == str(server_id)
                assert row["member_connection_state"] is None
            with ThreadPoolExecutor(4) as executor:
                futures = [
                    executor.submit(rpc, client, endpoint, token, label)
                    for endpoint, token, label in [
                        ("/mcp", browser_a, "A"),
                        ("/mcp/sets/example", personal, "B"),
                        ("/api/v1/tools/echo/exec", browser_b, "B"),
                        ("/mcp/v1", browser_a, "A"),
                        ("/mcp/v1/sets/example/discovery", personal, "B"),
                    ]
                ]
                for future in futures:
                    assert not future.result()["isError"]
            requests = [
                (body["params"]["arguments"]["region"], headers["authorization"])
                for method, body, headers in peer.calls
                if method == "tools/call"
            ]
            assert sorted(requests) == [
                ("A", "Bearer A"),
                ("A", "Bearer A"),
                ("B", "Bearer B"),
                ("B", "Bearer B"),
                ("B", "Bearer B"),
            ]
            assert {headers["authorization"] for _, _, headers in peer.calls} == {
                "Bearer A",
                "Bearer B",
            }
            # Ordinary keys require assignments even for connected owners.
            for endpoint, token, key_id in [
                ("/api/v1/tools/echo/exec", key, machine_id),
                ("/mcp/v1", key, machine_id),
                ("/mcp/v1", flow, flow_id),
            ]:
                result = rpc(client, endpoint, token, "unassigned")
                assert result["isError"]
                details = result["structuredContent"]
                assert details["code"] == "upstream_assignment_required"
                assert details["assignment_url"].endswith(
                    f"/console/settings/api-keys/{key_id}?assign={server_id}"
                )
                assert "connect_url" not in details
            assert len([r for r in peer.calls if r[0] == "tools/call"]) == 5
            # Rotating discovery credentials leaves personal authority intact.
            assert (
                client.put(
                    server_path,
                    headers=ah,
                    json={"auth_config": {"token": "new-discovery"}},
                ).status_code
                == 200
            )
            assert not rpc(client, "/mcp", personal, "B")["isError"]
            peer.call_status = 401
            assert rpc(client, "/mcp", personal, "rejected")["isError"]
            peer.call_status = 200
            assert (
                rpc(client, "/mcp", personal, "expired")["structuredContent"]["code"]
                == "upstream_reconnect_required"
            )
            assert not rpc(client, "/mcp", browser_a, "A")["isError"]
            assert (
                client.get(server_path, headers=bh).json()["member_connection_state"]
                == "reconnect_required"
            )
            assert (
                client.put(path + "/token", headers=bh, json={"token": "B"}).status_code
                == 204
            )
            personal_path = path + "/assignments/key/" + str(personal_id)
            assert client.get(personal_path, headers=ah).json()["mode"] == "personal"
            for mode in ("service", "unassigned"):
                assert (
                    client.put(
                        personal_path, headers=ah, json={"mode": mode}
                    ).status_code
                    == 422
                )
            assert not rpc(client, "/mcp", personal, "B")["isError"]
            assert [h["authorization"] for m, _, h in peer.calls if m == "tools/call"][
                -1
            ] == "Bearer B"
            machine_path = path + "/assignments/key/" + str(machine_id)
            assert (
                client.put(
                    machine_path,
                    headers=ah,
                    json={"mode": "member", "user_id": str(member_id)},
                ).status_code
                == 204
            )
            pending = rpc(client, "/mcp", key, "pending")
            assert pending["isError"]
            assert pending["structuredContent"]["code"] == "upstream_consent_required"
            assignment = client.get(machine_path, headers=ah).json()
            consent = path + "/consent/" + assignment["id"]
            assert client.post(consent, headers=ah).status_code == 404
            assert client.post(consent, headers=bh).status_code == 204
            assert not rpc(client, "/mcp", key, "B")["isError"]
            assert (
                client.put(
                    machine_path,
                    headers=ah,
                    json={"mode": "service", "token": "service"},
                ).status_code
                == 204
            )
            assert not rpc(client, "/mcp", key, "service")["isError"]
            assert [h["authorization"] for m, _, h in peer.calls if m == "tools/call"][
                -2:
            ] == ["Bearer B", "Bearer service"]
            assert (
                client.delete(
                    path + "/members/" + str(member_id), headers=ah
                ).status_code
                == 204
            )
            revoked = rpc(client, "/mcp", personal, "revoked")
            assert revoked["isError"]
            assert revoked["structuredContent"]["code"] == "upstream_reconnect_required"
            assert (
                client.put(
                    server_path, headers=ah, json={"connection_mode": "shared"}
                ).status_code
                == 422
            )
            with Session(db_engine) as db:
                from preloop.services.policy.loader import (
                    PolicyApplier,
                    export_current_policy,
                )

                document = export_current_policy(
                    db, account_id, include_credentials=True
                )
                (exported,) = document.mcp_servers
                assert exported.connection_mode == "per_member"
                assert exported.auth_config == {"redacted": True}
                assert (
                    PolicyApplier(db, account_id, actor_id=admin_id)
                    .apply(document)
                    .success
                )
                audits = (
                    db.query(models.AuditLog)
                    .filter_by(account_id=account_id, action="tool_call")
                    .all()
                )
                assert any(
                    row.details.get("upstream_identity", {}).get("state")
                    == "sign_in_required"
                    for row in audits
                )
                assert any(
                    row.details.get("upstream_identity", {}).get("state")
                    == "consent_required"
                    for row in audits
                )
                logged = json.dumps([row.details for row in audits])
                for secret in ("Bearer ", "new-discovery", "unwanted"):
                    assert secret not in logged
            # Raw OAuth credentials cannot replace existing member grants.
            rejected = client.put(
                server_path,
                headers=ah,
                json={
                    "auth_type": "oauth",
                    "connection_mode": "shared",
                    "auth_config": {"access_token": "replacement"},
                },
            )
            assert rejected.status_code == 422
            assert "OAuth" in rejected.json()["detail"]
            assert not rpc(client, "/mcp", browser_a, "A")["isError"]
            # A shared call is already opening its session when the admin
            # switches modes. No tools/call may leave with the old credential.
            assert (
                client.put(
                    server_path,
                    headers=ah,
                    json={
                        "connection_mode": "shared",
                        "auth_config": {"token": "explicit-shared"},
                    },
                ).status_code
                == 200
            )
            respond = peer.respond

            def switch_before_dispatch(request: httpx.Request) -> httpx.Response:
                response = respond(request)
                if (
                    request.method == "POST"
                    and json.loads(request.content)["method"] == "tools/list"
                ):
                    with Session(db_engine) as db:
                        server = crud.crud_mcp_server.get(
                            db, id=server_id, account_id=str(account_id)
                        )
                        crud.crud_mcp_server.update(
                            db, db_obj=server, obj_in={"connection_mode": "per_member"}
                        )
                return response

            monkeypatch.setattr(peer, "respond", switch_before_dispatch)
            prior = sum(method == "tools/call" for method, _, _ in peer.calls)
            assert rpc(client, "/mcp", browser_a, "changed")["isError"]
            assert sum(method == "tools/call" for method, _, _ in peer.calls) == prior
    finally:
        with Session(db_engine) as db:
            crud.crud_account.purge(db, account_id=str(account_id))
