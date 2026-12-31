"""Reusable approval helper with streaming progress support.

This module provides a helper function for checking and waiting for tool approval
with real-time progress updates via FastMCP Context.
"""

import asyncio
import json
import logging
import os
import uuid
from contextvars import ContextVar
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from time import monotonic
from typing import Any, Dict, NamedTuple, Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from fastmcp import Context
from preloop.models.crud.member_display import member_name
from preloop.config import settings
from preloop.models import models
from preloop.models.schemas.approval_request import utc_isoformat
from preloop.models.crud.approval_request import NoteApprovalLimitError
from preloop.services import question_defaults
from preloop.services.approval_polling import (
    ASYNC_WAIT_SECONDS,
    polling_fields,
    wait_tick,
)
from preloop.services.approval_attribution import CallerAttribution, call_digest
from preloop.services.approval_outcome import (
    ApprovalOutcome,
    PendingApproval,
    mcp_approval_outcomes,
    read_approval_outcome,
)
from preloop.tools.builtin_defs import TOOL_NAME_ALIASES, WRITE_NOTE
from preloop.utils.approval_closure import DISMISSED_MESSAGE, is_dismissed
from preloop.utils.approval_origin import ASKING_TOOLS

logger = logging.getLogger(__name__)

EXPIRED_APPROVAL_MESSAGE = (
    "Approval timeout: the request was not approved in time. "
    "Do not retry the tool call unless the user asks."
)

#: Audit metadata of the most recent approval request this task created and
#: saw resolved. ``ask_user`` consumes it to stamp the platform approval id
#: (and the approver identity captured by the approval workflow) into its
#: returned answer, so agents transcribing human decisions — e.g. waiver
#: collection in the security-audit presets — can record WHICH governed
#: approval produced the answer without needing any extra tool.
_last_approval_meta_var: ContextVar[Optional[Dict[str, Any]]] = ContextVar(
    "last_approval_meta", default=None
)


def _set_last_approval_meta(
    request_id: Any,
    status: str,
    resolved_at: Any = None,
    responded_by: Optional[str] = None,
    answer: Optional[Dict[str, Any]] = None,
    defaulted_at: Any = None,
) -> None:
    """Record the approval audit metadata for the current task.

    ``answer`` is the validated form answer when the request carried an
    ``input_schema``; it rides here rather than in the returned comment
    because the comment is a sentence and the answer is data.
    ``defaulted_at`` is set when nobody answered and the default was applied.
    """
    _last_approval_meta_var.set(
        {
            "request_id": str(request_id),
            "status": status,
            "resolved_at": (
                resolved_at.isoformat()
                if hasattr(resolved_at, "isoformat")
                else resolved_at
            ),
            "responded_by": responded_by,
            "answer": answer,
            **({"defaulted_at": defaulted_at} if defaulted_at is not None else {}),
        }
    )


def consume_last_approval_meta() -> Optional[Dict[str, Any]]:
    """Return and clear the last approval audit metadata, if any."""
    meta = _last_approval_meta_var.get(None)
    _last_approval_meta_var.set(None)
    return meta


#: Builtin tools whose approval request is a *question to the human* rather
#: than a gate on a side-effecting tool. These get in-session delivery via
#: Agent Control (issue #130) in addition to the remote approval channels.
_QUESTION_TOOLS = ASKING_TOOLS


class _InBandSessionContext(NamedTuple):
    """Session identity used to route in-band question delivery."""

    runtime_session_id: Optional[str]
    managed_agent_id: Optional[str]
    user_id: Optional[str]


def _session_context_for_in_band() -> _InBandSessionContext:
    """Best-effort lookup of the asking session's identity.

    Reads the MCP request's user context when available. Returns all-``None``
    for non-MCP callers (flows, tests) — in-band delivery simply degrades to
    the remote channels.
    """
    empty = _InBandSessionContext(None, None, None)
    try:
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()
    except Exception as e:
        logger.warning("Error getting current user context: %s", type(e).__name__)
        return empty
    if not user_context:
        return empty
    return _InBandSessionContext(
        runtime_session_id=getattr(user_context, "runtime_session_id", None),
        managed_agent_id=getattr(user_context, "managed_agent_id", None),
        user_id=getattr(user_context, "user_id", None),
    )


async def _flow_for_execution(
    db: AsyncSession, execution_id: Any, account_id: Any
) -> Any:
    """Resolve the flow override for this account's execution."""
    from preloop.models.crud.approval_request import flow_for_window

    if not execution_id:
        return None
    try:
        execution = uuid.UUID(str(execution_id))
    except ValueError:
        return None
    return await flow_for_window(db, execution, uuid.UUID(str(account_id)))


#: How long after its permission hook a call is still matched to that hook. The
#: hook answers and the client calls at once, so this only covers slow clients.
HOOKED_CALL_WINDOW = timedelta(seconds=60)


async def _hooked_call_session(
    db: AsyncSession,
    *,
    account_id: str,
    managed_agent_id: uuid.UUID,
    tool_name: str,
    arguments: Any,
    justification: Optional[str],
) -> Optional[uuid.UUID]:
    """Find the session of a call whose credential names only the agent.

    The agent's permission hook reported the same call, with its session, just
    before. Attribution also selects "allow for this session" grants, so an
    uncertain match leaves the request without a session.

    Args:
        db: Session of the approval being created.
        account_id: Account that owns the agent.
        managed_agent_id: Authenticated agent that made the call.
        tool_name: Tool name as Preloop serves it.
        arguments: Call arguments without the justification.
        justification: Justification that was taken out of the arguments.

    Returns:
        The one session that reported this call, otherwise None.
    """
    from preloop.models.crud import crud_runtime_session_activity
    from preloop.services.builtin_tool_optimizer import expand_tool_name_match_keys

    if not isinstance(arguments, dict):
        return None
    sent = [arguments]
    if justification:
        sent.append({**arguments, "justification": justification})
    try:
        async with db.begin_nested():
            return await db.run_sync(
                lambda sync_db: crud_runtime_session_activity.session_of_hooked_call(
                    sync_db,
                    account_id=account_id,
                    managed_agent_id=managed_agent_id,
                    tool_names=sorted(expand_tool_name_match_keys(tool_name)),
                    call_digests=[call_digest(account_id, value) for value in sent],
                    since=datetime.now(timezone.utc) - HOOKED_CALL_WINDOW,
                )
            )
    except Exception as error:
        logger.warning("Session lookup for approval failed: %s", type(error).__name__)
        return None


async def _park_execution(
    *, execution_id: Any, approval_request_id: Any, expires_at: Any
) -> bool:
    """Record the park request on the execution row (short-lived session)."""
    from preloop.api.loop_safety import run_db_off_loop
    from preloop.models.db.session import get_session_factory
    from preloop.services.approval_park import request_park

    def _write() -> bool:
        db = get_session_factory()()
        try:
            return request_park(
                db,
                execution_id=execution_id,
                approval_request_id=approval_request_id,
                expires_at=expires_at,
            )
        finally:
            db.close()

    try:
        return await run_db_off_loop(_write)
    except Exception:
        logger.error("Could not park execution %s", execution_id)
        return False


async def _park_resume_mode(execution_id: Any) -> str:
    """How this run's park resumes (``approval_park.RESUME_*``).

    Never raises: the payload then keeps the ordinary resume wording.
    """
    from preloop.api.loop_safety import run_db_off_loop
    from preloop.models.db.session import get_session_factory
    from preloop.services.approval_park import RESUME_NATIVE, execution_resume_mode

    def _read() -> str:
        db = get_session_factory()()
        try:
            return execution_resume_mode(db, execution_id)
        finally:
            db.close()

    try:
        return str(await run_db_off_loop(_read))
    except Exception:
        logger.error("Could not read the park mode of execution %s", execution_id)
        return RESUME_NATIVE


def _beyond_async_polling(window_seconds: int) -> bool:
    """Park runs that would otherwise poll for more than five minutes."""
    return window_seconds > 300


async def _park_and_build_payload(
    *,
    execution_id: Any,
    approval_request_id: Any,
    expires_at: Any,
    window_seconds: int,
    tool_name: str,
    arguments: Any,
    base_url: str,
    timeout_notice: str | None = None,
) -> Optional[str]:
    """Park the calling execution on this approval, and return the payload.

    The single place that decides whether a park is possible, so the
    synchronous poll loop and the async-approval early return cannot drift
    apart. Returns None when the run cannot park (no execution behind the
    call, a window short enough to answer in place, or a row that is no
    longer live), in which case the caller keeps its previous behaviour.
    """
    from preloop.services.approval_window import should_park

    if not execution_id or not should_park(int(window_seconds)):
        return None
    if not await _park_execution(
        execution_id=execution_id,
        approval_request_id=approval_request_id,
        expires_at=expires_at,
    ):
        return None
    resume_mode = await _park_resume_mode(execution_id)

    from preloop.services.approval_park import park_pending_payload
    from preloop.services.ask_user_inband import approval_console_url

    logger.info(
        "Execution %s parked on approval %s (window %ss)",
        execution_id,
        approval_request_id,
        window_seconds,
    )
    return park_pending_payload(
        request_id=approval_request_id,
        tool_name=tool_name,
        expires_at=expires_at,
        console_url=approval_console_url(base_url, approval_request_id),
        question=arguments.get("question") if isinstance(arguments, dict) else None,
        resume_mode=resume_mode,
        timeout_notice=timeout_notice,
    )


