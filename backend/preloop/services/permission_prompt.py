"""Claude Code ``--permission-prompt-tool`` adapter for Preloop approvals.

Claude Code's headless mode can delegate every would-be permission prompt to
an MCP tool::

    claude -p --permission-prompt-tool mcp__preloop__permission_prompt "task"

That tool receives ``{tool_name, input, tool_use_id?}`` and MUST return a
JSON-stringified decision in Claude's behavior schema::

    {"behavior": "allow", "updatedInput": {...}}
    {"behavior": "deny", "message": "..."}

This module implements the decision logic behind the ``permission_prompt``
builtin (registered in ``initialize_mcp.py``; metadata in
``tools/builtin_defs.py``). It reuses the machinery of the agents
permission-check endpoint (``agent_permission_service``): native access
rules on the agent-source configuration (a matching rule wins, including
deny without creating a request), workflow resolution (per-agent
subject-governance pin -> account default -> auto-created "Agent Tool
Approvals"), ToolConfiguration rows under ``tool_source="agent"`` so
these approvals share analytics/policy with the PreToolUse-hook path, and
the ``native_tool_approvals: "off"`` standing bypass (recorded,
auto-approved) when no rule matches.

Timeout mismatch — the explicit design decision
-----------------------------------------------
Claude Code waits only a short time for MCP tool responses (30s MCP timeouts;
additionally v2.1.199+ converts ``allow`` -> ``deny`` for MCP tools marked as
requiring user interaction), while approval routes can give people days to respond. We therefore:

1. Fast-poll the approval for a bounded budget (default 25s, configurable via
   ``PRELOOP_PERMISSION_PROMPT_WAIT_SECONDS``) — comfortably inside Claude's
   30s window.
2. If still undecided, return ``behavior: "deny"`` whose ``message`` starts
   with :data:`PENDING_MARKER`. The caller checks the status while the request
   is open and repeats the exact call only after approval.
3. On retry, the identical ``(tool_name, input)`` fingerprint re-attaches to
   the still-pending approval request instead of creating (and re-notifying)
   a new one.
4. A human decision that lands between retries is picked up by the next call:
   resolved requests stay consumable for
   :data:`CONSUMABLE_RESOLUTION_TTL_SECONDS` and are marked consumed
   (``tool_args._permission_prompt_consumed``) once returned, so a stale
   approval can never silently allow a *later* identical call.

``request_approval`` keeps its existing envelope untouched; this is a
separate tool precisely so we do not break that contract.
"""

from __future__ import annotations

from preloop.utils.approval_closure import is_dismissed
from preloop.utils.approval_origin import TOOL_ORIGIN_MARKER
from preloop.utils.reserved_arguments import argument_name_error
from preloop.services.external_approval import agent_visible_comment

import asyncio
import hashlib
import json
import logging
import os
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import flag_modified

from preloop.models import models
from preloop.models.db.session import get_async_db_session
from preloop.services import approval_edit
from preloop.services.agent_permission_service import (
    apply_native_access_rules,
    native_tool_approvals_disabled,
    resolve_tool_config,
    resolve_workflow,
)

logger = logging.getLogger(__name__)

#: Default in-call wait before returning the retryable pending deny. Must stay
#: below Claude Code's 30s MCP timeout with margin for transport overhead.
DEFAULT_WAIT_SECONDS = 25.0

#: Clamp bounds for PRELOOP_PERMISSION_PROMPT_WAIT_SECONDS.
MIN_WAIT_SECONDS = 1.0
MAX_WAIT_SECONDS = 600.0

#: How often the bounded wait re-reads the approval row.
POLL_INTERVAL_SECONDS = 1.0

#: A resolved (approved/declined) request may be returned to a re-attaching
#: retry for this long after resolution. Past that, an identical call creates
#: a fresh approval request.
CONSUMABLE_RESOLUTION_TTL_SECONDS = 600

