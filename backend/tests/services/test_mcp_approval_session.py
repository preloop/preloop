"""Only the enrolled conversation may receive a handed-off MCP result."""

from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from fastmcp import Client, Context, FastMCP
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_runtime_session_activity
from preloop.models.db.session import SyncApprovalSession
from preloop.services import approval_wake as wake
from preloop.services.approval_attribution import call_digest
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.initialize_mcp import _can_poll_approval
from preloop.services.mcp_approval_session import resolve_session
from tests.continuation_helpers import agent, approval, session


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["codex", "claude_code"])
async def test_exact_conversation(
    db_session: Session, test_user: models.User, kind: str
) -> None:
    """The same proof is required at creation and pickup, even after key rotation."""
    db = db_session
    owner = agent(db, test_user, agent_kind=kind, session_source_type=kind)
    asker = session(
        db,
        owner,
        session_source_type=kind,
        runtime_principal_type=kind,
        session_source_id=f"{owner.session_source_id}:asking",
        ended_at=None,
    )
    other = agent(db, test_user, agent_kind=kind, session_source_type=kind)
    session(
        db,
        other,
        session_source_type=kind,
        runtime_principal_type=kind,
        session_source_id=f"{other.session_source_id}:foreign",
        ended_at=None,
    )
    row = approval(
        db, asker, owner, tool_args={}, rule_context={"mcp_execution": "poll"}
    )
    meta = (
        {"threadId": "asking"}
        if kind == "codex"
        else {"claudecode/toolUseId": "toolu_example"}
    )
    name = "get_approval_status"
    arguments = {"request_id": str(row.id)}

    def hook(asked: models.RuntimeSession) -> None:
        crud_runtime_session_activity.log_tool_call(
            db,
            account_id=owner.account_id,
            runtime_session_id=asked.id,
            server_name="preloop",
            tool_name=f"mcp__preloop__{name}",
            status="allowed",
            metadata={
                "origin": "native_hook",
                "managed_agent_id": str(owner.id),
                "call_digest": call_digest(owner.account_id, arguments),
                "mcp_tool_use_id": "toolu_example",
            },
            commit=False,
        )

    hook(asker)

    def resolve(fields: dict[str, str]) -> object:
        return resolve_session(
            db,
            account_id=str(owner.account_id),
            managed_agent_id=owner.id,
            meta=fields,
            tool_name=name,
            arguments=arguments,
        )

    assert resolve(meta) == asker.id
    assert resolve({}) is None
    assert resolve({"threadId": "foreign"}) is None
    assert resolve({"claudecode/toolUseId": "toolu_other"}) is None
    assert (
        resolve({"threadId": "asking", "claudecode/toolUseId": "toolu_example"}) is None
    )
    assert (
        resolve_session(
            db,
            account_id=str(uuid4()),
            managed_agent_id=owner.id,
            meta=meta,
            tool_name=name,
            arguments=arguments,
        )
        is None
    )
    caller = UserContext(
        user_id=str(test_user.id),
        username="member",
        account_id=str(owner.account_id),
        managed_agent_id=str(owner.id),
        api_key_id=str(uuid4()),
        runtime_session_id=None,
    )
    ctx = SimpleNamespace(request_context=SimpleNamespace(meta=meta))
    adapter = cast(AsyncSession, SyncApprovalSession(db))
    server = FastMCP("Approval poll")

    @server.tool()
    async def get_approval_status(request_id: str, ctx: Context) -> bool:
        """Exercise the actual tools/call metadata boundary."""
        return request_id == str(row.id) and await _can_poll_approval(
            adapter, caller, row, ctx=ctx
        )

    async with Client(server) as client:
        for fields, expected in [
            (meta, True),
            ({}, False),
            ({"threadId": "foreign"}, False),
        ]:
            answer = await client.call_tool(name, arguments, meta=fields)
            assert answer.data is expected

    assert not await _can_poll_approval(adapter, caller, row, ctx=SimpleNamespace())
    caller.runtime_session_id = str(uuid4())
    assert not await _can_poll_approval(adapter, caller, row, ctx=ctx)
    caller.runtime_session_id = None
    caller.managed_agent_id = str(other.id)
    assert not await _can_poll_approval(adapter, caller, row, ctx=ctx)
    if kind == "claude_code":
        hook(session(db, owner, ended_at=None))
        assert resolve(meta) is None
    owner.lifecycle_state = "decommissioned"
    assert resolve(meta) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["codex", "claude_code"])
async def test_linked_conversation_can_register_a_webhook(
    db_session: Session, test_user: models.User, kind: str
) -> None:
    """A durable key has no session, so the harness metadata proves it instead."""
    db = db_session
    owner = agent(db, test_user, agent_kind=kind, session_source_type=kind)
    asker, other = (
        session(
            db,
            owner,
            session_source_type=kind,
            runtime_principal_type=kind,
            session_source_id=f"{owner.session_source_id}:{name}",
            ended_at=None,
        )
        for name in ("asking", "other")
    )
    row = approval(
        db, asker, owner, tool_args={}, rule_context={"mcp_execution": "poll"}
    )
    url = "https://example.com/wake"
    for asked, use in ((asker, "toolu_asking"), (other, "toolu_other")):
        crud_runtime_session_activity.log_tool_call(
            db,
            account_id=owner.account_id,
            runtime_session_id=asked.id,
            server_name="preloop",
            tool_name="mcp__preloop__get_approval_status",
            status="allowed",
            metadata={
                "origin": "native_hook",
                "managed_agent_id": str(owner.id),
                "call_digest": call_digest(
                    owner.account_id, {"request_id": str(row.id), "wake_url": url}
                ),
                "mcp_tool_use_id": use,
            },
            commit=False,
        )
    key = str(uuid4())
    caller = UserContext(
        user_id=str(test_user.id),
        username="member",
        account_id=str(owner.account_id),
        managed_agent_id=str(owner.id),
        api_key_id=key,
        runtime_session_id=None,
    )
    adapter = cast(AsyncSession, SyncApprovalSession(db))

    async def may_register(name: str) -> bool:
        """Apply the poll authorization and the registration check in order."""
        meta = (
            {"threadId": name}
            if kind == "codex"
            else {"claudecode/toolUseId": f"toolu_{name}"}
        )
        ctx = SimpleNamespace(request_context=SimpleNamespace(meta=meta))
        if not await _can_poll_approval(adapter, caller, row, ctx=ctx):
            return False
        # The fixture row has no key. In production it holds the asking one.
        return wake.owns(
            caller,
            models.ApprovalRequest(
                api_key_id=key,
                managed_agent_id=row.managed_agent_id,
                runtime_session_id=row.runtime_session_id,
            ),
        )

    token = wake.secret_url.set(url)
    try:
        assert await may_register("asking")
        assert not await may_register("other")
        caller.runtime_session_id = str(other.id)
        assert not await may_register("asking")
    finally:
        wake.secret_url.reset(token)
