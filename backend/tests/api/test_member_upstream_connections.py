"""Authenticated transports and the real outbound SDK against a synthetic peer."""

import json
from concurrent.futures import ThreadPoolExecutor
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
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
from preloop.models.crud import tool_sets, upstream_connections
from preloop.models.crud.upstream_mcp_oauth import crud_upstream_mcp_oauth
from preloop.utils.encryption import encrypt_value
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


@pytest.mark.parametrize("auth_type", ["bearer", "oauth"])
def test_authenticated_routes_never_use_discovery(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch, auth_type: str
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
                "auth_type": auth_type,
                "auth_config": {
                    "access_token" if auth_type == "oauth" else "token": "discovery"
                },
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
        inventory_row, inventory_key = crud.crud_api_key.issue(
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
        machines = [("key", machine.id, key), ("key", flow_row.id, flow)]
        for index in range(2):
            ref = str(uuid4())
            agent = models.ManagedAgent(
                account_id=account_id,
                agent_kind="custom",
                session_source_type="custom",
                session_source_id=ref,
                session_reference=ref,
                enrolled_via="runtime_session_token",
                last_seen_at=datetime.now(timezone.utc),
                lifecycle_updated_at=datetime.now(timezone.utc),
                owner_user_id=b.id,
                display_name=f"Runner {index}",
            )
            db.add(agent)
            db.flush()
            transport_key, transport = issue(
                f"Transport {index}",
                {
                    "managed_agent_id": str(agent.id),
                    "credential_kind": "managed_agent_durable",
                },
            )
            crud.crud_managed_agent_credential.create_for_agent(
                db,
                account_id=account_id,
                agent_id=agent.id,
                api_key_id=transport_key.id,
                created_by_user_id=a.id,
                name=f"Transport {index}",
            )
            machines.append(("agent", agent.id, transport))
        inventory_id = inventory_row.id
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
            preview = path + "/mode-change"
            assert client.get(preview, headers=bh).status_code == 403
            initial = client.get(preview, headers=ah).json()

            def check_holds(expected: list[str], methods: list[str | None]) -> None:
                """Hold all six callers on both routes, irrespective of grant type."""
                workflow_id = str(uuid4())
                decisions: list[str] = []
                holds: list[str] = []
                observed: list[str | None] = []

                async def rule(**kwargs: Any) -> tuple[str, str, str]:
                    """Apply one approval rule to all six callers."""
                    identity = kwargs["subject_context"]["upstream_identity"]
                    decisions.append(identity["source"])
                    observed.append(identity.get("credential_kind"))
                    return "require_approval", workflow_id, "Review echo"

                async def hold(**kwargs: Any) -> tuple[bool, str]:
                    """Refuse dispatch at the normal approval boundary."""
                    holds.append(kwargs["workflow_id"])
                    return False, "Approval required"

                with monkeypatch.context() as patch:
                    patch.setattr(
                        "preloop.services.policy_evaluator.evaluate_policy_async", rule
                    )
                    patch.setattr(
                        "preloop.services.approval_helper.require_approval", hold
                    )
                    for endpoint in ("/mcp", "/mcp/v1/sets/example"):
                        for credential in (
                            browser_a,
                            browser_b,
                            *(t for _, _, t in machines),
                        ):
                            assert rpc(client, endpoint, credential, "held")["isError"]
                assert decisions == expected * 2
                assert observed == methods * 2
                assert holds == [workflow_id] * 12

            # The inventory-only key cannot invoke tools in either mode.
            assert all(c["name"] != "Inventory" for c in initial["callers"])
            assert sorted(c["kind"] for c in initial["callers"]) == [
                "agent",
                "agent",
                "client",
                "key",
                "key",
                "member",
                "member",
            ]
            assert "discovery" not in json.dumps(initial)
            switch["expected_connection_review"] = initial["review"]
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
            if auth_type == "oauth":
                # Seed the results of two independent provider callbacks.
                assert (
                    client.put(
                        path + "/token", headers=ah, json={"token": "invalid"}
                    ).status_code
                    == 422
                )
                with Session(db_engine) as db:
                    server = upstream_connections.locked_server(
                        db, server_id, account_id
                    )
                    for user_id, value in [(admin_id, "A"), (member_id, "B")]:
                        grant = upstream_connections.owned(
                            db, server, {"user_id": user_id}, create=True
                        )
                        assert grant
                        grant.encrypted_config = encrypt_value(
                            json.dumps({"access_token": value})
                        )
                        grant.state = "connected"
                    db.commit()
                revision = switched.json()["grant_revision"]
                assert revision
                assert (
                    client.get("/api/v1/mcp-servers/catalog", headers=ah).headers[
                        "X-Preloop-Agent-Key-Header"
                    ]
                    == "1"
                )
                denied_route = path + f"/assignments/key/{inventory_id}"
                assert client.get(denied_route, headers=ah).status_code == 404
                assert (
                    client.put(
                        denied_route,
                        headers=ah,
                        json={"mode": "service", "token": "ignored"},
                    ).status_code
                    == 422
                )
                for kind, uid, credential in (machines[0], machines[-1]):
                    route = path + f"/assignments/{kind}/{uid}"
                    started = client.put(
                        route,
                        headers=ah,
                        json={"mode": "service", "expected_assignment_id": None},
                    )
                    assert started.status_code == 204
                    assert rpc(client, "/mcp", credential, "incomplete")["isError"]
                    previous = client.get(route, headers=ah).json()
                    assert previous["credential_kind"] == "oauth"
                    assert previous["id"] == started.headers["X-Assignment-Id"]
                    replaced = client.put(
                        route,
                        headers=ah,
                        json={
                            "mode": "service",
                            "token": "restricted-" + kind,
                            "expected_assignment_id": previous["id"],
                        },
                    )
                    assert replaced.status_code == 204
                    current = client.get(route, headers=ah).json()
                    assert current["credential_kind"] == "key"
                    assert current["id"] == replaced.headers["X-Assignment-Id"]
                    assert current["id"] != previous["id"]
                    for token in ("", " padded", "line\nbreak", "a\tb"):
                        invalid = client.put(
                            route,
                            headers=ah,
                            json={
                                "mode": "service",
                                "token": token,
                                "expected_assignment_id": current["id"],
                            },
                        )
                        assert invalid.status_code == 422
                        assert client.get(route, headers=ah).json() == current
                    stale = client.put(
                        route,
                        headers=ah,
                        json={
                            "mode": "service",
                            "expected_assignment_id": previous["id"],
                        },
                    )
                    assert stale.status_code == 409
                    assert client.get(route, headers=ah).json() == current
                    assert (
                        client.post(route + "/authorize-token", headers=ah).status_code
                        == 404
                    )
                assert not peer.calls
                # One OAuth service, one named member with explicit consent and
                # two dedicated keys coexist with discovery and both self grants.
                delegated = path + f"/assignments/key/{machines[1][1]}"
                assert (
                    client.put(
                        delegated,
                        headers=ah,
                        json={"mode": "member", "user_id": str(member_id)},
                    ).status_code
                    == 204
                )
                member_binding = client.get(delegated, headers=ah).json()
                assert rpc(client, "/mcp", flow, "waiting")["isError"]
                assert (
                    client.post(
                        path + "/consent/" + member_binding["id"], headers=bh
                    ).status_code
                    == 204
                )
                dedicated = path + f"/assignments/agent/{machines[2][1]}"
                assert (
                    client.put(
                        dedicated, headers=ah, json={"mode": "service"}
                    ).status_code
                    == 204
                )
                with Session(db_engine) as db:
                    server = upstream_connections.locked_server(
                        db, server_id, account_id
                    )
                    grant = upstream_connections.owned(
                        db, server, {"agent_id": machines[2][1]}
                    )
                    assert grant
                    grant.encrypted_config = encrypt_value(
                        json.dumps({"access_token": "service"})
                    )
                    grant.state = "confirmation_required"
                    grant.authorization_id = uuid4()
                    db.commit()
                assert rpc(client, "/mcp", machines[2][2], "waiting")["isError"]
                pending = client.get(dedicated, headers=ah).json()
                assert (
                    client.post(
                        dedicated + "/confirm",
                        headers=ah,
                        json={"authorization_id": pending["authorization_id"]},
                    ).status_code
                    == 204
                )
                assert not peer.calls
                for header in ("Authorization", "X-API-Key"):
                    if header != "Authorization":
                        saved = client.put(
                            server_path,
                            headers=ah,
                            json={
                                "agent_key_header": header,
                                "expected_grant_revision": revision,
                            },
                        )
                        assert saved.json()["agent_key_header"] == header
                        assert saved.json()["grant_revision"] != revision
                        assert (
                            client.put(
                                server_path,
                                headers=ah,
                                json={
                                    "agent_key_header": "X-Other",
                                    "expected_grant_revision": revision,
                                },
                            ).status_code
                            == 409
                        )
                        assert (
                            client.put(
                                route,
                                headers=ah,
                                json={
                                    "mode": "service",
                                    "token": "ignored",
                                    "expected_grant_revision": revision,
                                },
                            ).status_code
                            == 409
                        )
                    for credential, value, endpoint in [
                        (browser_a, "A", "/mcp"),
                        (machines[-1][2], "restricted-agent", "/mcp/v1/sets/example"),
                        (browser_b, "B", "/mcp/v1/sets/example"),
                        (key, "restricted-key", "/api/v1/tools/echo/exec"),
                        (flow, "B", "/mcp"),
                        (machines[2][2], "service", "/mcp/v1/sets/example"),
                    ]:
                        assert not rpc(client, endpoint, credential, "mixed")["isError"]
                        sent = [h for m, _, h in peer.calls if m == "tools/call"][-1]
                        custom = (
                            value.startswith("restricted-") and header == "X-API-Key"
                        )
                        assert sent.get("authorization") == (
                            None if custom else "Bearer " + value
                        )
                        assert sent.get("x-api-key") == (value if custom else None)
                check_holds(
                    [
                        "member",
                        "member",
                        "key_owned",
                        "assigned_member",
                        "agent_owned",
                        "agent_owned",
                    ],
                    [None, None, "key", None, None, "key"],
                )
                assert sum(m == "tools/call" for m, _, _ in peer.calls) == 12
                reviewed = client.get(preview, headers=ah).json()
                assert (
                    client.put(
                        delegated,
                        headers=ah,
                        json={"mode": "member", "user_id": str(member_id)},
                    ).status_code
                    == 204
                )
                next_binding = client.get(delegated, headers=ah).json()
                assert next_binding["id"] != member_binding["id"]
                assert (
                    client.post(
                        path + "/consent/" + member_binding["id"], headers=bh
                    ).status_code
                    == 404
                )
                assert rpc(client, "/mcp", flow, "waiting")["isError"]
                assert (
                    client.post(
                        path + "/consent/" + next_binding["id"], headers=bh
                    ).status_code
                    == 204
                )
                assert (
                    client.get(preview, headers=ah).json()["review"]
                    != reviewed["review"]
                )
                assert (
                    client.put(
                        server_path,
                        headers=ah,
                        json={
                            "url": "https://other.example.com",
                            "expected_connection_review": reviewed["review"],
                        },
                    ).status_code
                    == 409
                )
                # Replace a delegated flow with a service key on the same server.
                assert (
                    client.put(
                        delegated,
                        headers=ah,
                        json={"mode": "service", "token": "flow-service"},
                    ).status_code
                    == 204
                )
                assert not rpc(client, "/mcp", flow, "dedicated")["isError"]
                sent = [h for m, _, h in peer.calls if m == "tools/call"][-1]
                assert (
                    sent["x-api-key"] == "flow-service" and "authorization" not in sent
                )
                # A rejected custom key must never trigger OAuth recovery.
                peer.call_status = 401
                for attempt in ("reject", "retry"):
                    refused = rpc(client, "/mcp", key, attempt)
                    peer.call_status = 200
                    assert (
                        refused["structuredContent"]["code"]
                        == "upstream_reconnect_required"
                    )
                assert sum(m == "tools/call" for m, _, _ in peer.calls) == 14
                assert not rpc(client, "/mcp", browser_b, "B")["isError"]
                with Session(db_engine) as db:
                    discovery = crud_upstream_mcp_oauth.prepare(db, server_id)
                    assert discovery and discovery.config["access_token"] == "discovery"
                    audits = crud.crud_audit_log.get_by_account(
                        db, account_id=account_id, action="tool_call"
                    )
                    identities = [
                        a.details.get("upstream_identity", {}) for a in audits
                    ]
                    assert {
                        i["source"]
                        for i in identities
                        if i.get("credential_kind") == "key"
                    } == {"agent_owned", "key_owned"}
                    assert "restricted-" not in json.dumps(identities)
                return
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
            assert client.get(path + "/machines", headers=kh).status_code == 403
            for index, (kind, principal_id, credential) in enumerate(machines):
                route = path + f"/assignments/{kind}/{principal_id}"
                missing = rpc(client, "/mcp", credential, "blocked")
                assert missing["isError"]
                assert (
                    str(principal_id) in missing["structuredContent"]["assignment_url"]
                )
                secret = f"restricted-{index}"
                assert (
                    client.put(
                        route, headers=ah, json={"mode": "service", "token": secret}
                    ).status_code
                    == 204
                )
                # A stale empty editor cannot disconnect a newer assignment.
                assert (
                    client.put(
                        route,
                        headers=ah,
                        json={"mode": "unassigned", "expected_assignment_id": None},
                    ).status_code
                    == 409
                )
                for endpoint in ("/mcp", "/mcp/v1/sets/example"):
                    assert not rpc(client, endpoint, credential, kind)["isError"]
                    assert [
                        h["authorization"]
                        for m, _, h in peer.calls
                        if m == "tools/call"
                    ][-1] == "Bearer " + secret
                metadata = client.get(route, headers=ah).json()
                assert metadata["state"] == "connected" and metadata["last_used_at"]
                assert secret not in json.dumps(metadata)
            roster = client.get(path + "/machines", headers=ah).json()
            assert {r["principal_id"] for r in roster if r["mode"] == "service"} == {
                str(i) for _, i, _ in machines
            }
            assert len([r for r in peer.calls if r[0] == "tools/call"]) == 13
            assert client.get(preview, headers=ah).json()["grants"] == 6
            with Session(db_engine) as db:
                inventory = crud.crud_managed_agent.list_for_account(
                    db, account_id=str(account_id)
                )
                assert len(inventory["items"]) == 2
                for item in inventory["items"]:
                    scope: dict[str, Any] = {
                        "account_id": str(account_id),
                        "agent_id": str(item["id"]),
                    }
                    (credential_row,) = (
                        crud.crud_managed_agent_credential.list_for_agent(db, **scope)
                    )
                    assert credential_row["last_used_at"]
                    summary = crud.crud_managed_agent.get_summary_for_account(
                        db, **scope
                    )
                    lightweight = crud.crud_managed_agent.get_summary_for_account(
                        db, include_usage=False, **scope
                    )
                    assert lightweight and lightweight["last_request_at"]
                    assert lightweight["last_request_at"].tzinfo is None
                    aggregate = crud.crud_managed_agent.get_usage_aggregate_for_account(
                        db, **scope
                    )
                    for usage in (summary, item, aggregate):
                        assert usage and usage["total_requests"] == 2
                        assert usage["last_request_at"]
                        assert usage["estimated_cost"] == 0
                        assert usage["latest_model_alias"] is None
            check_holds(
                [
                    "member",
                    "member",
                    "key_owned",
                    "key_owned",
                    "agent_owned",
                    "agent_owned",
                ],
                [None] * 6,
            )
            assert sum(m == "tools/call" for m, _, _ in peer.calls) == 13
            peer.call_status = 401
            denied = rpc(client, "/mcp", key, "rejected")
            assert denied["structuredContent"]["code"] == "upstream_reconnect_required"
            peer.call_status = 200
            assert "connect_url" not in denied["structuredContent"]
            assert (
                rpc(client, "/mcp", key, "expired")["structuredContent"]["code"]
                == "upstream_reconnect_required"
            )
            assert sum(m == "tools/call" for m, _, _ in peer.calls) == 14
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
            previous = client.get(machine_path, headers=ah).json()["id"]
            assert (
                client.put(
                    machine_path,
                    headers=ah,
                    json={
                        "mode": "member",
                        "user_id": str(member_id),
                        "expected_assignment_id": previous,
                    },
                ).status_code
                == 204
            )
            assert (
                client.put(
                    machine_path,
                    headers=ah,
                    json={"mode": "unassigned", "expected_assignment_id": previous},
                ).status_code
                == 409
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
                identities = [
                    row.details["upstream_identity"]
                    for row in audits
                    if row.details and "upstream_identity" in row.details
                ]
                for kind, principal_id, _ in machines:
                    assert any(
                        i.get("source") == kind + "_owned"
                        and i["owner_kind"] == kind
                        and i["owner_id"] == str(principal_id)
                        and i["assignment_id"]
                        for i in identities
                    )
                assert {"none", "member", "assigned_member"} <= {
                    i["source"] for i in identities
                }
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
            # Purging the account detaches the committed MCP receipts.
            crud.crud_api_usage.delete_where_in(
                db, column="account_id", values=[account_id]
            )
            crud.crud_account.purge(db, account_id=str(account_id))


def test_personal_server_http(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Discover and call with authenticated identities against a synthetic peer."""
    from tests.models.crud.test_runner_share import _user

    monkeypatch.setenv("TESTING", "true")
    peer = Peer()
    install_peer(monkeypatch, peer)
    with Session(db_engine) as db:
        account = crud.crud_account.create(db, obj_in={"organization_name": "Example"})
        account_id = account.id
        outside_id = crud.crud_account.create(
            db, obj_in={"organization_name": "Another account"}
        ).id
        outside = _user(db, outside_id, "Outside")
        owner = _user(db, account_id, "Member")
        other = _user(db, account_id, "Other")
        admin = _user(db, account_id, "Admin")
        crud.crud_account.update(
            db, db_obj=account, obj_in={"primary_user_id": admin.id}
        )
        server = crud.crud_mcp_server.create(
            db,
            obj_in=dict(
                name="Reports",
                url="https://upstream.example.com/mcp",
                account_id=account_id,
                owner_user_id=owner.id,
                only_me=True,
                auth_type="bearer",
                auth_config={"token": "synthetic"},
            ),
        )
        crud.crud_mcp_tool.replace_inventory(
            db,
            server_id=server.id,
            tools=[
                dict(
                    name="echo",
                    description="Personal report",
                    discovered_at="2026-01-01",
                    input_schema={
                        "type": "object",
                        "properties": {"region": {"type": "string"}},
                    },
                )
            ],
        )

        def issue(label: str, context: dict[str, Any]) -> str:
            """Issue an actual key with the indicated trusted binding."""
            return crud.crud_api_key.issue(
                db,
                obj_in=dict(
                    account_id=account_id,
                    user_id=owner.id,
                    name=label,
                    scopes=["mcp:read", "mcp:write"],
                    context_data=context,
                ),
            )[1]

        personal = issue("Personal", {"interactive_member_id": str(owner.id)})
        shared = issue("Shared", {})
        browser, peer_browser, admin_browser, outside_browser = (
            create_access_token({"sub": str(u.id), "scopes": []})
            for u in (owner, other, admin, outside)
        )
        db.commit()

    app = create_app()
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """Run the same transport as the public route."""
        async with original(app), get_mcp_lifespan_manager():
            yield

    app.router.lifespan_context = lifespan
    try:
        with TestClient(app, base_url="http://localhost:8000") as client:
            for bearer, allowed in (
                (personal, True),
                (shared, False),
                (browser, True),
                (peer_browser, False),
                (admin_browser, False),
                (outside_browser, False),
            ):
                result = client.post(
                    "/mcp/v1",
                    headers={
                        "Authorization": "Bearer " + bearer,
                        "Accept": "application/json, text/event-stream",
                        "MCP-Protocol-Version": LATEST_MODERN_VERSION,
                        "Mcp-Method": "tools/list",
                    },
                    json={
                        "jsonrpc": "2.0",
                        "method": "tools/list",
                        "id": 1,
                        "params": {
                            "_meta": {
                                "io.modelcontextprotocol/protocolVersion": LATEST_MODERN_VERSION,
                                "io.modelcontextprotocol/clientInfo": {
                                    "name": "fixture",
                                    "version": "1",
                                },
                                "io.modelcontextprotocol/clientCapabilities": {},
                            }
                        },
                    },
                )
                assert result.status_code == 200
                assert ("Personal report" in result.text) == allowed
                before = sum(m == "tools/call" for m, _, _ in peer.calls)
                response = rpc(client, "/mcp/v1", bearer, "report")
                assert response["isError"] != allowed
                assert "synthetic" not in json.dumps(response)
                if not allowed:
                    for part in ("Reports", "Personal report", "upstream.example.com"):
                        assert part not in json.dumps(response)
                assert sum(m == "tools/call" for m, _, _ in peer.calls) == before + int(
                    allowed
                )
    finally:
        with Session(db_engine) as db:
            crud.crud_api_usage.delete_where_in(
                db, column="account_id", values=[account_id, outside_id]
            )
            crud.crud_account.purge(db, account_id=str(outside_id))
            crud.crud_account.purge(db, account_id=str(account_id))
