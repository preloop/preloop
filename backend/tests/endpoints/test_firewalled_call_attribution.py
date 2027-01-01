"""One firewalled call leaves one approval, in the session that made it.

An agent's permission hook reports a call to Preloop's own MCP server before
the tool firewall decides it. With native approvals off, the hook check used
to record an auto-approval for a call that a person then approved, and the
person's decision had no session because the durable credential names only the
agent. The session view therefore showed "Auto-approved without review".
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_runtime_session_activity
from preloop.services.approval_attribution import CallerAttribution, call_digest
from preloop.services.approval_helper import require_approval
from preloop.services.approval_service import ApprovalService
from tests.endpoints.test_agent_items_durable_credential import DurableWorld

pytestmark = pytest.mark.asyncio

ARGUMENTS = {"site": "docs.example.com"}


class FirewallWorld(DurableWorld):
    """An agent with approvals switched off and one tool behind the firewall."""

    def __init__(self, engine: Engine) -> None:
        super().__init__(engine)
        with Session(engine) as db:
            account = db.get(models.Account, self.account_id)
            assert account is not None
            account.meta_data = {
                "subject_governance": {
                    "account_defaults": {"native_tool_approvals": "off"}
                }
            }
            server = models.MCPServer(
                account_id=self.account_id,
                name="Example deploys",
                url="https://mcp.example.com/mcp",
                transport="http-streaming",
                auth_type="none",
                status="active",
            )
            db.add(server)
            db.flush()
            db.add(
                models.MCPTool(
                    mcp_server_id=server.id,
                    name="deploy_site",
                    input_schema={"type": "object"},
                    discovered_at=datetime.now(UTC).isoformat(),
                )
            )
            db.commit()
        self.session_id = self.open_session(current=True)

    def open_session(self, *, current: bool = False) -> uuid.UUID:
        """Open a runtime session, optionally as the agent's current one."""
        now = datetime.now(UTC).replace(tzinfo=None)
        with Session(self.engine) as db:
            agent = db.get(models.ManagedAgent, self.agent_id)
            assert agent
            native = f"session-{uuid.uuid4().hex[:10]}"
            if current:
                self.native = native
            row = models.RuntimeSession(
                account_id=self.account_id,
                session_source_type="claude_code",
                session_source_id=f"{agent.session_source_id}:{native}",
                runtime_principal_type=agent.session_source_type,
                runtime_principal_id=agent.session_source_id,
                started_at=now,
                last_activity_at=now,
            )
            db.add(row)
            db.flush()
            if current:
                agent = db.get(models.ManagedAgent, self.agent_id)
                assert agent is not None
                agent.runtime_session_id = row.id
            db.commit()
            return row.id

    def approvals(self) -> list[models.ApprovalRequest]:
        """Every approval request of the account."""
        with Session(self.engine) as db:
            rows = (
                db.query(models.ApprovalRequest)
                .filter(models.ApprovalRequest.account_id == self.account_id)
                .all()
            )
            db.expunge_all()
            return rows


@pytest.fixture
def quiet_delivery() -> Iterator[None]:
    """Create requests for real, without notifying anybody."""
    with (
        patch.object(ApprovalService, "send_notifications", AsyncMock()),
        patch.object(ApprovalService, "_broadcast_pending", AsyncMock()),
        patch.object(ApprovalService, "_broadcast_approval_update", AsyncMock()),
        patch(
            "preloop.services.approval_helper._deliver_question_in_band",
            AsyncMock(return_value=False),
        ),
    ):
        yield


@pytest_asyncio.fixture
async def world(
    approval_db_engine: Engine, quiet_delivery: None
) -> AsyncIterator[FirewallWorld]:
    """A committed account, because the app reads it on its own connections."""
    created = FirewallWorld(approval_db_engine)
    try:
        yield created
    finally:
        created.cleanup()


@pytest_asyncio.fixture
async def api() -> AsyncIterator[httpx.AsyncClient]:
    """The whole application over ASGI."""
    from preloop.api.app import create_app

    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        yield client