#: tool_args key carrying the dedupe fingerprint of (tool_name, input).
FINGERPRINT_KEY = "_permission_prompt_fingerprint"

#: tool_args key set once a resolution has been delivered to Claude. Consumed
#: requests are never matched again (single-use decisions).
CONSUMED_KEY = "_permission_prompt_consumed"

#: tool_args key preserving Claude's tool_use_id for the audit trail.
TOOL_USE_ID_KEY = "_claude_tool_use_id"

#: Prefix of the deny message that means "still pending — retry".
PENDING_MARKER = "PRELOOP_APPROVAL_PENDING"

_TERMINAL_STATUSES = ("approved", "declined", "cancelled", "expired")


def _wait_budget_seconds() -> float:
    """Resolve the bounded wait from env, clamped to a sane range."""
    raw = os.getenv("PRELOOP_PERMISSION_PROMPT_WAIT_SECONDS", "")
    try:
        value = float(raw) if raw.strip() else DEFAULT_WAIT_SECONDS
    except ValueError:
        logger.warning(
            "Invalid PRELOOP_PERMISSION_PROMPT_WAIT_SECONDS %r; using default %s",
            raw,
            DEFAULT_WAIT_SECONDS,
        )
        value = DEFAULT_WAIT_SECONDS
    return max(MIN_WAIT_SECONDS, min(value, MAX_WAIT_SECONDS))


