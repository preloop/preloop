"""Agents calling a REST API service: the MCP transport to a real HTTP server."""

import base64
import gzip
import json
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_audit_log,
    crud_mcp_server,
)
from preloop.services.approval_service import ApprovalService
from tests.rest_api_upstream import SECRET, SPEC, Answer, Upstream, running_upstream

ROOT = "/api/v1/mcp-servers"
ALL = [
    "GET /v1/profiles",
    "POST /v1/profiles",
    "GET /v1/profiles/{id}",
    "DELETE /v1/profiles/{id}",
]


class Agent:
    """An MCP client with an API key of the account."""

    def __init__(self, http: TestClient, token: str, key_id: UUID) -> None:
        self.http = http
        self.key_id = key_id
        self.token = token

    def rpc(self, method: str, **params: Any) -> dict[str, Any]:
        """Send one stateless MCP request."""
        version = "2026-07-28"
        headers = {
            "Host": "localhost",
            "Authorization": "Bearer " + self.token,
            "MCP-Protocol-Version": version,
            "Mcp-Method": method,
            "Accept": "application/json, text/event-stream",
        }
        if "name" in params:
            headers["Mcp-Name"] = params["name"]
        prefix = "io.modelcontextprotocol/"
        params["_meta"] = {
            f"{prefix}protocolVersion": version,
            f"{prefix}clientInfo": {"name": "fixture", "version": "1"},
            f"{prefix}clientCapabilities": {},
        }
        response = self.http.post(
            "/mcp/v1",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        )
        assert response.status_code == 200, response.text
        if not response.headers["content-type"].startswith("text/event-stream"):
            answer: dict[str, Any] = response.json()
            return answer
        messages = [
            json.loads(line[5:])
            for line in response.text.splitlines()
            if line.startswith("data:")
        ]
        return next(m for m in messages if "result" in m or "error" in m)

    def tools(self) -> dict[str, dict[str, Any]]:
        """Tools by name."""
        return {t["name"]: t for t in self.rpc("tools/list")["result"]["tools"]}

    def call(self, name: str, **arguments: Any) -> tuple[str, bool]:
        """Text of the answer and whether it is an error."""
        result = self.rpc("tools/call", name=name, arguments=arguments)["result"]
        return result["content"][0]["text"], bool(result.get("isError"))


class AsyncView:
    """The test's session with the awaitable methods the policy code expects."""

    AWAITED = frozenset(
        "close commit delete execute flush get refresh rollback scalar scalars".split()
    )

    def __init__(self, db: Session) -> None:
        self.db = db

    async def run_sync(self, read: Callable[..., Any], *args: Any, **kw: Any) -> Any:
        """Run a function that takes a plain session."""
        return read(self.db, *args, **kw)

    def __getattr__(self, name: str) -> Any:
        method = getattr(self.db, name)
        if name not in self.AWAITED:
            return method

        async def call(*args: Any, **kw: Any) -> Any:
            return method(*args, **kw)

        return call


@pytest.fixture
def upstream(monkeypatch: pytest.MonkeyPatch) -> Iterator[Upstream]:
    """The example API on loopback, which the operator allowed."""
    monkeypatch.setattr(settings, "rest_api_allowed_cidrs", "127.0.0.0/8")
    with running_upstream() as running:
        yield running


@pytest.fixture
def agent(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Agent]:
    """An agent on the mounted transport, sharing the test transaction."""
    from preloop.models.db import session
    from preloop.services import (
        db_executor,
        dynamic_fastmcp,
        mcp_client_usage,
        mcp_http,
        policy_evaluator,
        tool_set_access,
    )

    account = crud_account.get(db_session, id=test_user.account_id)
    crud_account.update(
        db_session, db_obj=account, obj_in={"primary_user_id": test_user.id}
    )
    key, token = crud_api_key.issue(
        db_session,
        obj_in={
            "name": "Agent key",
            "account_id": test_user.account_id,
            "user_id": test_user.id,
            "scopes": ["mcp:read", "mcp:write"],
        },
    )
    connection = db_session.connection()

    def factory() -> Session:
        return Session(bind=connection, join_transaction_mode="create_savepoint")

    def get_db() -> Iterator[Session]:
        with factory() as db:
            yield db

    @asynccontextmanager
    async def get_async_db() -> AsyncIterator[AsyncView]:
        with factory() as db:
            yield AsyncView(db)

    monkeypatch.setattr(session, "get_async_db_session", get_async_db)

    def write_audit_inline(
        db_factory: Callable[[], Session],
        operation: Callable[..., None],
        *,
        priority: bool = False,
        allow_without_loop: bool = False,
        **fields: Any,
    ) -> None:
        with db_factory() as audit_db:
            operation(audit_db, **fields)

    monkeypatch.setattr(
        "preloop.services.audit.service.schedule_audit_write", write_audit_inline
    )
    # Background writes would race for the one connection of the test.
    for module in (db_executor, policy_evaluator):
        monkeypatch.setattr(module, "submit_off_loop", lambda operation: operation())
    monkeypatch.setattr(mcp_http, "get_db", get_db)
    monkeypatch.setattr(dynamic_fastmcp, "get_db", get_db)
    monkeypatch.setattr(db_executor, "get_db_session", get_db)
    for module in (session, tool_set_access):
        monkeypatch.setattr(module, "get_session_factory", lambda: factory)
    monkeypatch.setattr(mcp_client_usage, "get_session_factory", lambda: factory)
    monkeypatch.setattr(mcp_client_usage, "record_client_use", lambda *a, **kw: None)
    monkeypatch.setattr(mcp_http, "record_client_use", lambda *a, **kw: None)
    assert client.portal is not None
    with client.portal.wrap_async_context_manager(mcp_http.get_mcp_lifespan_manager()):
        yield Agent(client, token, key.id)