async def _deliver_question_in_band(
    *,
    tool_name: str,
    arguments: dict,
    account_id: str,
    approval_request_id,
    expires_at,
    base_url: str,
) -> bool:
    """Best-effort in-session delivery of a pending question (issue #130).

    Never raises and never blocks the approval flow; remote channels have
    already been notified when this runs. Takes plain values rather than the
    ApprovalRequest instance so callers can release their DB session before
    invoking it.
    """
    try:
        from preloop.services.ask_user_inband import (
            approval_console_url,
            approval_mobile_deep_link,
            deliver_question_to_session,
        )

        session_ctx = _session_context_for_in_band()
        if not session_ctx.runtime_session_id and not session_ctx.managed_agent_id:
            return False
        return await deliver_question_to_session(
            account_id=str(account_id),
            approval_request_id=approval_request_id,
            tool_name=tool_name,
            arguments=arguments,
            console_url=approval_console_url(base_url, approval_request_id),
            mobile_link=approval_mobile_deep_link(approval_request_id),
            runtime_session_id=session_ctx.runtime_session_id,
            managed_agent_id=session_ctx.managed_agent_id,
            user_id=session_ctx.user_id,
            expires_at=expires_at,
        )
    except Exception:
        logger.warning(
            "In-band question delivery failed for approval %s", approval_request_id
        )
        return False


def agent_reasoning_for(arguments: Any = None) -> Optional[str]:
    """Return the agent's justification for the call being gated (#1152).

    ``DynamicFastMCP._call_tool`` pops ``justification`` from the arguments
    into a context variable before dispatch; callers that skip that path may
    still carry it in the arguments. Blank values read as no reasoning.

    Args:
        arguments: The tool call arguments, if any.

    Returns:
        The justification text, or None when the agent gave none.
    """
    from preloop.services.dynamic_fastmcp import _justification_var

    value = _justification_var.get(None)
    if not value and isinstance(arguments, dict):
        value = arguments.get("justification")
    if isinstance(value, str) and value.strip():
        return value
    return None


async def _stamp_item_poll(request_id: Any) -> None:
    """Record the server-side waiter's read of a human item. Never raises."""
    from preloop.models.crud import human_items as crud_items
    from preloop.models.db.session import get_async_db_session

    try:
        async with get_async_db_session() as stamp_db:
            await stamp_db.run_sync(
                lambda sync_db: crud_items.stamp_polled(
                    sync_db,
                    request_id=request_id,
                    now=datetime.now(timezone.utc).replace(tzinfo=None),
                )
            )
    except Exception as exc:  # noqa: BLE001 - the signal is advisory
        logger.debug("Item poll stamp unavailable: %s", type(exc).__name__)


def _question_digest(
    tool_name: str, tool_source: str, arguments: dict, caller: Any, *, filed: bool
) -> Optional[str]:
    """Digest of a question that outlives the wait of the call that asks it.

    For built-in questions outside a flow run. A flow run keeps its own rules:
    it parks on the question and resumes with the answer.

    Args:
        tool_name: The tool being gated.
        tool_source: Its source.
        arguments: The question as asked.
        caller: Who asks.
        filed: The item is filed without anybody waiting on it.

    Returns:
        The digest that finds the same question when it is asked again, or
        None for anything else.
    """
    import hashlib

    from preloop.utils.reserved_arguments import is_reserved_argument

    if (
        tool_source != "builtin"
        or tool_name not in ASKING_TOOLS
        or filed
        or getattr(caller, "execution_id", None) is not None
    ):
        return None
    asked = {
        key: value
        for key, value in arguments.items()
        if not is_reserved_argument(key) and key != "timeout_seconds"
    }
    if tool_name != "ask_user":
        asked = {"tool": tool_name, "arguments": asked}
    return hashlib.sha256(
        json.dumps(asked, sort_keys=True, default=str).encode()
    ).hexdigest()


def _still_open(
    request_id: Any,
    open_until: Any,
    base_url: str,
    *,
    requested_at: datetime | None = None,
    note: Optional[str] = None,
) -> str:
    """What ``ask_user`` returns when its wait ends before anybody answered.

    Args:
        request_id: The open question.
        open_until: When it expires if nobody answers.
        requested_at: Original request time for the polling schedule.
        base_url: Base URL of this instance.
        note: Why the default the agent named was not applied, if it named one.

    Returns:
        JSON that says the question is open and how the answer arrives.
    """
    from preloop.services.ask_user_inband import approval_console_url

    until = utc_isoformat(open_until) if open_until else None
    poll = polling_fields(
        request_id, requested_at=requested_at, expires_at=open_until, open_question=True
    )
    return json.dumps(
        {
            **poll,
            "status": "question_open",
            "request_id": str(request_id),
            "open_until": until,
            "message": (
                f"Your wait ended, but the question is still open. {poll['message']} "
                "Do not ask it again and do not guess the answer. "
                "A continuation may also deliver the answer to this session."
                + (f" {note}" if note else "")
            ),
            "approval_console_url": approval_console_url(base_url, request_id),
        }
    )


def _ends_with_caller(tool_name: str, tool_source: str, arguments: dict) -> bool:
    """Whether a held call can no longer run once its caller hung up.

    Questions stay open for later pickup. A connection note is applied at
    quorum, even after the caller disconnects.
    """
    if tool_source != "builtin":
        return True
    return tool_name not in ASKING_TOOLS and tool_name != WRITE_NOTE


