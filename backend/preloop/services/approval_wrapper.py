"""Approval wrapper for MCP tools with streaming progress support.

This module provides a decorator that wraps tool functions to add approval logic
while maintaining proper streaming of progress notifications to the MCP client.
"""

from preloop.services.external_approval import agent_visible_comment

import asyncio
import logging
import os
from functools import wraps
from typing import Any, Callable, Optional

from fastmcp import Context

from preloop.services.audit.async_writer import outbox_enabled

logger = logging.getLogger(__name__)


def with_approval(tool_func: Callable) -> Callable:
    """Decorator that adds approval flow to a tool function with streaming support.

    This decorator checks if the tool requires approval for the current user.
    If approval is required, it:
    1. Creates an approval request
    2. Sends notifications to the approval channel
    3. Streams progress updates to the MCP client via Context
    4. Waits for approval before executing the tool

    The key difference from the previous approach is that this runs at the tool
    function level where FastMCP's Context provides proper streaming support.

    Connection-pool contract: no database session may be held across the
    approval wait. A pending approval can take up to the workflow timeout
    to resolve; a session held open for that long pins one
    pooled connection per pending approval, and a handful of concurrent
    approvals exhaust the async engine's pool. The policy check and approval
    creation therefore run in one short-lived session that closes before the
    polling loop starts, and every poll opens (and closes) its own session.

    Args:
        tool_func: The tool function to wrap

    Returns:
        Wrapped function with approval logic
    """

    @wraps(tool_func)
    async def wrapper(*args, ctx: Optional[Context] = None, **kwargs) -> Any:
        """Wrapper function that adds approval logic with streaming."""
        # Get tool name from function
        tool_name = tool_func.__name__

        # Get user context from the dynamic context variable
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()

        if not user_context:
            logger.warning(f"No user context available for tool {tool_name}")
            return "Error: No user context available"

        # Check if tool requires approval
        try:
            from preloop.models.db.session import get_async_db_session
            from preloop.models.crud.tool_configuration import (
                get_tool_config_by_name_and_source_async,
            )
            from preloop.models.crud.approval_workflow import (
                get_approval_workflow_async,
            )
            from preloop.services.policy_evaluator import evaluate_policy_async
            from preloop.services.approval_service import ApprovalService

            logger.info(
                f"Checking approval requirement for tool '{tool_name}' "
                f"(account_id={user_context.account_id})"
            )

            base_url = os.getenv("PRELOOP_URL", "http://localhost:8000")

            # Everything needed after the session closes is extracted into
            # plain locals. ORM instances must not outlive the session block:
            # attribute access after a commit can silently re-begin a
            # transaction and re-pin a pooled connection for the whole wait.
            action = None
            rule_description = None
            approval_request_id = None
            from preloop.services.approval_window import agent_wait

            timeout_seconds = agent_wait(None)
            approval_type = None
            notification_channel = None

            # Session 1 (short-lived): tool config lookup, policy evaluation,
            # workflow fetch, and approval creation. Closes before any wait.
            async with get_async_db_session() as db:
                # Check for tool configuration using CRUD
                config = await get_tool_config_by_name_and_source_async(
                    db,
                    account_id=user_context.account_id,
                    tool_name=tool_name,
                    tool_source="builtin",
                )

                # Evaluate workflow rules (ToolAccessRule) to determine action
                # This checks allow/deny/require_approval rules with conditions

                policy_decision = await evaluate_policy_async(
                    db=db,
                    tool_name=tool_name,
                    tool_args={
                        key: value
                        for key, value in kwargs.items()
                        if key != "_preloop_origin"
                    },
                    account_id=user_context.account_id,
                    tool_configuration_id=config.id if config else None,
                    tool_source="builtin",
                    user_id=getattr(user_context, "user_id", None),
                    execution_id=getattr(user_context, "execution_id", None),
                )
                # This evaluation owns a short-lived transaction, including its audit.
                if outbox_enabled():
                    await db.commit()
                action, approval_workflow_id, rule_description = policy_decision

                logger.info("Policy evaluation: tool=%s action=%s", tool_name, action)

                # Handle deny action - block execution
                if action == "deny":
                    logger.warning("Tool denied by policy: tool=%s", tool_name)
                    return f"Tool execution denied: {rule_description}"

                if action != "allow":
                    # Handle require_approval action
                    # Get approval workflow (from rule evaluation or tool config fallback)
                    workflow_id = approval_workflow_id or (
                        config.approval_workflow_id if config else None
                    )

                    if not workflow_id:
                        # No approval workflow configured - fail closed (require approval by default)
                        logger.warning(
                            f"Tool {tool_name} requires approval but no workflow configured - failing closed"
                        )
                        return (
                            "Tool requires approval but no approval route is configured"
                        )

                    # Get approval workflow using CRUD
                    workflow = await get_approval_workflow_async(
                        db, workflow_id=workflow_id, account_id=user_context.account_id
                    )

                    if not workflow:
                        logger.error(
                            f"Approval workflow {workflow_id} not found for tool {tool_name}"
                        )
                        return f"Error: Approval route not found for tool '{tool_name}'"

                    # Tool requires approval - handle it with streaming
                    logger.info(
                        f"Tool {tool_name} requires approval - initiating approval flow with streaming"
                    )

                    # Create approval request and send notification
                    approval_service = ApprovalService(db, base_url)
                    from preloop.services.approval_attribution import (
                        attribution_from_user_context,
                    )
                    from preloop.services.approval_helper import (
                        agent_reasoning_for,
                    )

                    # Who is asking, from the authenticated request context.
                    caller = attribution_from_user_context(user_context)

                    from preloop.services.member_asks import delivery

                    workflow, rule_context = await delivery(
                        db,
                        workflow,
                        getattr(user_context, "user_id", None),
                        getattr(policy_decision, "rule_context", None),
                        getattr(user_context, "managed_agent_id", None),
                    )
                    try:
                        approval_request = await approval_service.create_and_notify(
                            account_id=user_context.account_id,
                            tool_configuration_id=config.id,
                            approval_workflow=workflow,
                            tool_name=tool_name,
                            tool_args=dict(kwargs),
                            agent_reasoning=agent_reasoning_for(kwargs),
                            execution_id=caller.execution_id,
                            managed_agent_id=caller.managed_agent_id,
                            runtime_session_id=caller.runtime_session_id,
                            managed_agent_name=caller.managed_agent_name,
                            api_key_id=caller.api_key_id,
                            # getattr: a patched evaluator may return a plain
                            # tuple, and a missing snapshot must read as
                            # "not recorded" rather than raise here.
                            rule_context={
                                **(rule_context or {}),
                                "tool_source": "builtin",
                                "mcp_execution": "inline",
                            },
                        )
                    except Exception as e:
                        logger.error(
                            f"Approval flow error for tool {tool_name}: {type(e).__name__}"
                        )
                        return f"Approval error: {str(e)}"

                    approval_request_id = approval_request.id
                    timeout_seconds = agent_wait(
                        None, getattr(workflow, "blocking_wait_seconds", None)
                    )
                    approval_type = workflow.approval_type
                    notification_channel = (
                        f"#{workflow.channel}"
                        if workflow.channel
                        else f"@{workflow.user}"
                        if workflow.user
                        else "webhook"
                    )
            # Session 1 is closed here; nothing below may hold a DB session
            # across a wait.

            # Handle allow action - execute directly (outside the session so a
            # long-running tool does not pin a pooled connection either)
            if action == "allow":
                logger.info("Tool allowed by policy: tool=%s", tool_name)
                return await tool_func(*args, **kwargs)

            logger.warning(
                "Approval required: tool=%s request_id=%s arg_keys=%s timeout_seconds=%s",
                tool_name,
                approval_request_id,
                sorted(kwargs),
                timeout_seconds,
            )

            # Send initial notification via Context (FastMCP streaming)
            if ctx:
                try:
                    # Report progress at 0%
                    await ctx.report_progress(progress=0, total=100)
                    logger.info("✅ Sent initial progress via Context (0%)")
                except Exception as e:
                    logger.warning(
                        f"Could not send progress via Context: {type(e).__name__}"
                    )

            try:
                # Polling loop with progress updates. Each poll opens a fresh,
                # short-lived session; no session is held during the sleep.
                poll_interval = 2.0
                elapsed = 0

                while True:
                    # Check approval status with fresh database session
                    from preloop.models.crud.approval_request import (
                        get_approval_request_async,
                    )

                    async with get_async_db_session() as poll_db:
                        current_request = await get_approval_request_async(
                            poll_db, request_id=approval_request_id
                        )
                        # Extract needed fields before session closes to avoid DetachedInstanceError
                        current_status = (
                            current_request.status if current_request else None
                        )
                        current_comment = (
                            agent_visible_comment(current_request)
                            if current_request
                            else None
                        )

                    logger.info(
                        f"[Polling] Checked approval status: {current_status if current_status else 'NOT_FOUND'} "
                        f"(elapsed: {elapsed}s)"
                    )

                    if not current_request:
                        raise ValueError(
                            f"Approval request {approval_request_id} not found"
                        )

                    # Check if resolved
                    if current_status in [
                        "approved",
                        "declined",
                        "cancelled",
                        "expired",
                    ]:
                        logger.info(
                            f"[Polling] ✅ Approval resolved with status: {current_status}"
                        )
                        final_status = current_status
                        final_comment = current_comment
                        break

                    # Check if expired
                    if elapsed >= timeout_seconds:
                        from preloop.models.crud.approval_request import (
                            hand_off_pending_call,
                        )

                        async with get_async_db_session() as update_db:
                            pending = await hand_off_pending_call(
                                update_db, approval_request_id
                            )
                        if pending:
                            return (
                                "Still waiting for a person. Continue with other work. "
                                f"Check get_approval_status(request_id='{approval_request_id}')."
                            )
                        continue

                    # Send progress update every 10 seconds via Context
                    if ctx and int(elapsed) % 10 == 0 and elapsed > 0:
                        try:
                            progress_pct = int((elapsed / timeout_seconds) * 100)
                            remaining = timeout_seconds - elapsed

                            # Use Context.report_progress for streaming
                            await ctx.report_progress(progress=progress_pct, total=100)
                            logger.info(
                                f"[Polling] Sent progress via Context ({progress_pct}%, {int(remaining)}s remaining)"
                            )
                        except Exception as e:
                            logger.error(
                                f"Failed to send progress update: {type(e).__name__}"
                            )

                    # Wait before next poll
                    await asyncio.sleep(poll_interval)
                    elapsed += poll_interval

                # Send completion notification
                if ctx:
                    try:
                        await ctx.report_progress(progress=100, total=100)
                        logger.info(
                            "[Polling] Sent completion progress via Context (100%)"
                        )
                    except Exception as e:
                        logger.error(
                            f"Failed to send completion notification: {type(e).__name__}"
                        )

                # Check final status
                if final_status == "expired":
                    return "The person’s approval window closed unanswered."
                if final_status == "declined":
                    logger.warning(f"Tool {tool_name} execution declined")
                    comment = f": {final_comment}" if final_comment else ""
                    return f"Tool execution declined{comment}"
                elif final_status == "cancelled":
                    logger.warning(f"Tool {tool_name} execution cancelled")
                    return final_comment or "Tool execution cancelled"
                elif final_status != "approved":
                    logger.error(
                        f"Unexpected approval status for tool {tool_name}: {final_status}"
                    )
                    return f"Unexpected approval status: {final_status}"

                # Approved! Continue with execution
                logger.warning(
                    f"✅ Tool {tool_name} APPROVED - proceeding with execution"
                )

            except TimeoutError as e:
                logger.error(
                    f"⏱️ Approval timeout for tool {tool_name}: {type(e).__name__}"
                )
                return f"Approval timeout: {str(e)}"
            except Exception as e:
                logger.error(
                    f"Approval flow error for tool {tool_name}: {type(e).__name__}"
                )
                return f"Approval error: {str(e)}"

            # Approved: execute the tool. (This previously fell through to the
            # unexpected-code-path guard below and blocked the tool even after
            # an approval; executing it is the documented contract of this
            # decorator.)
            return await tool_func(*args, **kwargs)

        except Exception as e:
            # SECURITY: Fail closed on errors - do not execute tool
            # If we can't determine whether approval is required, we must assume it is
            logger.error(
                f"Error checking approval requirement for {tool_name}: {type(e).__name__}"
            )
            return (
                f"Tool execution blocked: Error evaluating access workflow - {str(e)}"
            )

    return wrapper