def publish(agent: Agent, upstream: Upstream, **values: Any) -> str:
    """Publish every operation and return the server ID."""
    content = json.dumps(SPEC)
    preview = agent.http.post(f"{ROOT}/rest-api/preview", json={"content": content})
    created = agent.http.post(
        f"{ROOT}/rest-api",
        json={
            "name": "Example CRM",
            "tool_prefix": "crm",
            "base_url": f"{upstream.url}/api",
            "auth_type": "bearer",
            "auth_config": {"token": SECRET},
            "read_only": False,
            "operations": ALL,
            "content": content,
            "spec_digest": preview.json()["digest"],
            **values,
        },
    )
    assert created.status_code == 201, created.text
    server_id: str = created.json()["server"]["id"]
    return server_id


def test_lists_and_calls_operations_like_mcp_tools(
    agent: Agent, upstream: Upstream, db_session: Session
) -> None:
    """Names, schemas and hints come from the document; arguments go to the API."""
    publish(agent, upstream)
    tools = agent.tools()
    names = {
        "crm_list_profiles": True,
        "crm_create_profile": False,
        "crm_get_profile": True,
        "crm_delete_profile": False,
    }
    assert {name: tools[name]["annotations"]["readOnlyHint"] for name in names} == names
    assert tools["crm_delete_profile"]["annotations"]["destructiveHint"] is True
    assert tools["crm_get_profile"]["inputSchema"]["required"] == ["id"]

    text, failed = agent.call("crm_get_profile", id="a/b?x=1#é")
    assert not failed, text
    # The identifier stays one path segment on the wire.
    (sent,) = upstream.calls
    assert sent["path"] == "/api/v1/profiles/a%2Fb%3Fx%3D1%23%C3%A9"
    assert json.loads(text) == {"path": sent["path"], "ok": True}
    assert sent["headers"]["authorization"] == f"Bearer {SECRET}"
    assert not [h for h in sent["headers"] if h.startswith("x-preloop")]

    # Some servers decode before they resolve dots, so a traversal is refused.
    text, failed = agent.call("crm_get_profile", id="a/../b")
    assert failed and "not a valid path value" in text
    assert len(upstream.calls) == 1

    size = next(iter(tools["crm_list_profiles"]["inputSchema"]["properties"]))
    agent.call("crm_list_profiles", **{size: 5})
    assert upstream.calls[-1]["path"] == "/api/v1/profiles?page%5Bsize%5D=5"

    body = tools["crm_create_profile"]["inputSchema"]["properties"]
    assert "body" in body or "name" in body
    fields = {"name": "Ada"}
    agent.call("crm_create_profile", **({"body": fields} if "body" in body else fields))
    assert upstream.calls[-1]["method"] == "POST"
    assert json.loads(upstream.calls[-1]["body"]) == fields

    db_session.expire_all()
    events = [vars(e) for e in crud_audit_log.get_multi(db_session, limit=200)]
    assert "crm_get_profile" in repr(events)
    assert SECRET not in repr(events)


def test_read_only_wins_over_every_rule(agent: Agent, upstream: Upstream) -> None:
    """The switch is checked when the request is sent, not when tools are listed."""
    server_id = publish(agent, upstream)
    assert not agent.call("crm_delete_profile", id="1")[1]
    rest = agent.http.get(f"{ROOT}/{server_id}/rest-api").json()
    saved = agent.http.put(
        f"{ROOT}/{server_id}/rest-api",
        json={"revision": rest["revision"], "operations": ALL, "read_only": True},
    )
    assert saved.status_code == 200, saved.text
    text, failed = agent.call("crm_delete_profile", id="1")
    assert failed and "read-only" in text
    assert not agent.call("crm_get_profile", id="1")[1]
    assert [c["method"] for c in upstream.calls] == ["DELETE", "GET"]