async def require_approval(
    tool_name: str,
    tool_source: str,
    account_id: str,
    arguments: dict,
    ctx: Optional[Context] = None,
    workflow_id: Optional[str] = None,
    correlation_id: Optional[str] = None,
    justification: Optional[str] = None,
    return_comment_on_approve: bool = False,
    rule_context: Optional[dict] = None,
    halt_scope: str = "tools",
    requested_timeout_seconds: Optional[int] = None,
    server_name: Optional[str] = None,
    mcp_server_id: Optional[str] = None,
    upstream_name: Optional[str] = None,
    item_columns: Optional[dict] = None,
    file_only: bool = False,
    held_content: Optional[dict] = None,
    caller_attribution: Optional[CallerAttribution] = None,
    original_call_only: bool = False,
    note_proposal: Optional[dict[str, Any]] = None,
    question_default: bool = False,
    async_call_started: float | None = None,
) -> Tuple[bool, str]:
    """Check if tool requires approval and wait for decision with streaming.

    This function checks ToolConfiguration to see if the tool requires approval.
    If approval is required, it creates an approval request, sends notifications,
    and polls for approval status while streaming progress updates via Context.

    Args:
        tool_name: Name of the tool being executed
        tool_source: Tool source type ("builtin" or "mcp")
        account_id: Account ID of the user executing the tool
        arguments: Tool arguments
        ctx: FastMCP Context for streaming progress updates
        workflow_id: Optional approval workflow ID. If provided, uses this workflow directly
                  instead of looking up from tool configuration. Useful for standalone
                  approval requests where no tool configuration exists.
        correlation_id: Optional correlation ID for grouping related audit events.
        justification: Optional justification text provided by the agent explaining
                      why this tool is being called. Injected by DynamicFastMCP when
                      justification_mode is configured on the tool.
        requested_timeout_seconds: Agent wait. May extend the answer deadline
            subject to the account cap.
        rule_context: Snapshot of the policy rule that demanded this approval
                      (see services/approval_rule_context.py). When omitted,
                      falls back to whatever DynamicFastMCP's central policy
                      evaluation stored in ``_rule_context_var``, and finally to
                      the rule this function matches itself in the legacy
                      inline path below. None means no rule was evaluated (e.g.
                      the request_approval builtin) and surfaces omit the
                      explanation rather than invent one.
        item_columns: Human-item columns (services/human_items.py) written on
                      the request right after it is created. None for every
                      approval and for accounts without human items.
        held_content: Original policy-held content for authenticated pending review.
        caller_attribution: Authenticated gateway caller, when outside MCP.
        note_proposal: Server-only caller and revision for a note applied at quorum.
        original_call_only: The caller retains arguments omitted from the record.
        async_call_started: Monotonic start shared by an async fanout.
        question_default: ``ask_user`` named the option to take when nobody
                      answers in time. Whether it applies is a person's setting
                      (services/question_defaults.py).
        file_only: Return as soon as the request exists, with
                      ``{"status": "filed", "request_id": ...}`` as the
                      message, instead of waiting for a decision. Used for
                      human items whose caller does not wait.

    Returns:
        Tuple of (approved: bool, error_message: str)
        - If approved: (True, "")
        - If declined/error: (False, "error message")
    """
    from preloop.utils.reserved_arguments import argument_name_error

    wait_started = monotonic()
    # Scope the approval audit metadata to THIS call: every `require_approval`
    # sets the ContextVar but only `ask_user` consumes it, and many paths
    # below return without producing fresh metadata (allow/deny rules,
    # workflow-not-found, async approval, poll-loop not-found). Clearing up
    # front guarantees a later consumer can never read a stale approval id
    # left behind by a previous call in the same task context.
    _last_approval_meta_var.set(None)
    # The caller runs the tool with these same arguments, so a name no
    # approver would see is refused here, with or without an approval. This
    # also keeps an MCP call from looking like a native one (#2595).
    if refused := argument_name_error(arguments):
        return False, refused
    arguments = dict(arguments)

    async def approved_result(
        comment: str = "",
        *,
        fresh: bool = False,
        session: Optional[AsyncSession] = None,
    ) -> Tuple[bool, str]:
        """Recheck dispatch; only post-human decisions require uncached state."""
        from preloop.models.crud import crud_account_halt
        from preloop.models.db.session import get_async_db_session
        from preloop.services.kill_switch import halted_scopes_async

        async def read_scopes(halt_db: AsyncSession) -> set[str]:
            if fresh:
                return await halt_db.run_sync(
                    lambda sync_db: crud_account_halt.active_scopes(
                        sync_db, account_id=account_id
                    )
                )
            return await halted_scopes_async(halt_db, account_id)

        try:
            if session is not None:
                scopes = await read_scopes(session)
            else:
                async with get_async_db_session() as halt_db:
                    scopes = await read_scopes(halt_db)
            if fresh and tool_source in {"builtin", "mcp"}:
                from preloop.services.dynamic_fastmcp_http import (
                    get_current_user_context,
                )
                from preloop.services.tool_set_access import recheck_after_approval

                caller = get_current_user_context()
                if caller and (
                    caller.api_key_id
                    or caller.oauth_client_id
                    or caller.tool_set_slug
                    or caller.requester_session_digest
                ):
                    allowed = await asyncio.to_thread(
                        recheck_after_approval,
                        caller,
                        tool_name,
                        tool_source,
                        mcp_server_id,
                        upstream_name,
                        arguments,
                    )
                    if not allowed:
                        return (
                            False,
                            "Access denied: tool outside the current tool set (tool_set_denied)",
                        )
            if halt_scope in scopes:
                return False, "Access denied: the account kill switch is active"
        except Exception:
            logger.error("Unable to verify account halt state after approval")
            return False, "Access denied: unable to verify account halt state"
        return True, comment

    try:
        # Check if approval should be bypassed (e.g. during async re-execution
        # of an already-approved tool call).
        from preloop.services.dynamic_fastmcp import (
            _approved_answer_var,
            _approved_comment_var,
            _approved_defaulted_at_var,
            _approved_id_var,
            _builtin_approval_var,
            _bypass_approval_var,
            _rule_workflow_id_var,
        )

        # Only the ordinary policy gate can reuse this decision. An explicit
        # workflow (e.g. a human question or note scope) is a separate request.
        decision = _builtin_approval_var.get()
        if (
            decision is not None
            and tool_source == "builtin"
            and workflow_id is None
            and decision.account_id == account_id
            and decision.tool_name == tool_name
            and decision.correlation_id == correlation_id
        ):
            _builtin_approval_var.set(None)
            _set_last_approval_meta(decision.request_id, "approved")
            return await approved_result(fresh=True)

        if _bypass_approval_var.get(False):
            logger.info(f"Bypassing approval for '{tool_name}' (async re-execution)")
            # Replay still owes the tool its audit metadata: the request id,
            # who answered and the form answer come from the decided record
            # (set by get_approval_status), so an async ask_user returns the
            # same payload as a synchronous one.
            replay_answer = _approved_answer_var.get(None)
            replay_id = _approved_id_var.get(None)
            if replay_id:
                _set_last_approval_meta(
                    replay_id,
                    "approved",
                    answer=replay_answer,
                    defaulted_at=_approved_defaulted_at_var.get(None),
                )
            if return_comment_on_approve:
                # ask_user consumes the approver comment as the human's
                # answer; during replay the original decision's comment is
                # carried in _approved_comment_var (set by
                # get_approval_status) so the answer is not lost.
                return await approved_result(
                    _approved_comment_var.get(None) or "", fresh=True
                )
            return await approved_result(fresh=True)

        from preloop.models.db.session import get_async_db_session
        from preloop.models.crud.tool_configuration import (
            get_tool_config_by_name_and_source_async,
        )
        from preloop.models.crud.approval_workflow import get_approval_workflow_async
        from preloop.services.approval_rule_context import (
            SOURCE_TOOL_ACCESS_RULE,
            SOURCE_TOOL_DEFAULT_WORKFLOW,
            build_rule_context,
            keeps_original_call,
        )

        # DynamicFastMCP's central policy evaluation runs before the tool
        # wrapper and already knows which rule fired; prefer that over
        # anything we rediscover here, and never overwrite an explicit
        # argument.
        if rule_context is None:
            try:
                from preloop.services.dynamic_fastmcp import _rule_context_var

                rule_context = _rule_context_var.get(None)
            except Exception:  # pragma: no cover - contextvar lookup is optional
                rule_context = None

        logger.info(
            f"Checking approval requirement for {tool_source} tool '{tool_name}' "
            f"(account_id={account_id})"
        )

        async with get_async_db_session() as db:
            if tool_source == "mcp" and mcp_server_id is not None:
                from preloop.models.crud.tool_configuration import (
                    get_tool_config_for_route_async,
                )

                config = await get_tool_config_for_route_async(
                    db,
                    account_id=account_id,
                    tool_name=tool_name,
                    tool_source="mcp",
                    mcp_server_id=mcp_server_id,
                    upstream_name=upstream_name,
                )
            else:
                config = await get_tool_config_by_name_and_source_async(
                    db,
                    account_id=account_id,
                    tool_name=tool_name,
                    tool_source=tool_source,
                )
            if not config and tool_source == "builtin":
                alias = TOOL_NAME_ALIASES.get(tool_name)
                if alias:
                    config = await get_tool_config_by_name_and_source_async(
                        db,
                        account_id=account_id,
                        tool_name=alias,
                        tool_source=tool_source,
                    )

            # If workflow_id is provided directly (for standalone requests), use it
            if workflow_id:
                logger.info(
                    f"Using explicitly provided workflow_id={workflow_id} for tool {tool_name}"
                )
                workflow = await get_approval_workflow_async(
                    db, workflow_id=workflow_id, account_id=account_id
                )

                if not workflow:
                    logger.error(f"Provided approval workflow {workflow_id} not found")
                    return (
                        False,
                        f"Error: Approval route with ID '{workflow_id}' not found",
                    )

                # If no config exists, this is a standalone approval request
                # Create a tool config for tracking purposes and persist it
                set_only_builtin = (
                    tool_source == "builtin"
                    and rule_context
                    and rule_context.get("source") == "tool_set"
                )
                if not config and not set_only_builtin:
                    logger.warning(
                        f"No tool configuration found for {tool_name} ({tool_source}), "
                        "creating config for approval tracking"
                    )
                    from preloop.models.crud.tool_configuration import (
                        get_or_create_tool_configuration_async,
                    )
                    from preloop.models.schemas.tool_configuration import (
                        ToolConfigurationCreate,
                    )

                    # Create and persist a minimal tool config
                    config_create = ToolConfigurationCreate(
                        tool_name=tool_name,
                        tool_source=tool_source,
                        account_id=account_id,
                        # Approval tracking must not turn a default into a tool rule.
                        approval_workflow_id=None
                        if getattr(workflow, "workflow_type", None) == "member_rule"
                        or (
                            rule_context
                            and rule_context.get("source")
                            in {"tool_set", "unknown_tools_default"}
                        )
                        else workflow_id,
                        mcp_server_id=mcp_server_id,
                        upstream_name=upstream_name,
                        is_enabled=True,
                        custom_config={},
                    )
                    config = await get_or_create_tool_configuration_async(
                        db, obj_in=config_create, account_id=account_id
                    )
                    logger.info(f"Created tool configuration {config.id} for approval")
            else:
                # Evaluate approval requirement with condition checking

                # Convert async db to sync for the evaluator (it uses sync queries)
                # We'll need to fetch the config and evaluate in the async context
                if not config or not config.approval_workflow_id:
                    logger.info(
                        f"Tool {tool_name} ({tool_source}) does not require approval (no workflow configured)"
                    )
                    return await approved_result(session=db)

                # Check if there are access rules that might override approval requirement
                from sqlalchemy import select

                access_rules_result = await db.execute(
                    select(models.ToolAccessRule)
                    .where(
                        models.ToolAccessRule.tool_configuration_id == config.id,
                        models.ToolAccessRule.account_id == account_id,
                        models.ToolAccessRule.is_enabled.is_(True),
                    )
                    .order_by(models.ToolAccessRule.priority)
                )
                access_rules = list(access_rules_result.scalars())

                logger.info(f"Access rules found: {len(access_rules)}")

                matched_require_approval = False
                for rule in access_rules:
                    logger.debug(
                        "Evaluating approval rule %s: action=%s condition_type=%s arg_keys=%s",
                        rule.id,
                        rule.action,
                        rule.condition_type,
                        sorted(arguments),
                    )

                    if rule.condition_expression:
                        # Evaluate the condition expression
                        try:
                            from preloop.plugins.builtin.argument_evaluator import (
                                ArgumentEvaluator,
                            )

                            evaluator = ArgumentEvaluator()

                            # Normalise expression: prepend 'args.' if missing.
                            # Users configure rules with plain field names,
                            # e.g. "amount > 300" instead of "args.amount > 300".
                            expression = rule.condition_expression.strip()
                            if not expression.startswith("args."):
                                expression = f"args.{expression}"

                            eval_context = {
                                "tool_name": tool_name,
                                "args": arguments,
                                "user_id": str(ctx.request_context.user_context.user_id)
                                if hasattr(ctx, "request_context")
                                and hasattr(ctx.request_context, "user_context")
                                else None,
                                "account_id": str(account_id),
                                "execution_id": None,
                                "trigger_event": {},
                            }

                            matches = await evaluator.evaluate(
                                condition_config={"expression": expression},
                                tool_args=arguments,
                                context=eval_context,
                            )

                            logger.info(f"  - Evaluation result: {matches}")

                            if not matches:
                                continue  # Rule condition didn't match, try next rule
                        except Exception as e:
                            logger.warning(
                                f"Failed to evaluate access rule for {tool_name}: {type(e).__name__}. Skipping rule."
                            )
                            continue
                    # Rule matched (or has no condition expression — unconditional)
                    if rule.action == "allow":
                        logger.info(
                            f"Tool {tool_name} ({tool_source}) allowed by access rule (no approval needed)"
                        )
                        return await approved_result(session=db)
                    elif rule.action == "deny":
                        logger.info(
                            f"Tool {tool_name} ({tool_source}) denied by access rule"
                        )
                        return (False, f"Tool '{tool_name}' is denied by access rule")
                    elif rule.action == "require_approval":
                        matched_require_approval = True
                        # Record WHICH rule gated the call. Only when the
                        # central evaluator did not already hand us one: it
                        # sees the same rules with more context (subject
                        # scoping, also-matched rules) and is authoritative.
                        if rule_context is None:
                            rule_context = build_rule_context(
                                source=SOURCE_TOOL_ACCESS_RULE,
                                decision="require_approval",
                                rule_id=rule.id,
                                rule_name=rule.description,
                                expression=rule.condition_expression,
                                expression_type=rule.condition_type,
                                priority=rule.priority,
                                tool_configuration_id=config.id,
                            )
                        break  # Proceed to approval flow below

                # If access rules exist but none matched, default to allow.
                # This is consistent with workflow_evaluator.py's behavior.
                if access_rules and not matched_require_approval:
                    logger.info(
                        f"Tool {tool_name} ({tool_source}): {len(access_rules)} "
                        f"access rules exist but none matched — default allow"
                    )
                    return await approved_result(session=db)

                if not access_rules and rule_context is None:
                    # No rules exist at all: the tool config itself pins an
                    # approval workflow, so every call is gated whatever the
                    # arguments are. Say that plainly rather than leaving the
                    # approver to guess which rule they cannot find.
                    rule_context = build_rule_context(
                        source=SOURCE_TOOL_DEFAULT_WORKFLOW,
                        decision="require_approval",
                        rule_name="Tool default policy",
                        tool_configuration_id=config.id,
                    )

                # Get approval workflow from tool configuration
                workflow = await get_approval_workflow_async(
                    db, workflow_id=config.approval_workflow_id, account_id=account_id
                )

                if not workflow:
                    logger.error(
                        f"Approval workflow {config.approval_workflow_id} not found for tool {tool_name}"
                    )
                    return (
                        False,
                        f"Error: Approval route not found for tool '{tool_name}'",
                    )

            from preloop.services import approval_edit

            ordinary_gate = not workflow_id or workflow_id == _rule_workflow_id_var.get(
                None
            )
            from preloop.services.member_asks import delivery
            from preloop.services.approval_rule_context import KNOWN_SOURCES

            source = (rule_context or {}).get("source")
            if source in KNOWN_SOURCES or source == "tool_set":
                # Model holds have no MCP request. The gateway stamps their
                # authenticated member separately from the held content.
                identity = _session_context_for_in_band()
                actor = (
                    (rule_context or {}).get("requester_user_id")
                    if source == "model_io_rule"
                    else identity.user_id
                )
                agent_id = (
                    caller_attribution.managed_agent_id
                    if caller_attribution
                    else identity.managed_agent_id
                )
                workflow, rule_context = await delivery(
                    db, workflow, actor, rule_context, agent_id
                )
            run = approval_edit.changed_run.get()
            if (
                run is not None
                and ordinary_gate
                and run.answers(
                    tool_name,
                    tool_source,
                    arguments,
                    (rule_context or {}).get("source"),
                )
            ):
                from preloop.models.crud.approval_request import (
                    get_approval_request_async,
                )

                # The corrected call is on its way as a new call. Its approval
                # counts only on the route the rules ask for now.
                decided = await get_approval_request_async(
                    db, request_id=run.request_id
                )
                if (
                    decided is None
                    or decided.status != "approved"
                    or str(decided.account_id) != str(account_id)
                    or not await approval_edit.same_route(db, decided, workflow.id)
                ):
                    return False, (
                        "Access denied: the changed call now needs a different approval"
                    )
                run.used = True
                _set_last_approval_meta(str(run.request_id), "approved")
                return await approved_result(fresh=True)

            from preloop.services.mcp_code_gateway import refuse_script

            if refuse_script():
                return False, "Read-only Code Mode cannot request approval."

            # Tool requires approval - handle it with streaming
            logger.info(
                f"Tool {tool_name} ({tool_source}) requires approval - initiating approval flow with streaming"
            )

            # Create approval request
            from preloop.services.approval_service import (
                ApprovalService,
                mcp_call_digest,
            )

            base_url = os.getenv("PRELOOP_URL", "http://localhost:8000")
            approval_service = ApprovalService(db, base_url)
            from preloop.services.approval_attribution import (
                current_caller_attribution,
            )

            caller = caller_attribution or current_caller_attribution()
            if (
                caller.runtime_session_id is None
                and caller.managed_agent_id is not None
                and caller.execution_id is None
            ):
                caller = replace(
                    caller,
                    runtime_session_id=await _hooked_call_session(
                        db,
                        account_id=account_id,
                        managed_agent_id=caller.managed_agent_id,
                        tool_name=tool_name,
                        arguments=arguments,
                        justification=justification,
                    ),
                )

            from preloop.services.approval_window import (
                agent_wait,
                resolve_approval_window,
            )

            from preloop.models.crud.approval_request import account_for_window

            window_flow = await _flow_for_execution(db, caller.execution_id, account_id)
            window = resolve_approval_window(
                requested_seconds=requested_timeout_seconds,
                tool_name=tool_name if tool_source == "builtin" else "",
                flow=window_flow,
                workflow=workflow,
                account=await account_for_window(db, account_id),
            )
            logger.info("Approval window for %s: %s", tool_name, window.describe())

            # These decisions redact the durable record. The original caller
            # retains the exact request and can continue without replay.
            original_call_only = original_call_only or keeps_original_call(
                tool_name, {**(rule_context or {}), "tool_source": tool_source}
            )
            from preloop.services.dynamic_fastmcp_http import get_current_user_context

            from preloop.models.crud.tool_sets import ToolSurface

            tool_set_caller = get_current_user_context()
            surface = getattr(tool_set_caller, "tool_surface", None)
            if isinstance(surface, ToolSurface):
                from preloop.services.tool_set_access import builtin_enabled_for_replay

                # Set membership cannot override an account or subject disable.
                # Keep the original operation alive if polling cannot replay it.
                poller = "get_approval_status"
                poll_action, _, _ = surface.decision(None, poller)
                original_call_only = (
                    original_call_only
                    or poll_action != "allow"
                    or poller in (tool_set_caller.mcp_proxy_server_names or {})
                    or not await db.run_sync(
                        lambda sync_db: builtin_enabled_for_replay(
                            sync_db, account_id, poller, tool_set_caller, scoped=True
                        )
                    )
                )
                rule_context = {
                    **(rule_context or {}),
                    "tool_set_caller": tool_set_caller.set_approval_caller(),
                }
            restricted = (
                getattr(tool_set_caller, "credential_type", None)
                == "restricted_runtime"
            )
            if restricted:
                # Registry requests predate this dispatch and lack a resource
                # binding. Keep them inline, just like a hidden poller.
                from preloop.services.dynamic_fastmcp import _grant_dispatch_var

                catalogue = tool_set_caller.mcp_tools_cache or []
                if (
                    tool_source != "mcp"
                    or (rule_context or {}).get("registry_approval_request_id")
                    or _grant_dispatch_var.get() is None
                    or not any(t.name == "get_approval_status" for t in catalogue)
                    or "get_approval_status"
                    in (tool_set_caller.mcp_proxy_server_names or {})
                ):
                    original_call_only = True
            async_enabled = not original_call_only and bool(
                getattr(workflow, "async_approval_enabled", False)
            )
            # A replayable async call starts with the same exclusive ownership
            # as a blocking call. On timeout or disconnect its locked handoff
            # lets either the status tool or an identical retry claim it.
            async_hold = (
                async_enabled
                and not restricted
                and not caller.execution_id
                and not file_only
                and not item_columns
                and held_content is None
                and not (rule_context or {}).get("registry_approval_request_id")
                and _ends_with_caller(tool_name, tool_source, arguments)
            )
            return_immediately = async_enabled and not async_hold
            if original_call_only and note_proposal is None:
                rule_context = {**(rule_context or {}), "original_call_only": True}

            blocking_limit = agent_wait(
                requested_timeout_seconds,
                getattr(workflow, "blocking_wait_seconds", None),
            )
            rule_context = {
                **(rule_context or {}),
                "answer_window_source": window.source,
            }
            # Neither a short agent wait nor extending a short flow may turn
            # a previously fail-closed request into approval on silence.
            floor = settings.approval_timeout_auto_approve_min_seconds
            flow_seconds = getattr(window_flow, "approval_window_seconds", None)
            if any(
                isinstance(value, int) and 0 < value < floor
                for value in (requested_timeout_seconds, flow_seconds)
            ):
                rule_context["short_wait_fail_closed"] = True
            if question_default:
                rule_context["default_wait_seconds"] = requested_timeout_seconds or max(
                    blocking_limit, settings.approval_timeout_auto_approve_min_seconds
                )
            waiting_request_id = uuid.uuid4()
            # A caller that hangs up leaves its request to be taken back by
            # the same call. A question, a filed item and a call that only its
            # own process can finish have rules of their own.
            may_rejoin = (
                (tool_source == "mcp" or ctx is not None or async_hold)
                and config is not None
                and not original_call_only
                and not return_immediately
                and not file_only
                and not item_columns
                and held_content is None
                and not (rule_context or {}).get("registry_approval_request_id")
                and _ends_with_caller(tool_name, tool_source, arguments)
            )
            retry_digest = (
                mcp_call_digest(account_id, arguments) if may_rejoin else None
            )
            held = approval_edit.held_call.get()
            if held is not None and not held.covers(tool_name, tool_source, arguments):
                held = None
            if (
                held is not None
                and ordinary_gate
                and config is not None
                and not original_call_only
                and not file_only
                and not item_columns
                and held_content is None
            ):
                edit_binding = held.binding
            else:
                edit_binding = approval_edit.not_offered(
                    approval_edit.TOOL_SET
                    if isinstance(surface, ToolSurface)
                    else approval_edit.NO_PATH
                )
            if note_proposal is not None:
                # The server applies this exact call at quorum. Neither corrections
                # nor generic replay can substitute different instructions.
                edit_binding = {
                    **approval_edit.not_offered(approval_edit.NO_PATH),
                    "note_proposal": note_proposal,
                }
            # A question outside a flow run outlives the wait of this call.
            question_digest = _question_digest(
                tool_name, tool_source, arguments, caller, filed=file_only
            )
            question_outlives = (
                tool_source == "builtin" and tool_name in ASKING_TOOLS and not file_only
            )
            # Questions whose ended wait this call resumed: it must end again.
            resumed_waits: list[uuid.UUID] = []
            rejoined = False
            reasked = None
            try:
                # Create approval request and send notification
                registry_request_id = (rule_context or {}).get(
                    "registry_approval_request_id"
                )
                if registry_request_id:
                    from preloop.models.crud.approval_request import (
                        get_approval_request_async,
                    )

                    approval_request = await get_approval_request_async(
                        db, request_id=registry_request_id
                    )
                    if approval_request is None or str(
                        approval_request.account_id
                    ) != str(account_id):
                        return False, "Registry approval is unavailable"
                else:
                    if tool_source == "mcp":
                        from preloop.services.dynamic_fastmcp import _grant_dispatch_var

                        snapshot = _grant_dispatch_var.get()
                        rule_context = {
                            **(
                                {"upstream_identity": snapshot.identity}
                                if snapshot
                                else {}
                            ),
                            **(rule_context or {}),
                            **(
                                {
                                    "poll_resource": {
                                        "server_id": str(
                                            snapshot.client_config["server_id"]
                                        ),
                                        "tool": snapshot.upstream_name,
                                    }
                                }
                                if restricted and snapshot
                                else {}
                            ),
                            "mcp_execution": "poll" if return_immediately else "inline",
                        }
                    elif async_hold:
                        rule_context = {
                            **(rule_context or {}),
                            "mcp_execution": "inline",
                        }
                    elif return_immediately and not file_only and note_proposal is None:
                        # A built-in tool under this route also runs only when
                        # its agent asks again. A filed item runs nothing.
                        rule_context = {**(rule_context or {}), "mcp_execution": "poll"}
                    if question_default:
                        rule_context = {
                            **(rule_context or {}),
                            question_defaults.WANTED_KEY: True,
                        }
                    if question_digest is not None:
                        from preloop.models.crud.approval_request import (
                            QUESTION_DIGEST,
                            WAIT_ENDED_AT,
                            ask_again,
                        )
                        from preloop.models.crud import crud_account_halt

                        # Serialize the empty lookup with creation for concurrent repeats.
                        if (
                            caller.managed_agent_id is not None
                            or caller.api_key_id is not None
                        ):
                            await db.run_sync(
                                lambda session: crud_account_halt.lock_account(
                                    session, account_id=account_id
                                )
                            )

                        rule_context = {
                            **(rule_context or {}),
                            QUESTION_DIGEST: question_digest,
                        }
                        if return_immediately:
                            # No inline reader. Record the continuation before
                            # delivery so an immediate answer is never lost.
                            rule_context[WAIT_ENDED_AT] = datetime.now(
                                timezone.utc
                            ).isoformat()
                        # The same question from the same agent, while one is
                        # open, is one item with a count: it is not asked twice.
                        reasked = await ask_again(
                            db,
                            account_id=account_id,
                            managed_agent_id=caller.managed_agent_id,
                            api_key_id=caller.api_key_id,
                            digest=question_digest,
                            tool_name=tool_name,
                            workflow_id=workflow.id,
                            runtime_session_id=caller.runtime_session_id,
                            waiting=not return_immediately,
                            on_wait_resumed=resumed_waits.append,
                        )
                    if retry_digest is not None:
                        from preloop.models.crud.approval_request import (
                            left_call,
                            rejoin_call,
                        )

                        left = await left_call(
                            db,
                            account_id=account_id,
                            digest=retry_digest,
                            tool_name=tool_name,
                            tool_configuration_id=config.id,
                            approval_workflow_id=workflow.id,
                            managed_agent_id=caller.managed_agent_id,
                            api_key_id=caller.api_key_id,
                            runtime_session_id=caller.runtime_session_id,
                            execution_id=caller.execution_id,
                            same_key=restricted,
                        )
                        if left is not None:
                            # Known before it is taken, so a disconnect at any
                            # point from here on leaves it again.
                            fresh_request_id = waiting_request_id
                            waiting_request_id = left
                            reasked = await rejoin_call(
                                db, left, rule_context=rule_context or {}
                            )
                            rejoined = reasked is not None
                            if reasked is None:
                                waiting_request_id = fresh_request_id
                            elif reasked.status == "pending":
                                # Open pages learn that somebody waits again.
                                await approval_service._broadcast_approval_update(
                                    reasked, "updated", webhook=False
                                )
                    approval_request = (
                        reasked
                        or await approval_service.create_and_notify(
                            request_id=waiting_request_id,
                            account_id=account_id,
                            tool_configuration_id=config.id if config else None,
                            approval_workflow=workflow,
                            tool_name=tool_name,
                            tool_args=arguments,
                            agent_reasoning=justification,
                            # Attribution from the authenticated MCP caller. Without
                            # it a gated builtin (ask_user, request_approval, any
                            # proxied tool) landed on the approval pages with no agent,
                            # no key and no session, and rendered as "AI agent".
                            execution_id=caller.execution_id,
                            managed_agent_id=caller.managed_agent_id,
                            runtime_session_id=caller.runtime_session_id,
                            managed_agent_name=caller.managed_agent_name,
                            api_key_id=caller.api_key_id,
                            rule_context={
                                **(rule_context or {}),
                                "tool_source": tool_source,
                            },
                            timeout_seconds=window.seconds,
                            server_name=server_name,
                            edit_binding=edit_binding,
                            **(
                                {"held_content": held_content}
                                if held_content is not None
                                else {}
                            ),
                        )
                    )

                # Extract every value needed past this point into plain
                # locals, then release this session BEFORE any waiting
                # starts. A session held across the approval wait pins one
                # pooled connection per pending approval for up to the
                # workflow timeout; a handful of concurrent pending
                # approvals then exhaust the async engine's pool. Keeping
                # ORM instances alive across the wait is not safe either:
                # attribute access after a commit can silently re-begin a
                # transaction on this session.
                approval_request_id = approval_request.id
                waiting_request_id = approval_request_id
                if item_columns and reasked is None:
                    from preloop.models.crud import human_items as crud_items

                    columns = dict(item_columns)
                    await db.run_sync(
                        lambda sync_db: crud_items.set_item_fields(
                            sync_db, request_id=approval_request_id, **columns
                        )
                    )
                    await db.refresh(approval_request)
                if file_only:
                    filed_status = approval_request.status
                    await db.close()
                    return (
                        False,
                        json.dumps(
                            {
                                "status": "filed",
                                "request_id": str(approval_request_id),
                                "request_status": filed_status,
                            }
                        ),
                    )
                approval_request_expires_at = approval_request.expires_at
                requested_at = getattr(approval_request, "requested_at", None)
                timeout_approval = (
                    getattr(approval_request, "timeout_decision", None) == "approve"
                )
                timeout_notice = (
                    approval_request.timeout_approval_notice
                    if timeout_approval
                    else None
                )
                default_pending = (
                    question_default
                    and question_defaults.has_timeout_default(approval_request)
                )
                if default_pending:
                    timeout_notice = question_defaults.agent_notice(approval_request)
                elif question_default:
                    # Asked all the same, and it ends as if no default was named.
                    timeout_notice = question_defaults.refusal_text(
                        question_defaults.refused(approval_request)
                    )
                from preloop.services.sensitive_data.reference import (
                    is_reference_record,
                )

                # A joined request can hold a correction. The call that asks is
                # still the one the agent sent.
                stored_args = (
                    approval_edit.original_arguments(approval_request)
                    if approval_edit.is_edited(approval_request)
                    else approval_request.tool_args
                )
                replayable = not is_reference_record(stored_args) and (
                    not isinstance(stored_args, dict) or stored_args == arguments
                )
                if not replayable:
                    # Only this call has the original arguments. The durable
                    # copy must never run with redacted input.
                    retry_digest = None
                    if not question_outlives:
                        original_call_only = True
                        return_immediately = False
                resolved_workflow_id = workflow.id
                from types import SimpleNamespace

                comment_workflow = SimpleNamespace(
                    approval_config=dict(workflow.approval_config or {})
                )
                workflow_name = workflow.name
                workflow_approval_type = workflow.approval_type
                # The poll loop is bounded by the resolved window, not by the
                # workflow default: they are the same number unless the flow
                # or the tool asked for a longer one.
                workflow_timeout_seconds = window.seconds
                blocking_limit = min(blocking_limit, workflow_timeout_seconds)
                if async_hold and replayable:
                    blocking_limit = min(blocking_limit, ASYNC_WAIT_SECONDS)
                    if async_call_started is not None:
                        wait_started = async_call_started
                if (
                    rejoined or reasked is not None or original_call_only
                ) and isinstance(approval_request_expires_at, datetime):
                    # The deadline a person sees does not move with a retry.
                    from math import ceil

                    deadline = approval_request_expires_at
                    remaining = (
                        (deadline - datetime.now(deadline.tzinfo)).total_seconds()
                        if deadline.tzinfo
                        else (deadline - datetime.utcnow()).total_seconds()
                    )
                    workflow_timeout_seconds = max(1, ceil(remaining))
                workflow_approver_user_ids = list(workflow.approver_user_ids or [])
                workflow_escalation_user_ids = workflow.escalation_user_ids
                workflow_escalation_team_ids = workflow.escalation_team_ids
                # The remainder of this function (event logging, in-band
                # delivery, polling) uses fresh short-lived sessions only.
                await db.close()

                # Derive notification channel from approval_type
                notification_channels = (
                    [workflow_approval_type] if workflow_approval_type else ["manual"]
                )
                channels_display = ", ".join(notification_channels)

                logger.warning(
                    "Approval required: tool=%s request_id=%s arg_keys=%s timeout_seconds=%s",
                    tool_name,
                    approval_request_id,
                    sorted(arguments),
                    workflow_timeout_seconds,
                )

                # Record initial events in the event log
                from preloop.models.models.approval_event import (
                    ApprovalEvent as ApprovalEventModel,
                )

                # Timeline events for creation and channel fan-outs are
                # recorded by ApprovalService (create_approval_request /
                # send_notifications) so every approval path gets identical
                # entries — the helper no longer duplicates them here.

                # In-session (in-band) delivery for question-style approvals:
                # if the asking session's runtime has a live Agent Control
                # connection, surface the question as an audited turn in that
                # session so the human does not have to switch devices. Best
                # effort; the remote channels above remain authoritative and
                # first-answer-wins is enforced on the approval record.
                delivered_in_band = False
                if (
                    reasked is None
                    and tool_source == "builtin"
                    and tool_name in _QUESTION_TOOLS
                ):
                    delivered_in_band = await _deliver_question_in_band(
                        tool_name=tool_name,
                        arguments=arguments,
                        account_id=account_id,
                        approval_request_id=approval_request_id,
                        expires_at=approval_request_expires_at,
                        base_url=base_url,
                    )
                    if delivered_in_band:
                        async with get_async_db_session() as event_db:
                            event_db.add(
                                ApprovalEventModel(
                                    approval_request_id=approval_request_id,
                                    account_id=account_id,
                                    event_type="notification_sent",
                                    detail=(
                                        "Question delivered in-session via "
                                        "agent control channel"
                                    ),
                                )
                            )
                            await event_db.commit()

                async def pending_response() -> str:
                    """Describe how the caller can retrieve the decision and result."""
                    # Build approver display names
                    approver_display = []
                    if workflow_approver_user_ids and not restricted:
                        # Resolve the routed members in their account
                        try:
                            from preloop.models.crud import crud_user

                            async with get_async_db_session() as user_db:
                                approver_display = await user_db.run_sync(
                                    lambda session: [
                                        member_name(user)
                                        for user in crud_user.get_by_ids(
                                            session,
                                            account_id=account_id,
                                            user_ids=workflow_approver_user_ids,
                                        )
                                    ]
                                )
                        except Exception:
                            approver_display = [
                                str(uid) for uid in workflow_approver_user_ids
                            ]

                    poll = polling_fields(
                        approval_request_id,
                        requested_at=requested_at,
                        expires_at=approval_request_expires_at,
                        fallback_seconds=workflow_timeout_seconds,
                        open_question=question_outlives,
                    )

                    from preloop.services.ask_user_inband import (
                        approval_console_url,
                        approval_mobile_deep_link,
                    )

                    # Token-free deep links to THIS question (issue #130).
                    # Safe to show to the agent: acting on them requires an
                    # authenticated console/mobile session, so they cannot be
                    # used to self-approve (unlike the tokenized approval_url,
                    # which stays notification-only — see NOTE below).
                    console_url = approval_console_url(base_url, approval_request_id)
                    mobile_link = approval_mobile_deep_link(approval_request_id)

                    if question_outlives:
                        pickup = (
                            "The question stays open after your wait. "
                            "Collect the answer here. Do not ask again."
                        )
                    elif registry_request_id:
                        pickup = "This is an access decision. Check access again after approval."
                    elif note_proposal is not None:
                        pickup = "Poll to collect the result. Do not resubmit the note."
                    else:
                        pickup = (
                            "Polling runs the approved call and returns its result. "
                            "Do not resubmit the original call."
                        )

                    async_response = {
                        "status": "pending_approval",
                        "route": str(workflow_name),
                        "request_id": str(approval_request_id),
                        "message": (
                            f"This tool call triggered approval route '{workflow_name}'. "
                            f"Approval request has been sent to {', '.join(approver_display) if approver_display else 'configured approvers'} "
                            f"via {channels_display}. "
                            + (f"{timeout_notice} " if timeout_notice else "")
                            + f"If the user is present, show them this link to answer directly: "
                            f"{console_url} (mobile: {mobile_link}). "
                            f"{poll['message']} "
                            + pickup
                            + " Report a decline, cancellation or expiry to the user."
                        ),
                        "approval_console_url": console_url,
                        "approval_mobile_link": mobile_link,
                        "poll_interval_seconds": poll["poll_interval_seconds"],
                        "timeout_seconds": poll["timeout_seconds"],
                        "open_until": utc_isoformat(approval_request_expires_at)
                        if isinstance(approval_request_expires_at, datetime)
                        else None,
                        "channels": notification_channels,
                        # NOTE: the tokenized approval_url stays intentionally
                        # excluded from the agent-visible response. That URL
                        # contains a bearer token; exposing it would let the
                        # agent self-approve. It is delivered only via trusted
                        # notification channels (email, Slack, mobile push,
                        # web UI). The console/mobile links above carry no
                        # token and require an authenticated human session.
                    }
                    if approver_display:
                        async_response["approvers"] = approver_display

                    # The same state for programs, next to where a decision
                    # is put. The text above stays as every client knows it.
                    outcomes = mcp_approval_outcomes.get()
                    if outcomes is not None:
                        outcomes.append(
                            PendingApproval(
                                request_id=str(approval_request_id),
                                poll_interval_seconds=poll["poll_interval_seconds"],
                                timeout_seconds=poll["timeout_seconds"],
                            )
                        )
                    return json.dumps(async_response)

                # Preserve the immediate handoff for questions and managed runs.
                if return_immediately:
                    # Park a long-running flow before returning polling instructions.
                    if _beyond_async_polling(workflow_timeout_seconds):
                        parked_payload = await _park_and_build_payload(
                            execution_id=caller.execution_id,
                            approval_request_id=approval_request_id,
                            expires_at=approval_request_expires_at,
                            window_seconds=workflow_timeout_seconds,
                            tool_name=tool_name,
                            arguments=arguments,
                            base_url=base_url,
                            timeout_notice=timeout_notice,
                        )
                        if parked_payload is not None:
                            return (False, parked_payload)

                    logger.info(
                        f"Async approval enabled for workflow '{workflow_name}' - "
                        f"returning immediately with polling instructions"
                    )

                    return False, await pending_response()

                # A window longer than the in-process wait is a park at
                # request time. The park row is committed inside
                # ``_park_and_build_payload`` before this return, so a
                # transport that closes without delivering the tool result
                # still leaves a park request for the orchestrator. The
                # short wait below is only for windows the human can answer
                # before a park would be worth a container restart.
                from preloop.services.approval_window import should_park

                if not original_call_only and should_park(workflow_timeout_seconds):
                    parked_payload = await _park_and_build_payload(
                        execution_id=caller.execution_id,
                        approval_request_id=approval_request_id,
                        expires_at=approval_request_expires_at,
                        window_seconds=workflow_timeout_seconds,
                        tool_name=tool_name,
                        arguments=arguments,
                        base_url=base_url,
                        timeout_notice=timeout_notice,
                    )
                    if parked_payload is not None:
                        return (False, parked_payload)

                from fastmcp.server.dependencies import get_context

                from preloop.services.ask_user_inband import approval_console_url

                if ctx is None:
                    # Result-policy gates run outside the registered tool wrapper.
                    try:
                        ctx = get_context()
                    except RuntimeError:
                        pass  # A non-MCP caller has no progress channel.

                waiting_message = (
                    "Waiting for approval in Preloop: "
                    + approval_console_url(base_url, approval_request_id)
                )
                if ctx:
                    try:
                        await ctx.report_progress(
                            progress=0, total=100, message=waiting_message
                        )
                    except Exception as e:
                        logger.debug(
                            "Approval progress unavailable: %s", type(e).__name__
                        )

                # Polling loop with progress updates. Every poll uses a fresh
                # short-lived session; no session is held across the sleep.
                timeout_seconds = workflow_timeout_seconds
                elapsed = 0.0
                bounded_wait = (
                    not question_outlives
                    and replayable
                    and not original_call_only
                    and not registry_request_id
                )
                escalation_triggered = False

                # Check if escalation is configured
                has_escalation = (
                    not original_call_only
                    and not timeout_approval
                    and bool(
                        workflow_escalation_user_ids or workflow_escalation_team_ids
                    )
                )
                logger.info(
                    f"[Polling] Escalation configured: {has_escalation}, "
                    f"escalation_user_ids={workflow_escalation_user_ids}, "
                    f"escalation_team_ids={workflow_escalation_team_ids}"
                )

                # A human item's waiter is a live signal ("now" urgency):
                # stamp it like a token-bearing read, at most every 15 s.
                stamp_every = 15.0
                next_stamp = 0.0
                while True:
                    if item_columns and elapsed >= next_stamp:
                        next_stamp = elapsed + stamp_every
                        await _stamp_item_poll(approval_request_id)
                    # Check approval status with fresh database session
                    from preloop.models.crud.approval_request import (
                        get_approval_request_async,
                    )

                    async with get_async_db_session() as poll_db:
                        current_request = await get_approval_request_async(
                            poll_db, request_id=approval_request_id
                        )
                        if (
                            current_request is not None
                            and current_request.status == "pending"
                            and elapsed >= timeout_seconds
                            and (not has_escalation or escalation_triggered)
                            # A question outlives this wait; see below.
                            and not question_outlives
                        ):
                            update_service = ApprovalService(poll_db, base_url)
                            # The row lock makes a decision racing the deadline
                            # win if it was committed first.
                            current_request = await update_service.expire_request(
                                approval_request_id,
                                reason="approval_window",
                                detail="Expired: no response within the approval window",
                            )
                        # Extract needed fields before session closes to avoid DetachedInstanceError
                        current_status = (
                            current_request.status if current_request else None
                        )
                        current_comment = (
                            current_request.approver_comment
                            if current_request
                            else None
                        )
                        from preloop.services.external_approval import (
                            hide_agent_comment,
                            handoff_reference,
                        )

                        if current_request:
                            reference = getattr(
                                current_request, "external_reference", None
                            )
                            if isinstance(reference, str):
                                handoff_reference.set(reference)
                            if hide_agent_comment(current_request, comment_workflow):
                                current_comment = None
                        # The form answer, when this request carried one.
                        current_answer = (
                            getattr(current_request, "structured_answer", None)
                            if current_request
                            else None
                        )
                        current_resolved_at = (
                            current_request.resolved_at if current_request else None
                        )
                        current_defaulted_at = (
                            current_request.defaulted_at
                            if question_default
                            and current_request is not None
                            and current_request.answered_via == "default"
                            else None
                        )
                        corrected = approval_edit.is_edited(current_request)
                        dismissed = is_dismissed(current_request)
                        outcome = None
                        if current_status in (
                            "approved",
                            "declined",
                            "cancelled",
                            "expired",
                        ):
                            outcome = await poll_db.run_sync(
                                lambda session, request=current_request: (
                                    read_approval_outcome(
                                        session,
                                        request,
                                        workflow=comment_workflow,
                                    )
                                )
                            )

                    logger.info(
                        f"[Polling] Checked approval status: {current_status if current_status else 'NOT_FOUND'} "
                        f"(elapsed: {elapsed}s, escalation_triggered: {escalation_triggered})"
                    )

                    if not current_request:
                        return (
                            False,
                            f"Error: Approval request {approval_request_id} not found",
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
                        outcomes = mcp_approval_outcomes.get()
                        if (
                            isinstance(outcome, ApprovalOutcome)
                            and outcomes is not None
                        ):
                            outcomes.append(outcome)
                        _set_last_approval_meta(
                            approval_request_id,
                            current_status,
                            resolved_at=current_resolved_at,
                            responded_by=outcome.decided_by
                            if isinstance(outcome, ApprovalOutcome)
                            else None,
                            answer=current_answer,
                            defaulted_at=current_defaulted_at,
                        )
                        break

                    if registry_request_id and elapsed >= blocking_limit:
                        # Registry approval changes future access. This invocation
                        # cannot assume it or execute the administrative request.
                        return False, await pending_response()
                    if (
                        bounded_wait
                        and max(elapsed, monotonic() - wait_started) >= blocking_limit
                    ):
                        if note_proposal is not None:
                            return False, await pending_response()
                        from preloop.models.crud.approval_request import (
                            hand_off_pending_call,
                        )

                        async with get_async_db_session() as handoff_db:
                            transferred = await hand_off_pending_call(
                                handoff_db, approval_request_id, digest=retry_digest
                            )
                            if transferred:
                                if not question_default:
                                    timeout_notice = transferred.timeout_approval_notice
                                # From here on an approval runs the call only
                                # when the agent asks again: open pages say so.
                                await ApprovalService(
                                    handoff_db, base_url
                                )._broadcast_approval_update(
                                    transferred, "updated", webhook=False
                                )
                        if transferred:
                            return False, await pending_response()
                        # A concurrent decision won the lock. Read its outcome.
                        continue

                    if (
                        question_outlives
                        and max(elapsed, monotonic() - wait_started) >= blocking_limit
                    ):
                        from preloop.models.crud.approval_request import (
                            mark_wait_ended,
                        )

                        # The wait is over, the question is not: it stays
                        # open and its answer is delivered, not read here.
                        async with get_async_db_session() as ended_db:
                            still_open = await mark_wait_ended(
                                ended_db, approval_request_id
                            )
                            if still_open is not None:
                                await ApprovalService(
                                    ended_db, base_url
                                )._broadcast_approval_update(
                                    still_open, "updated", webhook=False
                                )
                        if still_open is not None:
                            return False, _still_open(
                                approval_request_id,
                                approval_request_expires_at
                                if isinstance(approval_request_expires_at, datetime)
                                else None,
                                base_url,
                                requested_at=requested_at,
                                note=timeout_notice if question_default else None,
                            )
                        # A decision came first. Read it on the next pass.
                        continue

                    # Fallback for a park that could not be recorded at request
                    # time (the execution row was not live yet). Windows at or
                    # under the threshold never park here: should_park is
                    # false for them, and they keep this in-process wait.
                    if not original_call_only and elapsed >= int(
                        settings.approval_park_after_seconds
                    ):
                        parked_payload = await _park_and_build_payload(
                            execution_id=caller.execution_id,
                            approval_request_id=approval_request_id,
                            expires_at=approval_request_expires_at,
                            window_seconds=window.seconds,
                            tool_name=tool_name,
                            arguments=arguments,
                            base_url=base_url,
                            timeout_notice=timeout_notice,
                        )
                        if parked_payload is not None:
                            return (False, parked_payload)

                    # An initial timeout either expires above or begins escalation.
                    if (
                        not question_outlives
                        and elapsed >= timeout_seconds
                        and not escalation_triggered
                    ):
                        if has_escalation:
                            # Use row-level locking to prevent duplicate escalation
                            # when multiple workers are polling the same request
                            async with get_async_db_session() as escalation_db:
                                from preloop.models.crud.approval_request import (
                                    get_approval_request_for_update_async,
                                )

                                # Lock the row and check if already escalated
                                fresh_request = (
                                    await get_approval_request_for_update_async(
                                        escalation_db, request_id=approval_request_id
                                    )
                                )

                                if not fresh_request:
                                    logger.warning(
                                        f"[Polling] Request {approval_request_id} not found during escalation"
                                    )
                                    escalation_triggered = True
                                    continue

                                # Check if another worker already escalated
                                if fresh_request.escalation_triggered_at is not None:
                                    logger.info(
                                        f"[Polling] Escalation already triggered by another worker at "
                                        f"{fresh_request.escalation_triggered_at}"
                                    )
                                    escalation_triggered = True
                                    # Reset elapsed based on when escalation was triggered
                                    elapsed = 0
                                    continue

                                logger.info(
                                    f"[Polling] Initial timeout reached, triggering escalation for request {approval_request_id}"
                                )
                                escalation_triggered = True

                                # Mark escalation as triggered and extend timeout
                                fresh_request.escalation_triggered_at = (
                                    datetime.utcnow()
                                )
                                new_expires_at = datetime.utcnow() + timedelta(
                                    seconds=timeout_seconds
                                )
                                if not question_outlives:
                                    fresh_request.expires_at = new_expires_at
                                await escalation_db.commit()

                                escalation_service = ApprovalService(
                                    escalation_db, base_url
                                )

                                # Re-fetch the workflow in this session rather
                                # than reusing an instance loaded before the
                                # wait started.
                                escalation_workflow = await get_approval_workflow_async(
                                    escalation_db,
                                    workflow_id=resolved_workflow_id,
                                    account_id=account_id,
                                )

                                # Send escalation notifications
                                await escalation_service._send_escalation_notifications(
                                    fresh_request, escalation_workflow
                                )

                                # Broadcast escalation event
                                await escalation_service._broadcast_approval_update(
                                    fresh_request,
                                    "escalated",
                                    extra_data={
                                        "new_expires_at": utc_isoformat(new_expires_at)
                                    },
                                )

                                logger.info(
                                    f"[Polling] Escalation triggered, new timeout: {new_expires_at}"
                                )

                            # Send escalation notification via Context (outside DB transaction)
                            if ctx:
                                try:
                                    escalation_message = "Escalating approval request - notifying escalation contacts"
                                    await ctx.report_progress(
                                        progress=50,
                                        total=100,
                                        message=escalation_message,
                                    )
                                    logger.info(
                                        f"[Polling] Sent escalation notification: {escalation_message}"
                                    )
                                except Exception as e:
                                    logger.error(
                                        f"Failed to send escalation notification: {type(e).__name__}"
                                    )

                            # Reset elapsed for escalation period
                            elapsed = 0
                            continue

                    elapsed += await wait_tick(
                        ctx if elapsed else None,
                        waiting_message,
                        elapsed=elapsed,
                        total=timeout_seconds,
                        started=wait_started,
                        limit=blocking_limit
                        if bounded_wait or question_outlives
                        else None,
                    )

                # Send completion notification with final status
                if ctx:
                    try:
                        # Determine final status message
                        if final_status == "approved":
                            status_message = "Approved"
                            if final_comment:
                                status_message += f": {final_comment}"
                        elif final_status == "declined":
                            status_message = "Declined"
                            if final_comment:
                                status_message += f": {final_comment}"
                        elif final_status == "cancelled":
                            status_message = (
                                "Closed without a decision"
                                if dismissed
                                else "Request cancelled"
                            )
                        else:
                            status_message = f"Approval {final_status}"

                        await ctx.report_progress(
                            progress=100, total=100, message=status_message
                        )
                        logger.info(
                            "Approval completion sent: request_id=%s",
                            approval_request_id,
                        )
                    except Exception as e:
                        logger.error(
                            f"Failed to send completion notification: {type(e).__name__}"
                        )

                # Check final status
                if final_status == "declined":
                    logger.warning(f"Tool {tool_name} execution declined")
                    comment = f": {final_comment}" if final_comment else ""
                    return (False, f"Tool execution declined{comment}")
                elif final_status == "expired":
                    if question_default and timeout_notice and not default_pending:
                        return False, f"{EXPIRED_APPROVAL_MESSAGE} {timeout_notice}"
                    return False, EXPIRED_APPROVAL_MESSAGE
                elif final_status == "cancelled":
                    logger.warning(f"Tool {tool_name} execution cancelled")
                    if dismissed:
                        return False, DISMISSED_MESSAGE
                    return (False, "Tool execution cancelled")
                elif final_status != "approved":
                    logger.error(
                        f"Unexpected approval status for tool {tool_name}: {final_status}"
                    )
                    return (
                        False,
                        f"Unexpected approval status: {final_status}",
                    )

                if corrected:
                    # The approval is for other arguments than this call has.
                    # They run as a new call, once, by the caller of the tool.
                    from preloop.models.crud.approval_request import (
                        hand_over_changed_call,
                    )

                    if held is not None:
                        async with get_async_db_session() as changed_db:
                            if await hand_over_changed_call(
                                changed_db, approval_request_id, digest=retry_digest
                            ):
                                held.approved_request_id = str(approval_request_id)
                    return False, (
                        "A person changed the arguments of this call before "
                        "approving it. This original call did not run."
                    )

                # Approved! Continue with execution. When the caller asked for
                # it (ask_user, where the "comment" is the human's answer),
                # return the approver comment as the second element; the default
                # stays (True, "") so tool-gating callers are unaffected.
                logger.warning(
                    f"✅ Tool {tool_name} APPROVED - proceeding with execution"
                )
                if note_proposal is not None:
                    # No dispatch remains. The vote already stored the outcome.
                    return True, ""
                if return_comment_on_approve:
                    return await approved_result(final_comment or "", fresh=True)
                return await approved_result(fresh=True)

            except asyncio.CancelledError:
                if not registry_request_id and _ends_with_caller(
                    tool_name, tool_source, arguments
                ):
                    import anyio
                    from preloop.models.crud.approval_request import (
                        mark_caller_left,
                        mark_caller_stopped,
                    )

                    with anyio.CancelScope(shield=True):
                        # Release any locks taken before cancellation before the
                        # independent transaction records the stopped waiter.
                        await db.rollback()
                        async with get_async_db_session() as stopped_db:
                            if retry_digest is not None:
                                stopped = await mark_caller_left(
                                    stopped_db, waiting_request_id, digest=retry_digest
                                )
                            else:
                                stopped = await mark_caller_stopped(
                                    stopped_db, waiting_request_id
                                )
                            if stopped:
                                service = ApprovalService(stopped_db, base_url)
                                await service._broadcast_approval_update(
                                    stopped, "updated", webhook=False
                                )
                elif question_outlives or resumed_waits or question_default:
                    import anyio
                    from preloop.models.crud.approval_request import mark_wait_ended

                    with anyio.CancelScope(shield=True):
                        # The caller disconnected. Its question stays open, and
                        # from now on its answer is delivered: nothing reads it
                        # from this call any more.
                        await db.rollback()
                        async with get_async_db_session() as ended_db:
                            # This id is not known yet when the caller left
                            # while the repeat was being counted.
                            ended = await mark_wait_ended(
                                ended_db,
                                resumed_waits[0]
                                if resumed_waits
                                else waiting_request_id,
                            )
                            if ended:
                                await ApprovalService(
                                    ended_db, base_url
                                )._broadcast_approval_update(
                                    ended, "updated", webhook=False
                                )
                raise
            except NoteApprovalLimitError as exc:
                return False, json.dumps(
                    {
                        "ok": False,
                        "error": {
                            "code": "note_approval_rate_limited",
                            "message": str(exc),
                        },
                    }
                )
            except Exception as e:
                logger.error(
                    f"Approval flow error for tool {tool_name}: {type(e).__name__}"
                )
                return (False, f"Approval error: {str(e)}")

    except Exception as e:
        logger.error(f"Error checking approval requirement: {type(e).__name__}")
        # SECURITY: fail CLOSED. If the approval check itself fails (DB outage,
        # workflow lookup error, etc.) we must block rather than execute — a
        # tool gated behind ``require_approval`` must never run un-approved just
        # because an infrastructure error prevented the check. The inner
        # approval-flow error path (above) already fails closed; keep this
        # outer handler consistent.
        return (
            False,
            "Approval check failed and the tool call was blocked as a safety "
            "measure. Please retry.",
        )