def permission_prompt_fingerprint(tool_name: str, tool_input: Optional[dict]) -> str:
    """Stable fingerprint of a native tool call for retry re-attachment."""
    canonical = json.dumps(
        {"tool_name": tool_name, "input": tool_input or {}},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def dedupe_stmt(account_id: str, fingerprint: str):
    """Select recent approval requests carrying this call fingerprint.

    Exposed at module level so the real-database regression test can execute
    the exact JSONB path expression against Postgres (mock-based tests never
    run the SQL).
    """
    return (
        select(models.ApprovalRequest)
        .where(
            models.ApprovalRequest.account_id == account_id,
            models.ApprovalRequest.tool_args[FINGERPRINT_KEY].astext == fingerprint,
            models.ApprovalRequest.status.in_(
                ["pending", "approved", "declined", "cancelled"]
            ),
        )
        # Read when the decision is delivered, where nothing can be loaded.
        .options(selectinload(models.ApprovalRequest.approval_workflow))
        .order_by(models.ApprovalRequest.requested_at.desc())
        .limit(10)
    )


def _allow(tool_input: dict) -> Dict[str, Any]:
    # updatedInput keeps the input (Claude Code v2.1.86-v2.1.206 required
    # it; later versions accept it as optional). It is the input Claude sent,
    # unless a person corrected it before approving.
    return {"behavior": "allow", "updatedInput": dict(tool_input or {})}


def _deny(message: str) -> Dict[str, Any]:
    return {"behavior": "deny", "message": message}


def _pending_deny(request_id: str, waited: float) -> Dict[str, Any]:
    from preloop.services.approval_polling import polling_message

    return _deny(
        f"{PENDING_MARKER}: approval request {request_id} is still awaiting a "
        f"human decision in Preloop (waited {int(waited)}s; the approver has "
        "been notified). This is NOT a rejection. "
        + polling_message(request_id, retry=True)
    )


def _map_terminal(
    status: str,
    comment: Optional[str],
    tool_input: dict,
    request_id: str,
) -> Dict[str, Any]:
    """Map a terminal approval status onto Claude's behavior schema."""
    if status == "approved":
        return _allow(tool_input)
    if status == "declined":
        suffix = f": {comment}" if comment else ""
        return _deny(f"Denied by approver in Preloop{suffix}")
    if status == "cancelled":
        return _deny(comment or "The approval request was cancelled in Preloop.")
    if status == "expired":
        return _deny(
            f"Approval request {request_id} expired without a decision. "
            "Retry the tool call to request approval again."
        )
    return _deny(f"Unexpected approval status: {status}")


async def _deliver(
    db: Any, request: models.ApprovalRequest, tool_input: dict
) -> Dict[str, Any]:
    """Answer the prompt with this decision, and never again.

    A corrected call is answered with the corrected input, after the rules
    looked at it once more.
    """
    from preloop.models.crud.approval_request import (
        get_approval_request_for_update_async,
        same_approval_rule,
    )
    from preloop.models.crud.tool_configuration import get_tool_config_by_id_async

    if request.status == "approved":
        # A poll and a retry can observe the same answer concurrently.
        locked = await get_approval_request_for_update_async(db, request.id)
        if (
            not locked
            or locked.status != "approved"
            or (locked.tool_args or {}).get(CONSUMED_KEY)
        ):
            return _deny("This approval is no longer available.")
        request = locked
        config = await get_tool_config_by_id_async(
            db,
            account_id=str(request.account_id),
            id=str(request.tool_configuration_id),
        )
        if config is None:
            return _deny("The original tool configuration was removed.")
        caller = (request.rule_context or {}).get("prompt_user_id")
        current = await apply_native_access_rules(
            db,
            config=config,
            tool_name=request.tool_name,
            tool_input=tool_input,
            account_id=str(request.account_id),
            user_id=uuid.UUID(caller) if caller else None,
            managed_agent_id=request.managed_agent_id,
            runtime_session_id=request.runtime_session_id,
            api_key_id=request.api_key_id,
            record=False,
        )
        if (
            current
            and (
                current[0] == "deny"
                or (current[2] and str(current[2]) != str(request.approval_workflow_id))
            )
        ) or not same_approval_rule(
            request.rule_context, current[3] if current else None
        ):
            return _deny("The approval rule changed. Request a new review.")
    status = request.status
    comment = agent_visible_comment(request)
    if status == "approved" and approval_edit.is_edited(request):
        refusal, changed = await approval_edit.hook_answer(
            db, request, tool_input, accepts_updated_input=True
        )
        await _mark_consumed(db, request)
        if refusal is not None or changed is None:
            return _deny(refusal or "Access denied: the changed call is not usable")
        return _allow(changed)
    request_id = str(request.id)
    await _mark_consumed(db, request)
    return _map_terminal(status, comment, tool_input, request_id)


async def _mark_consumed(db: Any, request: models.ApprovalRequest) -> None:
    """Flag a resolved request as delivered so it is never matched again."""
    args = dict(request.tool_args or {})
    args[CONSUMED_KEY] = True
    request.tool_args = args
    flag_modified(request, "tool_args")
    await db.commit()


async def _poll_for_decision(
    request_id: str, tool_input: dict, budget: float
) -> Dict[str, Any]:
    """Fast-poll one approval request for up to ``budget`` seconds."""
    from preloop.models.crud.approval_request import get_approval_request_async

    elapsed = 0.0
    while True:
        async with get_async_db_session() as db:
            request = await get_approval_request_async(
                db, request_id=uuid.UUID(request_id)
            )
            if request is None:
                return _deny(f"Approval request {request_id} not found")
            status = request.status
            comment = agent_visible_comment(request)
            if status in _TERMINAL_STATUSES:
                return await _deliver(db, request, tool_input)
            if request.expires_at and datetime.utcnow() > request.expires_at:
                # Nobody expired the row yet, but its window has passed.
                # Report expiry; the next identical call skips dead pending
                # rows and raises a fresh approval.
                return _map_terminal("expired", comment, tool_input, request_id)
            if elapsed >= budget:
                from preloop.models.crud.approval_request import mark_wait_ended
                from preloop.services.approval_service import ApprovalService

                if (request.rule_context or {}).get("wait_ended_at"):
                    return _pending_deny(request_id, elapsed)
                pending = await mark_wait_ended(db, request.id)
                if pending is None:
                    # A decision won the lock. Read and deliver it now.
                    continue
                await ApprovalService(db, "")._broadcast_approval_update(
                    pending, "updated", webhook=False
                )
                return _pending_deny(request_id, elapsed)
        await asyncio.sleep(POLL_INTERVAL_SECONDS)
        elapsed += POLL_INTERVAL_SECONDS


async def evaluate_permission_prompt(
    *,
    base_url: str,
    account_id: str,
    user_id: Optional[uuid.UUID],
    managed_agent_id: Optional[uuid.UUID],
    runtime_session_id: Optional[uuid.UUID],
    managed_agent_name: Optional[str],
    source: Optional[str],
    tool_name: str,
    tool_input: Optional[dict],
    api_key_id: Optional[uuid.UUID] = None,
    tool_use_id: Optional[str] = None,
    agent_reasoning: Optional[str] = None,
    wait_seconds: Optional[float] = None,
) -> Dict[str, Any]:
    """Decide a Claude Code permission prompt; returns the behavior schema.

    See the module docstring for the retry/re-attach protocol that bridges
    Claude's short MCP wait and Preloop's long approval timeouts.
    """
    if refused := argument_name_error(tool_input):
        return _deny(refused)
    tool_input = dict(tool_input or {})
    budget = wait_seconds if wait_seconds is not None else _wait_budget_seconds()
    fingerprint = permission_prompt_fingerprint(tool_name, tool_input)

    # 1) Re-attach to an existing request for the same call, if any.
    async with get_async_db_session() as db:
        result = await db.execute(dedupe_stmt(account_id, fingerprint))
        rows: List[models.ApprovalRequest] = list(result.scalars().all())
        now = datetime.utcnow()
        pending_request_id: Optional[str] = None
        for request in rows:
            # Fingerprints describe input, not who may spend the answer.
            prompt_user = (request.rule_context or {}).get("prompt_user_id")
            if (
                request.managed_agent_id != managed_agent_id
                or request.runtime_session_id != runtime_session_id
                or request.api_key_id != api_key_id
                or (prompt_user and prompt_user != str(user_id))
            ):
                continue
            if (request.rule_context or {}).get("member_decision"):
                from preloop.models.crud.approval_workflow import member_route_id

                # The input fingerprint is shared by the account. A personal
                # decision can only answer a retry by its original caller.
                if (
                    managed_agent_id != request.managed_agent_id
                    or api_key_id != request.api_key_id
                    or (not user_id and not managed_agent_id)
                    or (
                        user_id
                        and member_route_id(uuid.UUID(str(account_id)), user_id)
                        != request.approval_workflow_id
                    )
                ):
                    continue
            args = request.tool_args or {}
            if args.get(CONSUMED_KEY):
                continue
            if request.status == "pending":
                if request.expires_at and now > request.expires_at:
                    continue  # dead pending row; fall through to create anew
                pending_request_id = str(request.id)
                break
            if (
                (request.status in ("approved", "declined") or is_dismissed(request))
                and request.resolved_at is not None
                and (now - request.resolved_at).total_seconds()
                <= CONSUMABLE_RESOLUTION_TTL_SECONDS
            ):
                # A human decided between Claude's retries: deliver it once.
                logger.info(
                    "permission_prompt: delivering %s decision for re-attached "
                    "request %s (tool %s)",
                    request.status,
                    request.id,
                    tool_name,
                )
                return await _deliver(db, request, tool_input)

    if pending_request_id is not None:
        logger.info(
            "permission_prompt: re-attached to pending approval %s for tool %s",
            pending_request_id,
            tool_name,
        )
        return await _poll_for_decision(pending_request_id, tool_input, budget)

    # 2) No reusable request — raise a fresh approval through the shared
    #    agent-permission machinery.
    from preloop.services.approval_rule_context import (
        SOURCE_AGENT_PERMISSION_HOOK,
        build_rule_context,
    )
    from preloop.services.approval_service import ApprovalService

    async with get_async_db_session() as db:
        approvals_off = managed_agent_id is not None and (
            await native_tool_approvals_disabled(db, account_id, managed_agent_id)
        )
        workflow = await resolve_workflow(
            db, account_id, user_id, managed_agent_id=managed_agent_id
        )
        config = await resolve_tool_config(db, account_id, tool_name, workflow.id)
        rule_outcome = await apply_native_access_rules(
            db,
            config=config,
            tool_name=tool_name,
            tool_input=tool_input,
            account_id=account_id,
            user_id=user_id,
            managed_agent_id=managed_agent_id,
            runtime_session_id=runtime_session_id,
            managed_agent_name=managed_agent_name,
        )
        rule_ctx = None
        if rule_outcome is not None:
            action, reason, rule_wf_id, rule_ctx = rule_outcome
            if action == "deny":
                return _deny(reason)
            if action == "allow":
                return _allow(tool_input)
            if action == "require_approval" and rule_wf_id is not None:
                rule_wf_result = await db.execute(
                    select(models.ApprovalWorkflow)
                    .where(
                        models.ApprovalWorkflow.id == rule_wf_id,
                        models.ApprovalWorkflow.account_id == account_id,
                    )
                    .limit(1)
                )
                rule_workflow = rule_wf_result.scalars().first()
                if rule_workflow is not None:
                    workflow = rule_workflow

        server_args: Dict[str, Any] = {}
        # Server-set origin (#2595): Claude Code names MCP tools ``mcp__...``;
        # every other name is one of its native tools.
        server_args[TOOL_ORIGIN_MARKER] = (
            "mcp" if str(tool_name).startswith("mcp__") else "native"
        )
        server_args[FINGERPRINT_KEY] = fingerprint
        if tool_use_id:
            server_args[TOOL_USE_ID_KEY] = str(tool_use_id)
        if source and source.strip():
            server_args["_preloop_source"] = source.strip()

        from preloop.services.member_asks import delivery

        rule_ctx = rule_ctx or build_rule_context(
            source=SOURCE_AGENT_PERMISSION_HOOK,
            decision="require_approval",
            rule_name="Agent permission prompt",
        )
        if rule_outcome is not None or not approvals_off:
            workflow, rule_ctx = await delivery(
                db, workflow, user_id, rule_ctx, managed_agent_id
            )
        service = ApprovalService(db, base_url)
        approval = await service.create_and_notify(
            account_id=account_id,
            tool_configuration_id=config.id,
            approval_workflow=workflow,
            tool_name=tool_name,
            tool_args=dict(tool_input),
            server_args=server_args,
            agent_reasoning=agent_reasoning,
            execution_id=None,
            user_id=user_id,
            managed_agent_id=managed_agent_id,
            runtime_session_id=runtime_session_id,
            managed_agent_name=managed_agent_name,
            api_key_id=api_key_id,
            edit_binding=(
                approval_edit.not_offered(approval_edit.FIXED_TOOL)
                if tool_name in approval_edit.FIXED_NATIVE_TOOLS
                else {
                    "via": approval_edit.VIA_PROMPT,
                    "unmatched": "route",
                    "user_id": str(user_id) if user_id else None,
                }
            ),
            standing_bypass_reason=(
                models.AutoApprovedReason.NATIVE_TOOL_APPROVALS_OFF
                if approvals_off and rule_outcome is None
                else None
            ),
            rule_context={
                **(rule_ctx or {}),
                "prompt_user_id": str(user_id) if user_id else None,
            },
        )
        request_id = str(approval.id)
        status = approval.status
        comment = agent_visible_comment(approval)
        if status in _TERMINAL_STATUSES:
            # AI-driven workflows and standing bypasses resolve inside
            # create_and_notify; consume immediately so the row can never be
            # replayed by a later identical call.
            await _mark_consumed(db, approval)

    if status in _TERMINAL_STATUSES:
        return _map_terminal(status, comment, tool_input, request_id)

    return await _poll_for_decision(request_id, tool_input, budget)