def configure(agent: Agent, server_id: str) -> str:
    """Create the configuration of ``crm_get_profile`` and return its ID."""
    config = agent.http.post(
        "/api/v1/tool-configurations",
        json={
            "tool_name": "crm_get_profile",
            "upstream_name": "get_profile",
            "tool_source": "mcp",
            "mcp_server_id": server_id,
            "is_enabled": True,
        },
    )
    assert config.status_code == 201, config.text
    config_id: str = config.json()["id"]
    return config_id


def add_rule(agent: Agent, config_id: str, **values: Any) -> None:
    """Add a rule for the record ``secret``."""
    rule = agent.http.post(
        f"/api/v1/tool-configurations/{config_id}/access-rules",
        json={
            "condition_type": "cel",
            "condition_expression": "args.id == 'secret'",
            **values,
        },
    )
    assert rule.status_code == 201, rule.text


def test_rules_and_tool_switches_apply(agent: Agent, upstream: Upstream) -> None:
    """A deny rule and a disabled tool stop the request in the gateway."""
    config_id = configure(agent, publish(agent, upstream))
    add_rule(agent, config_id, action="deny", description="Not this record")
    text, failed = agent.call("crm_get_profile", id="secret")
    assert failed and "Not this record" in text
    assert upstream.calls == []
    assert not agent.call("crm_get_profile", id="1")[1]
    assert len(upstream.calls) == 1
    off = agent.http.put(
        f"/api/v1/tool-configurations/{config_id}", json={"is_enabled": False}
    )
    assert off.status_code == 200, off.text
    assert "crm_get_profile" not in agent.tools()
    assert agent.call("crm_get_profile", id="1")[1]
    assert len(upstream.calls) == 1


@pytest.mark.parametrize("approved", [True, False])
def test_approval_holds_the_request(
    agent: Agent,
    upstream: Upstream,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    approved: bool,
) -> None:
    """The API sees the request only after a person approves it."""
    sent_before: list[int] = []

    async def decide(service: ApprovalService, row: models.ApprovalRequest) -> None:
        sent_before.append(len(upstream.calls))
        answer = service.approve_request if approved else service.decline_request
        await answer(row.id, user_id=test_user.id, channel="console")

    monkeypatch.setattr(ApprovalService, "_broadcast_pending", decide)
    for name in ("send_notifications", "_broadcast_approval_update"):
        monkeypatch.setattr(ApprovalService, name, AsyncMock())
    monkeypatch.setattr(
        "preloop.services.approval_summary.generate_approval_summary",
        AsyncMock(return_value=None),
    )
    config_id = configure(agent, publish(agent, upstream))
    workflow = models.ApprovalWorkflow(
        account_id=test_user.account_id,
        name="Record approval",
        approval_type="standard",
        approver_user_ids=[test_user.id],
    )
    db_session.add(workflow)
    db_session.commit()
    add_rule(
        agent,
        config_id,
        action="require_approval",
        approval_workflow_id=str(workflow.id),
    )
    text, failed = agent.call("crm_get_profile", id="secret")
    assert sent_before == [0], text
    assert failed is not approved, text
    assert len(upstream.calls) == int(approved)


BASIC = base64.b64encode(f"user:{SECRET}".encode()).decode()


@pytest.mark.parametrize(
    ("auth_type", "config", "header", "query"),
    [
        ("none", None, {}, ""),
        (
            "api_key",
            {"api_key": SECRET, "key_name": "X-Example-Key"},
            {"x-example-key": SECRET},
            "",
        ),
        (
            "api_key",
            {"api_key": SECRET, "key_name": "api_key", "key_in": "query"},
            {},
            f"?api_key={SECRET}",
        ),
        (
            "basic",
            {"username": "user", "password": SECRET},
            {"authorization": f"Basic {BASIC}"},
            "",
        ),
    ],
)
def test_credential_forms(
    agent: Agent,
    upstream: Upstream,
    auth_type: str,
    config: dict[str, str] | None,
    header: dict[str, str],
    query: str,
) -> None:
    """Every form reaches the API and is masked when the API repeats it."""
    publish(agent, upstream, auth_type=auth_type, auth_config=config)
    upstream.answers["/api/v1/profiles/1"] = Answer(
        body=json.dumps({"seen": [SECRET, BASIC]}).encode()
    )
    text, failed = agent.call("crm_get_profile", id="1")
    assert not failed, text
    (sent,) = upstream.calls
    assert sent["path"] == f"/api/v1/profiles/1{query}"
    assert header.items() <= sent["headers"].items()
    if "authorization" not in header:
        assert "authorization" not in sent["headers"]
    assert (SECRET in text) is (auth_type == "none")
    if auth_type == "basic":
        assert BASIC not in text


