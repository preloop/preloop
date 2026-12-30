"""The MCP tool timeout of an agent is independent of the approval route."""

from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.agents.codex import CodexAgent
from preloop.agents.gemini import GeminiAgent
from preloop.agents.opencode import OpenCodeAgent
from preloop.models import models
from preloop.models.crud import crud_approval_workflow, crud_flow
from preloop.services import mcp_tool_timeout


def _route(db: Session, user: models.User, seconds: int, **values: Any) -> None:
    crud_approval_workflow.create(
        db,
        obj_in={
            "name": f"route-{uuid4()}",
            "timeout_seconds": seconds,
            "approval_type": "standard",
            **values,
        },
        account_id=str(user.account_id),
    )


def _context(user: models.User, **values: Any) -> dict[str, Any]:
    return {
        "model_provider": "openai",
        "account_id": str(user.account_id),
        **values,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", [CodexAgent, GeminiAgent, OpenCodeAgent])
async def test_agent_timeout_ignores_the_approval_route(
    agent: type, db_session: Session, test_user: models.User, realtime_reads: None
) -> None:
    _route(db_session, test_user, 1800)
    context = _context(test_user)

    env = await agent({})._prepare_environment(context)

    assert env["MCP_TOOL_TIMEOUT"] == "600"
    assert context["_mcp_tool_timeout"] == 600


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("seconds", "values", "expected"),
    [
        (60, {}, 600),
        (900, {"escalation_user_ids": [uuid4()]}, 600),
        # A 30 day route would overflow a Node.js timer and fail every call.
        (30 * 24 * 3600, {}, 600),
    ],
)
async def test_timeout_bounds(
    seconds: int,
    values: dict[str, Any],
    expected: int,
    db_session: Session,
    test_user: models.User,
    realtime_reads: None,
) -> None:
    _route(db_session, test_user, seconds, **values)

    assert (
        await mcp_tool_timeout.resolve_mcp_tool_timeout(_context(test_user)) == expected
    )


@pytest.mark.asyncio
async def test_flow_window_does_not_extend_transport(
    db_session: Session, test_user: models.User, realtime_reads: None
) -> None:
    _route(db_session, test_user, 900)
    flow = models.Flow(
        name="Long decisions",
        prompt_template="test",
        agent_type="codex",
        agent_config={},
        account_id=test_user.account_id,
        approval_window_seconds=7200,
    )
    db_session.add(flow)
    db_session.commit()
    assert crud_flow.get(db_session, id=flow.id) is not None

    context = _context(test_user, flow_id=str(flow.id))

    assert await mcp_tool_timeout.resolve_mcp_tool_timeout(context) == 600