async def _hook(
    api: httpx.AsyncClient,
    world: FirewallWorld,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send what the agent's pre-tool hook sends."""
    response = await api.post(
        "/api/v1/agents/permission-check",
        json={
            "source": "claude_code",
            "session_id": world.native,
            "mcp_tool_use_id": "toolu_example",
            "hook_event_name": "PreToolUse",
            "tool_name": tool_name,
            "tool_input": arguments or ARGUMENTS,
        },
        headers=world.auth,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _report(world: FirewallWorld, session_id: uuid.UUID, **metadata: Any) -> None:
    """Store a hook report without going through the endpoint."""
    with Session(world.engine) as db:
        crud_runtime_session_activity.log_tool_call(
            db,
            account_id=world.account_id,
            runtime_session_id=session_id,
            server_name="claude_code",
            tool_name="mcp__preloop__deploy_site",
            status="allowed",
            metadata={
                "origin": "native_hook",
                "mcp_tool_use_id": "toolu_example",
                "managed_agent_id": str(world.agent_id),
                "call_digest": call_digest(world.account_id, ARGUMENTS),
                **metadata,
            },
        )


async def _ask(world: FirewallWorld, **overrides: Any) -> None:
    """Ask the firewall's question as the agent, without a session."""
    with Session(world.engine) as db:
        workflow = (
            db.query(models.ApprovalWorkflow)
            .filter(models.ApprovalWorkflow.account_id == world.account_id)
            .one()
        )
        workflow_id = str(workflow.id)
    await require_approval(
        **{
            "tool_name": "deploy_site",
            "tool_source": "mcp",
            "account_id": str(world.account_id),
            "arguments": dict(ARGUMENTS),
            "ctx": SimpleNamespace(
                request_context=SimpleNamespace(
                    meta={"claudecode/toolUseId": "toolu_example"}
                )
            ),
            "workflow_id": workflow_id,
            "caller_attribution": CallerAttribution(managed_agent_id=world.agent_id),
            "file_only": True,
            **overrides,
        }
    )


async def test_a_human_approved_call_shows_the_human_in_its_session(
    api: httpx.AsyncClient, world: FirewallWorld
) -> None:
    """The session lists the person's decision and nothing else for the call."""
    hook = await _hook(api, world, "mcp__preloop__deploy_site")
    assert hook["decision"] == "allow"
    assert world.approvals() == []

    call = asyncio.create_task(_ask(world, file_only=False))
    for _ in range(200):
        if rows := world.approvals():
            break
        await asyncio.sleep(0.05)
    (request,) = rows
    assert request.runtime_session_id == world.session_id
    with Session(world.engine) as db:
        stored = db.get(models.ApprovalRequest, request.id)
        assert stored is not None
        stored.status = "approved"
        stored.resolved_at = datetime.now(UTC).replace(tzinfo=None)
        stored.approved_by_user_id = world.user_id
        db.commit()
    await asyncio.wait_for(call, timeout=30)

    (decided,) = world.approvals()
    assert decided.status == "approved"
    assert decided.auto_approved_reason is None


@pytest.mark.parametrize(
    "tool_name", ["mcp__preloop__not_a_tool", "mcp__other__deploy_site", "Bash"]
)
async def test_a_call_that_skips_the_firewall_keeps_its_record(
    api: httpx.AsyncClient, world: FirewallWorld, tool_name: str
) -> None:
    """A server label alone never hides a call that nobody else decides."""
    hook = await _hook(api, world, tool_name)

    assert hook["decision"] == "allow"
    (request,) = world.approvals()
    assert request.auto_approved_reason == "native_tool_approvals_off"


async def test_a_builtin_tool_is_left_to_the_firewall(
    api: httpx.AsyncClient, world: FirewallWorld
) -> None:
    """Preloop's own tools take the same path as proxied ones."""
    hook = await _hook(api, world, "mcp__preloop__get_issue", {"issue": "1"})

    assert hook["decision"] == "allow"
    assert world.approvals() == []


async def test_same_arguments_without_call_identity_are_unlinked(
    world: FirewallWorld,
) -> None:
    """A recent matching report alone cannot authorize a session wake."""
    _report(world, world.session_id)
    await _ask(world, ctx=None)
    assert [row.runtime_session_id for row in world.approvals()] == [None]


async def test_failed_identity_lookup_preserves_the_approval(
    world: FirewallWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even a database error inside attribution leaves the outer transaction usable."""
    from sqlalchemy import text

    def broken_lookup(db: Session, **kwargs: Any) -> None:
        """Abort the lookup transaction as a PostgreSQL statement error would."""
        db.execute(text("SELECT 1 / 0"))

    monkeypatch.setattr(
        "preloop.services.mcp_approval_session.resolve_session", broken_lookup
    )
    await _ask(world)
    assert [row.runtime_session_id for row in world.approvals()] == [None]


async def test_justification_does_not_break_the_match(world: FirewallWorld) -> None:
    """The hook sees the justification that the firewall takes out."""
    sent = {**ARGUMENTS, "justification": "Release day"}
    _report(world, world.session_id, call_digest=call_digest(world.account_id, sent))

    await _ask(world, justification="Release day")

    assert [row.runtime_session_id for row in world.approvals()] == [world.session_id]


async def test_a_call_that_differs_in_a_secret_is_another_call(
    api: httpx.AsyncClient, world: FirewallWorld
) -> None:
    """Redacted hashes are equal here, but the session must not be borrowed."""
    reported = {**ARGUMENTS, "token": "example-one"}
    await _hook(api, world, "mcp__preloop__deploy_site", reported)

    await _ask(world, arguments={**ARGUMENTS, "token": "example-two"})
    assert [row.runtime_session_id for row in world.approvals()] == [None]

    await _ask(world, arguments=reported)
    assert world.session_id in [row.runtime_session_id for row in world.approvals()]
    with Session(world.engine) as db:
        (stored,) = (
            db.query(models.RuntimeSessionActivity.metadata_)
            .filter_by(account_id=world.account_id, activity_type="tool_call")
            .all()
        )
    assert "example-one" not in str(stored)


@pytest.mark.parametrize("case", ["two_sessions", "other_agent", "other_call", "none"])
async def test_an_uncertain_match_names_no_session(
    world: FirewallWorld, case: str
) -> None:
    """A wrong session would also apply that session's remembered approvals."""
    if case == "two_sessions":
        _report(world, world.session_id)
        _report(world, world.open_session())
    elif case == "other_agent":
        _report(world, world.session_id, managed_agent_id=str(uuid.uuid4()))
    elif case == "other_call":
        _report(world, world.session_id, call_digest="0" * 64)

    await _ask(world)

    assert [row.runtime_session_id for row in world.approvals()] == [None]


@pytest.mark.parametrize("item_kind", [None, "decide"])
async def test_a_session_stops_waiting_when_its_agent_has_gone(
    world: FirewallWorld, item_kind: str | None
) -> None:
    """The session chip and line read this state; a question still counts."""
    from preloop.models.crud.approval_request import mark_caller_stopped
    from preloop.models.db.session import get_async_db_session

    _report(world, world.session_id)
    await _ask(world)
    (request,) = world.approvals()

    def turn_state() -> str | None:
        with Session(world.engine) as db:
            row = db.get(models.RuntimeSession, world.session_id)
            assert row is not None
            return row.turn_state

    assert turn_state() == "waiting_for_approval"
    if item_kind:
        with Session(world.engine) as db:
            stored = db.get(models.ApprovalRequest, request.id)
            assert stored is not None
            stored.item_kind = item_kind
            db.commit()

    async with get_async_db_session() as db:
        assert await mark_caller_stopped(db, request.id) is not None

    assert turn_state() == ("waiting_for_approval" if item_kind else "working")