@pytest.mark.parametrize("auth_type", ["bearer", "basic"])
def test_members_use_their_own_credential(
    agent: Agent, upstream: Upstream, auth_type: str
) -> None:
    """Without a personal credential nothing is sent."""
    me: str = agent.http.get("/api/v1/auth/users/me").json()["id"]
    server_id = publish(
        agent,
        upstream,
        connection_mode="per_member",
        auth_type=auth_type,
        auth_config=None,
    )
    assert agent.call("crm_get_profile", id="1")[1]
    assert upstream.calls == []

    value = "member-key-1" if auth_type == "bearer" else "ada:member-key-1"
    saved = agent.http.put(
        f"/api/v1/upstream-connections/{server_id}/token", json={"token": value}
    )
    assert saved.status_code == 204, saved.text
    assigned = agent.http.put(
        f"/api/v1/upstream-connections/{server_id}/assignments/key/{agent.key_id}",
        json={"mode": "member", "user_id": me},
    )
    assert assigned.status_code == 204, assigned.text
    connection = f"/api/v1/upstream-connections/{server_id}"
    binding = agent.http.get(f"{connection}/assignments/key/{agent.key_id}").json()
    agreed = agent.http.post(f"{connection}/consent/{binding['id']}")
    assert agreed.status_code == 204, agreed.text
    text, failed = agent.call("crm_get_profile", id="1")
    assert not failed, text
    encoded = base64.b64encode(value.encode()).decode()
    assert upstream.calls[-1]["headers"]["authorization"] == (
        f"Bearer {value}" if auth_type == "bearer" else f"Basic {encoded}"
    )

    upstream.answers["/api/v1/profiles/1"] = Answer(status=401)
    text, failed = agent.call("crm_get_profile", id="1")
    assert failed
    sent = len(upstream.calls)
    # A rejected credential is not tried again until the member replaces it.
    assert agent.call("crm_get_profile", id="1")[1]
    assert len(upstream.calls) == sent


@pytest.mark.parametrize(
    ("answer", "expected", "failed"),
    [
        (Answer(status=302, headers={"Location": "/elsewhere"}), "redirect", True),
        (Answer(status=404, body=b'{"error":"none"}'), 'HTTP 404 Not Found\n{"e', True),
        (Answer(status=401), "credential", True),
        (Answer(status=204, body=b""), "HTTP 204", False),
        (Answer(body=b"x" * (1024 * 1024 + 1)), "larger than 1 MB", True),
        (
            Answer(
                body=gzip.compress(b"x" * 5_000_000),
                headers={"Content-Type": "text/plain", "Content-Encoding": "gzip"},
            ),
            "larger than 1 MB",
            True,
        ),
        (
            Answer(body=b"\x89PNG\xff", headers={"Content-Type": "image/png"}),
            "image/png",
            False,
        ),
        (Answer(drop=True), "", True),
    ],
)
def test_answers(
    agent: Agent, upstream: Upstream, answer: Answer, expected: str, failed: bool
) -> None:
    """Every unusual answer is described, and no request is repeated."""
    publish(agent, upstream)
    upstream.answers["/api/v1/profiles/1"] = answer
    text, is_error = agent.call("crm_get_profile", id="1")
    assert is_error is failed, text
    assert expected in text
    assert SECRET not in text
    assert len(upstream.calls) == 1


def test_a_lost_answer_to_a_write_is_not_repeated(
    agent: Agent, upstream: Upstream
) -> None:
    """The agent learns that the change may have happened."""
    publish(agent, upstream)
    upstream.answers["/api/v1/profiles/1"] = Answer(drop=True)
    text, failed = agent.call("crm_delete_profile", id="1")
    assert failed
    assert "outcome" in text.lower() or "may have been carried out" in text
    assert len(upstream.calls) == 1


def test_private_addresses_are_refused_when_sent(
    agent: Agent,
    upstream: Upstream,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The address is checked on every call, not only when it was saved."""
    server_id = publish(agent, upstream)
    monkeypatch.setattr(settings, "rest_api_allowed_cidrs", "")
    text, failed = agent.call("crm_get_profile", id="1")
    assert failed and "private network" in text
    assert upstream.calls == []
    db_session.expire_all()
    server = crud_mcp_server.get(db_session, id=UUID(server_id))
    assert server is not None and server.status == "active"
