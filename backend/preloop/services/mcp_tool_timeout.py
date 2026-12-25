"""How long an agent's MCP client waits for one tool call.

A gated tool call stays open until a person decides, so a client that gives up
before the approval route does loses the decision.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models.crud import crud_account, crud_approval_workflow, crud_flow
from preloop.services.approval_window import resolve_approval_window
from preloop.services.db_executor import run_db_async

logger = logging.getLogger(__name__)

#: Used when no approval route needs longer. Also the minimum: a short route
#: must not cut off slow tools that need no approval.
DEFAULT_MCP_TOOL_TIMEOUT_SECONDS = 600

#: Node.js timers overflow above 2**31 - 1 ms and then fire at once.
MAX_MCP_TOOL_TIMEOUT_SECONDS = (2**31 - 1) // 1000


def approval_mcp_tool_timeout(
    db: Session, *, account_id: str | UUID, flow_id: str | UUID | None = None
) -> int:
    """Return a client timeout that covers every approval route of the account.

    Args:
        db: Database session.
        account_id: Account whose routes can hold a tool call.
        flow_id: Running flow, whose own approval window overrides the route's.

    Returns:
        Seconds, between the default and the longest timer a client supports.
    """
    account = crud_account.get(db, id=account_id)
    flow = crud_flow.get(db, id=flow_id, account_id=account_id) if flow_id else None
    timeout = DEFAULT_MCP_TOOL_TIMEOUT_SECONDS
    for route in crud_approval_workflow.get_multi_by_account(
        db, account_id=str(account_id), limit=None, include_generated=False
    ):
        window = resolve_approval_window(
            flow=flow, workflow=route, account=account
        ).seconds
        if (
            route.escalation_user_ids
            or route.escalation_team_ids
            or route.escalation_workflow_id
        ):
            # Escalation starts a second window of the same length.
            window *= 2
        timeout = max(timeout, window)
    return min(timeout, MAX_MCP_TOOL_TIMEOUT_SECONDS)


async def resolve_mcp_tool_timeout(execution_context: dict[str, Any]) -> int:
    """Resolve the timeout for one run; a failed lookup keeps the default.

    Args:
        execution_context: Launch context with ``account_id`` and ``flow_id``.

    Returns:
        Seconds the agent's MCP client should wait for one tool call.
    """
    account_id = execution_context.get("account_id")
    if not account_id:
        return DEFAULT_MCP_TOOL_TIMEOUT_SECONDS
    try:
        return await run_db_async(
            lambda db: approval_mcp_tool_timeout(
                db, account_id=account_id, flow_id=execution_context.get("flow_id")
            )
        )
    except Exception as exc:
        logger.warning(
            "Could not read approval routes for the MCP tool timeout: %s. Using %ss",
            type(exc).__name__,
            DEFAULT_MCP_TOOL_TIMEOUT_SECONDS,
        )
        return DEFAULT_MCP_TOOL_TIMEOUT_SECONDS
