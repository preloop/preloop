"""Initialize and configure the DynamicFastMCP server with all default tools.

IMPORTANT: Tool descriptions and schemas must match shared defs in
preloop.tools.builtin_defs (and BUILTIN_TOOLS in tools.py).
"""

import asyncio
import logging
import weakref
from copy import deepcopy
from datetime import UTC, datetime
from time import monotonic
from typing import Annotated, Any, Literal, Optional
from uuid import UUID

from fastmcp import Context
from pydantic import Field
from fastmcp.tools import FunctionTool
from fastmcp.tools import ToolResult

from sqlalchemy.ext.asyncio import AsyncSession

from preloop.models import models
from preloop.services.dynamic_mcp_server import UserContext
from preloop.services.approval_helper import require_approval
from preloop.services.audit.async_writer import outbox_enabled
from preloop.services.dynamic_fastmcp import (
    DynamicFastMCP,
    _rule_workflow_id_var,
    _correlation_id_var,
    _justification_var,
    create_dynamic_mcp_server,
    flow_allowed_tool_names,
)
from preloop.utils.approval_closure import DISMISSED_MESSAGE, is_dismissed
from preloop.tools.builtin_defs import (
    ASK_USER_TOOL,
    DEPOSIT_ARTIFACT_TOOL,
    REPORT_OUTCOME_TOOL,
    GET_ARTIFACT_TOOL,
    SEARCH_ARTIFACTS_TOOL,
    GET_EXECUTION_TOOL,
    GET_ISSUE_DESCRIPTION,
    GET_PULL_REQUEST_DESCRIPTION,
    GET_ISSUE_SCHEMA,
    PERMISSION_PROMPT_TOOL,
    PR_PROJECT_PARAMETER_DESCRIPTION,
    REVIEWED_COMMIT_DESCRIPTION,
    PULL_REQUEST_PARAMETER_DESCRIPTION,
    REQUEST_APPROVAL_TOOL,
    RESOLVE_SBOM_UPSTREAMS_TOOL,
    RUN_FLOW_TOOL,
    SEARCH_SESSIONS_DEFAULT_LIMIT,
    LIST_SESSIONS_TOOL,
    SEARCH_SESSIONS_TOOL,
    SEND_NOTE_TOOL,
    UPDATE_ISSUE_DESCRIPTION,
    UPDATE_ISSUE_SCHEMA,
)

logger = logging.getLogger(__name__)


class CancelScopeErrorFilter(logging.Filter):
    """Filter out benign cancel scope errors from nested MCP sessions.

    When proxying tools to external MCP servers, we create nested MCP sessions
    (Preloop as server, MCPClient as client). This causes harmless cancel
    scope cleanup errors that don't affect functionality. This filter suppresses
    those specific errors to avoid log spam.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Return False to suppress the log record, True to keep it."""
        # Filter out the specific cancel scope error from session cleanup
        if record.levelname == "ERROR" and "crashed" in record.getMessage():
            # Check if this is the benign cancel scope error
            if hasattr(record, "exc_info") and record.exc_info:
                # The exception might be an ExceptionGroup, need to check recursively
                exc = record.exc_info[1]
                if self._contains_cancel_scope_error(exc):
                    return False  # Suppress this specific error
        return True  # Keep all other log records

    def _contains_cancel_scope_error(self, exc: BaseException) -> bool:
        """Check if exception or its nested exceptions contain cancel scope error."""
        # Check the exception message
        exc_str = str(exc)
        if "Attempted to exit a cancel scope" in exc_str:
            return True

        # Check if it's an ExceptionGroup and recurse into sub-exceptions
        if hasattr(exc, "exceptions"):
            for sub_exc in exc.exceptions:
                if self._contains_cancel_scope_error(sub_exc):
                    return True

        # Check __cause__ and __context__
        if exc.__cause__ and self._contains_cancel_scope_error(exc.__cause__):
            return True
        if exc.__context__ and self._contains_cancel_scope_error(exc.__context__):
            return True

        return False


def _mcp_caller_principal(user_context: Any) -> Optional[tuple[str, str]]:
    """The caller's ``(type, id)`` runtime principal, when its credential has one."""
    principal_type = getattr(user_context, "runtime_principal_type", None)
    principal_id = getattr(user_context, "runtime_principal_id", None)
    if principal_type and principal_id:
        return str(principal_type), str(principal_id)
    return None


def _mcp_caller_session_ids(
    db: Any, user_context: Any, caller_session_id: Optional[str] = None
) -> list:
    """The runtime sessions this MCP call was made from (#1045).

    A session-bound key names its session. A durable enrolled-agent key does
    not, so the harness's own session header on the MCP request is resolved
    against the caller's principal; see
    :func:`preloop.services.agent_session_lineage.caller_session_ids`.
    """
    from preloop.services.agent_session_lineage import caller_session_ids

    try:
        from fastmcp.server.dependencies import get_http_headers

        headers = get_http_headers(include_all=True)
    except Exception:  # noqa: BLE001 - no HTTP request (stdio, tests)
        headers = {}
    principal = _mcp_caller_principal(user_context) or (None, None)
    return caller_session_ids(
        db,
        account_id=user_context.account_id,
        bound_runtime_session_id=getattr(user_context, "runtime_session_id", None),
        principal_type=principal[0],
        principal_id=principal[1],
        headers=headers,
        caller_session_id=caller_session_id,
    )


async def _can_poll_flow_approval(
    db: AsyncSession, caller: UserContext, request: models.ApprovalRequest
) -> bool:
    """Check execution ownership before applying the Flow tool allow-list."""
    from preloop.models.crud.approval_request import is_approval_continuation

    execution = caller.flow_execution_id
    if not execution:
        return False
    if str(request.execution_id) == str(execution):
        return True

    # A human park creates a new execution with a new runtime key. Only the
    # linked continuation inherits this specific request.
    if (
        _mcp_caller_principal(caller) != ("flow_execution", str(execution))
        or not caller.flow_id
        or not caller.user_id
        or not caller.api_key_id
        or caller.allowed_flow_tools is None
        or str(request.managed_agent_id) != str(caller.managed_agent_id)
    ):
        return False
    return await is_approval_continuation(
        db,
        request=request,
        flow_id=caller.flow_id,
        execution_id=execution,
        user_id=caller.user_id,
    )


def _is_new_key_of_agent(caller: UserContext, request: models.ApprovalRequest) -> bool:
    """Whether the caller is the agent that asked, with another key of its own.

    Replacing the key of an agent must not strand the call it waits for. The
    agent is the principal here, so the agent must be named on both sides and
    be the same one. A caller without an agent has only its key to go by.

    Args:
        caller: The authenticated caller.
        request: The request being read.

    Returns:
        True when only the key differs.
    """
    agent = getattr(caller, "managed_agent_id", None)
    return bool(
        agent
        and getattr(caller, "api_key_id", None)
        and request.managed_agent_id
        and str(request.managed_agent_id) == str(agent)
    )


async def _can_poll_approval(
    db: AsyncSession,
    caller: UserContext,
    request: models.ApprovalRequest,
    *,
    ctx: Any = None,
) -> bool:
    """Check ownership before expiry, timeline access or cached result delivery."""
    from preloop.models.crud import crud_restricted_runtime

    if str(request.account_id) != str(caller.account_id):
        return False
    context = request.rule_context or {}
    if "tool_set_caller" in context:
        if context["tool_set_caller"] != caller.set_approval_caller():
            return False
    elif getattr(caller, "tool_surface", None) is not None:
        return False

    restricted = getattr(caller, "credential_type", None) == "restricted_runtime"
    resource = context.get("poll_resource")
    if restricted or resource is not None:
        if (
            not restricted
            or not isinstance(resource, dict)
            or context.get("mcp_execution") != "poll"
            or "mcp:write" not in (caller.api_key_scopes or ())
            or not request.tool_configuration
            or request.tool_configuration.tool_source != "mcp"
            or request.tool_name not in (caller.mcp_proxy_server_names or {})
        ):
            return False
        for field in ("api_key_id", "managed_agent_id", "runtime_session_id"):
            value = getattr(request, field)
            if not value or str(value) != getattr(caller, field):
                return False
        try:
            await db.run_sync(
                lambda session: crud_restricted_runtime.authorize(
                    session,
                    account_id=UUID(caller.account_id),
                    api_key_id=UUID(caller.api_key_id),
                    scope="mcp:write",
                    server_id=UUID(resource["server_id"]),
                    upstream_tool=resource["tool"],
                )
            )
        except (ValueError, KeyError, TypeError):
            return False
    else:
        execution = getattr(caller, "flow_execution_id", None)
        if execution:
            if not await _can_poll_flow_approval(db, caller, request):
                return False
        elif (
            getattr(caller, "managed_agent_id", None)
            or (
                getattr(request, "managed_agent_id", None)
                and context.get("mcp_execution") == "poll"
            )
            or getattr(caller, "runtime_session_id", None)
            or getattr(caller, "allowed_flow_tools", None) is not None
        ):
            if not (
                getattr(caller, "api_key_id", None)
                or getattr(caller, "managed_agent_id", None)
            ):
                return False
            for field in ("api_key_id", "managed_agent_id", "runtime_session_id"):
                if str(getattr(request, field)) == str(getattr(caller, field, None)):
                    continue
                if field == "api_key_id" and _is_new_key_of_agent(caller, request):
                    continue
                if (
                    field == "runtime_session_id"
                    and request.runtime_session_id
                    and not getattr(caller, "runtime_session_id", None)
                    and request.managed_agent_id
                    and context.get("mcp_execution") == "poll"
                ):
                    from preloop.services.approval_wake import secret_url
                    from preloop.services.mcp_approval_session import asking_session

                    sent = {"request_id": str(request.id)}
                    # The hook reported the call with the URL that dispatch removed.
                    if url := secret_url.get():
                        sent["wake_url"] = url
                    found = await asking_session(
                        db,
                        account_id=caller.account_id,
                        managed_agent_id=request.managed_agent_id,
                        ctx=ctx,
                        tool_name="get_approval_status",
                        arguments=sent,
                    )
                    if found == request.runtime_session_id:
                        continue
                return False
        allowed = getattr(caller, "allowed_flow_tools", None)
        if allowed is not None and request.tool_name not in flow_allowed_tool_names(
            allowed, caller
        ):
            return False
    return True


def _is_builtin_question(request: models.ApprovalRequest) -> bool:
    """Distinguish a question with a continuation from a same-named proxy."""
    from preloop.utils.approval_origin import is_asking_tool

    return is_asking_tool(request.tool_name, request.tool_args, request.rule_context)


async def _wait_for_replay(
    db: AsyncSession,
    request: models.ApprovalRequest,
    ctx: Optional[Context],
    *,
    managed_poll: bool = False,
) -> bool:
    """Wait without a connection, then require a fresh ownership check and lock."""
    from preloop.models.crud.approval_request import get_approval_request_async
    from preloop.models.db.session import get_async_db_session
    from preloop.services.approval_polling import (
        ASYNC_WAIT_SECONDS,
        seconds_until,
        wait_tick,
    )
    from preloop.services.approval_window import agent_wait

    context = request.rule_context or {}
    if (
        context.get("mcp_execution") != "poll"
        or context.get("original_call_only")
        or context.get("poll_resource")
        or request.execution_id
        or _is_builtin_question(request)
        or not request.approval_workflow
        or not request.approval_workflow.async_approval_enabled
    ):
        return False

    limit = float(
        agent_wait(ASYNC_WAIT_SECONDS, request.approval_workflow.blocking_wait_seconds)
    )
    if request.expires_at:
        limit = min(limit, seconds_until(request.expires_at))
    if limit <= 0:
        return False

    request_id = request.id
    started = monotonic()
    deadline = started + limit
    # Return the account and request locks as well as the connection. Closing
    # also detaches the old row so it cannot mask a concurrent replay claim.
    if managed_poll:
        await db.commit()
    await db.close()
    elapsed = 0.0
    while elapsed < limit and monotonic() < deadline:
        elapsed += await wait_tick(
            ctx,
            "Waiting for approval in Preloop",
            elapsed=elapsed,
            total=limit,
            started=started,
            limit=limit,
        )
        if elapsed >= limit or monotonic() >= deadline:
            break
        async with get_async_db_session() as reader:
            current = await get_approval_request_async(reader, request_id)
            if current is None or current.status != "pending":
                break
    return True


async def _announce_replay(approval_id: Any, call_state: str | None = None) -> None:
    """Refresh open pages when a call or its webhook changes.

    Best effort and bounded: a slow broker never holds up the call itself.

    Args:
        approval_id: The approval request whose call it is.
        call_state: Running or final call state. Omit for a wake receipt.
    """
    from preloop.models.crud.approval_request import get_approval_request_async
    from preloop.models.db.session import get_async_db_session
    from preloop.services.approval_service import ApprovalService

    try:
        async with asyncio.timeout(2):
            async with get_async_db_session() as db:
                request = await get_approval_request_async(db, approval_id)
                if request is not None:
                    await ApprovalService(db, "")._broadcast_approval_update(
                        request,
                        "updated",
                        {"call_state": call_state}
                        if call_state
                        else {"wake_state": request.wake_state},
                        webhook=False,
                    )
    except Exception as exc:  # noqa: BLE001 - the page catches up on its next read
        logger.warning("Replay announcement failed: %s", type(exc).__name__)


async def _approval_correlation_id(account_id: Any, approval_id: Any) -> Optional[str]:
    """Correlation id of the tool call that created an approval, if recorded.

    Args:
        account_id: The approval's account.
        approval_id: The approval request id.

    Returns:
        The id, or ``None`` when it cannot be read; the replay then sends no
        correlation id rather than the polling call's.
    """
    from preloop.models.crud.audit_log import crud_audit_log
    from preloop.models.db.session import get_async_db_session

    try:
        async with get_async_db_session() as db:
            found = await db.run_sync(
                lambda session: crud_audit_log.get_approval_correlation_id(
                    session, account_id=account_id, approval_id=approval_id
                )
            )
        return found if isinstance(found, str) else None
    except Exception as exc:
        logger.warning("Approval correlation id unavailable (%s)", type(exc).__name__)
        return None


def _artifact_block(block: dict):
    """Validate one shared-mapping block dict into an MCP ``ContentBlock``."""
    from mcp.types import ContentBlock
    from pydantic import TypeAdapter

    return TypeAdapter(ContentBlock).validate_python(block)


def initialize_mcp_with_tools() -> DynamicFastMCP:
    """Initialize DynamicFastMCP and register all default tools.

    This function creates a DynamicFastMCP instance and registers all 8 default
    tools from the current MCP implementation.

    Returns:
        Configured DynamicFastMCP instance
    """
    # Install filter to suppress benign cancel scope errors from nested MCP sessions
    mcp_manager_logger = logging.getLogger("mcp.server.streamable_http_manager")
    cancel_scope_filter = CancelScopeErrorFilter()
    mcp_manager_logger.addFilter(cancel_scope_filter)
    logger.info("Installed cancel scope error filter for nested MCP session cleanup")

    # Create server
    from preloop.services.flow_definition_tools import register_flow_definition_tools
    from preloop.services.ci_health.tool import register_ci_health_tool
    from preloop.services.flow_state_tools import register_flow_state_tools

    from preloop.services.management_tools import register_management_tools

    mcp = create_dynamic_mcp_server()
    register_management_tools(mcp)
    register_flow_definition_tools(mcp)
    register_flow_state_tools(mcp)
    register_ci_health_tool(mcp)

    # Import the MCP router functions (existing tool implementations)
    from preloop.api.endpoints import mcp as mcp_router

    # Register Tool 1: get_issue
    async def get_issue(
        issue: str | int,
        include: list[str] | None = None,
        ctx: Optional[Context] = None,
    ) -> str:
        """Check the approval rules before reading an issue."""
        # Models often send a bare issue number as a JSON integer.
        issue = str(issue)
        # Get user context for approval checking
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()

        if not user_context:
            return "Error: No user context available"

        # Check approval with streaming
        approved, error = await require_approval(
            tool_name="get_issue",
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={"issue": issue, "include": include},
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
            justification=_justification_var.get(None),
        )

        if not approved:
            return error

        result = await mcp_router.get_issue(issue, include=include)
        return result.model_dump_json()

    get_issue_tool = FunctionTool.from_function(
        get_issue, description=GET_ISSUE_DESCRIPTION
    )
    get_issue_tool.parameters = deepcopy(GET_ISSUE_SCHEMA)
    mcp.add_tool(get_issue_tool)

    # Register Tool 2: create_issue
    @mcp.tool()
    async def create_issue(
        project: str,
        title: str,
        description: str,
        labels: list[str] | None = None,
        assignee: str | None = None,
        priority: str | None = None,
        status: str | None = None,
        ctx: Optional[Context] = None,
    ) -> str:
        """Create a new issue in a project."""
        # Get user context for approval checking
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()

        if not user_context:
            return "Error: No user context available"

        # Check approval with streaming
        approved, error = await require_approval(
            tool_name="create_issue",
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={
                "project": project,
                "title": title,
                "description": description,
                "labels": labels,
                "assignee": assignee,
                "priority": priority,
                "status": status,
            },
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
            justification=_justification_var.get(None),
        )

        if not approved:
            return error

        result = await mcp_router.create_issue(
            project=project,
            title=title,
            description=description,
            labels=labels,
            assignee=assignee,
            priority=priority,
            status=status,
        )
        return result.model_dump_json()

    # Register Tool 3: update_issue
    async def update_issue(
        issue: str | int,
        title: str | None = None,
        description: str | None = None,
        status: str | None = None,
        priority: str | None = None,
        assignee: str | None = None,
        labels: list[str] | None = None,
        add_reaction: str | None = None,
        remove_reaction: str | None = None,
        expected_revision: str | None = None,
        assessment: str | None = None,
        complexity_label: str | None = None,
        risk_label: str | None = None,
        readiness_label: str | None = None,
        ctx: Optional[Context] = None,
    ) -> str:
        """Check the approval rules before updating an issue."""
        issue = str(issue)
        # Get user context for approval checking
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()

        if not user_context:
            return "Error: No user context available"

        arguments = {
            "issue": issue,
            "title": title,
            "description": description,
            "status": status,
            "priority": priority,
            "assignee": assignee,
            "labels": labels,
            "add_reaction": add_reaction,
            "remove_reaction": remove_reaction,
            "expected_revision": expected_revision,
            "assessment": assessment,
            "complexity_label": complexity_label,
            "risk_label": risk_label,
            "readiness_label": readiness_label,
        }

        # Check approval with streaming
        approved, error = await require_approval(
            tool_name="update_issue",
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments=arguments,
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
            justification=_justification_var.get(None),
        )

        if not approved:
            return error

        result = await mcp_router.update_issue(**arguments)
        return result.model_dump_json()

    update_issue_tool = FunctionTool.from_function(
        update_issue, description=UPDATE_ISSUE_DESCRIPTION
    )
    update_issue_tool.parameters = deepcopy(UPDATE_ISSUE_SCHEMA)
    mcp.add_tool(update_issue_tool)

    # Register Tool 4: search_issues
    @mcp.tool()
    async def search_issues(
        query: str,
        project: str | None = None,
        limit: int = 10,
        ctx: Optional[Context] = None,
    ) -> str:
        """Search issues and comments across connected trackers using similarity or fulltext search. Read-only."""
        # Get user context for approval checking
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()

        if not user_context:
            return "Error: No user context available"

        # Check approval with streaming
        approved, error = await require_approval(
            tool_name="search_issues",
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={"query": query, "project": project, "limit": limit},
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
            justification=_justification_var.get(None),
        )

        if not approved:
            return error

        result = await mcp_router.search_issues(
            query=query,
            project=project,
            limit=limit,
        )
        return result.model_dump_json()

    # Register Tool 4 (alias): search (deprecated alias for search_issues, removed in 0.18.0)
    @mcp.tool()
    async def search(
        query: str,
        project: str | None = None,
        limit: int = 10,
        ctx: Optional[Context] = None,
    ) -> str:
        """Search for issues and comments in connected trackers. (Deprecated: use search_issues instead. Will be removed in 0.18.0.)"""
        # Get user context for approval checking
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()

        if not user_context:
            return "Error: No user context available"

        # Check approval with streaming
        approved, error = await require_approval(
            tool_name="search",
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={"query": query, "project": project, "limit": limit},
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
            justification=_justification_var.get(None),
        )

        if not approved:
            return error

        result = await mcp_router.search_issues(
            query=query,
            project=project,
            limit=limit,
        )
        return result.model_dump_json()

    # Register Tool 5: estimate_compliance
    @mcp.tool()
    async def estimate_compliance(
        issues: list[str],
        compliance_metric: str = "DoR",
        ctx: Optional[Context] = None,
    ) -> str:
        """Estimate compliance for a list of issues provided as URLs or issue keys."""
        # Get user context for approval checking
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()

        if not user_context:
            return "Error: No user context available"

        # Debug: Check if Context is being passed
        logger.info(f"estimate_compliance called with Context: {ctx is not None}")
        if ctx:
            logger.info(f"Context type: {type(ctx)}")
            logger.info(
                f"Context has report_progress: {hasattr(ctx, 'report_progress')}"
            )

        # Check approval with streaming
        approved, error = await require_approval(
            tool_name="estimate_compliance",
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={"issues": issues, "compliance_metric": compliance_metric},
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
            justification=_justification_var.get(None),
        )

        if not approved:
            return error

        result = await mcp_router.estimate_compliance(
            issues=issues,
            compliance_metric=compliance_metric,
        )
        return result.model_dump_json()

    # Register Tool 6: improve_compliance
    @mcp.tool()
    async def improve_compliance(
        issues: list[str],
        compliance_metric: str = "DoR",
        ctx: Optional[Context] = None,
    ) -> str:
        """Get suggestions to improve compliance for a list of issues."""
        # Get user context for approval checking
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()

        if not user_context:
            return "Error: No user context available"

        # Check approval with streaming
        approved, error = await require_approval(
            tool_name="improve_compliance",
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={"issues": issues, "compliance_metric": compliance_metric},
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
            justification=_justification_var.get(None),
        )

        if not approved:
            return error

        result = await mcp_router.improve_compliance(
            issues=issues,
            compliance_metric=compliance_metric,
        )
        return result.model_dump_json()

    # Register Tool 7: request_approval (standalone approval request)
    # Shared metadata: tools.builtin_defs.REQUEST_APPROVAL_TOOL
    @mcp.tool(description=REQUEST_APPROVAL_TOOL["description"], output_schema=None)
    async def request_approval(
        operation: str,
        context: str,
        reasoning: str,
        caller: str | None = None,
        approval_workflow: Annotated[str | None, Field(deprecated=True)] = None,
        approval_route: str | None = None,
        publication_candidates: list[dict[str, str]] | None = None,
        items: list[dict[str, Any]] | None = None,
        input_schema: dict[str, Any] | None = None,
        timeout_seconds: int | None = None,
        ctx: Optional[Context] = None,
    ) -> str | ToolResult:
        """Request approval for an operation before executing it.

        Optional ``publication_candidates`` freeze isolated-publication
        destinations. Context text is not publication authority.

        When the decision itself needs structured input (a reason per item,
        an expiry, a scope), pass ``items`` (the rows the decision is about)
        and ``input_schema`` (the shape of the answer). The approver then
        fills a form and the validated JSON comes back with the approval,
        instead of a paragraph somebody has to parse.
        """
        # Get user context
        from preloop.services.dynamic_fastmcp_http import get_current_user_context
        from preloop.models.db.session import get_db_session
        from preloop.models.crud import crud_approval_workflow

        if approval_route is not None:
            if approval_workflow is not None and approval_route != approval_workflow:
                return ToolResult(
                    content="Error: Conflicting approval route names",
                    structured_content={"error_code": "approval_route_conflict"},
                    is_error=True,
                )
            approval_workflow = approval_route
        user_context = get_current_user_context()

        if not user_context:
            return "Error: No user context available"

        account_id = user_context.account_id

        publication_scope: dict[str, Any] | None = None
        if publication_candidates:
            from preloop.services.product_provenance import (
                ProductProvenanceError,
                publication_approval_tool_scope,
            )

            try:
                publication_scope = publication_approval_tool_scope(
                    publication_candidates
                )
            except (ProductProvenanceError, TypeError, ValueError):
                return (
                    "Error: publication_candidates must be objects with "
                    "repository_url, branch, base, and a 40-character head_sha. "
                    "Context text is not publication authority."
                )

        # Auto-populate caller if not provided
        if not caller:
            # Try to build caller from available context
            caller_parts = []

            # Try to get flow execution info from Context if available
            flow_name = None
            agent_type = None
            if ctx and hasattr(ctx, "request_context"):
                try:
                    # Check if we have flow execution context
                    request_ctx = ctx.request_context
                    if hasattr(request_ctx, "flow_execution"):
                        exec_ctx = request_ctx.flow_execution
                        if hasattr(exec_ctx, "flow_name"):
                            flow_name = exec_ctx.flow_name
                        if hasattr(exec_ctx, "agent_type"):
                            agent_type = exec_ctx.agent_type
                except Exception as e:
                    logger.debug(f"Could not extract flow context: {e}")

            # Build caller string from available info
            if flow_name:
                caller_parts.append(f"Flow: {flow_name}")
            if agent_type:
                caller_parts.append(f"Agent: {agent_type}")
            # Tool arguments can be repeated to a shared destination. Never
            # copy an email fallback or a generated membership handle here.
            from preloop.models.crud.member_display import member_name
            from preloop.services.approval_attribution import shared_caller

            if getattr(user_context, "runtime_principal_type", None) == "mcp_oauth":
                caller_parts.append(
                    shared_caller(user_context.runtime_principal_name) or "MCP client"
                )
            else:
                name = member_name(user_context, fallback="")
                if name and "@" not in name:
                    caller_parts.append(f"User: {name}")
            caller = " | ".join(caller_parts) if caller_parts else "AI Agent"

        # Get the approval workflow
        workflow_id = None
        db = next(get_db_session())
        try:
            if approval_workflow:
                # Look up workflow by name
                workflow = crud_approval_workflow.get_by_name(
                    db, account_id=account_id, name=approval_workflow
                )
                if not workflow:
                    return ToolResult(
                        content=f"Error: Approval route '{approval_workflow}' not found for your account",
                        structured_content={"error_code": "approval_route_not_found"},
                        is_error=True,
                    )
                workflow_id = str(workflow.id)
                approval_workflow = getattr(workflow, "name", approval_workflow)
            else:
                # No workflow specified, use the default workflow
                default_workflow = crud_approval_workflow.get_default(
                    db, account_id=account_id
                )
                if not default_workflow:
                    return ToolResult(
                        content="Error: No default approval route found for your account. Please create an approval route first.",
                        structured_content={"error_code": "approval_route_missing"},
                        is_error=True,
                    )
                workflow_id = str(default_workflow.id)
                approval_workflow = getattr(default_workflow, "name", None)
        finally:
            db.close()

        # Build arguments dict for the approval request
        arguments: dict[str, Any] = {
            "operation": operation,
            "caller": caller,
            "context": context,
            "reasoning": reasoning,
        }
        if publication_scope:
            arguments.update(publication_scope)

        # Optional decision form. Refused here rather than rendered as a
        # blank page: a schema the console cannot draw is the agent's
        # mistake, and the agent is the one that can fix it.
        from preloop.services.question_schema import (
            QuestionSchemaError,
            normalize_input_schema,
            normalize_items,
            validate_schema_items,
        )

        dropped_item_keys: set[str] = set()
        try:
            normalized_schema = normalize_input_schema(input_schema)
            normalized_items = normalize_items(items, dropped_keys=dropped_item_keys)
            validate_schema_items(normalized_schema, normalized_items)
        except QuestionSchemaError as schema_error:
            return f"Error: {schema_error}"
        if normalized_items:
            arguments["items"] = normalized_items
        if normalized_schema:
            arguments["input_schema"] = normalized_schema
        if dropped_item_keys:
            arguments["dropped_item_keys"] = sorted(dropped_item_keys)

        # Request approval using the standard approval helper
        approved, error = await require_approval(
            tool_name="request_approval",
            tool_source="builtin",
            account_id=account_id,
            arguments=arguments,
            workflow_id=workflow_id if workflow_id else None,
            ctx=ctx,
            requested_timeout_seconds=timeout_seconds,
        )

        if not approved:
            # Async-approval workflows return immediately with a pending
            # payload (request id + deep links + polling instructions). Pass
            # it through so the human can decide and the agent can poll.
            if error and error.lstrip().startswith("{"):
                try:
                    import json as _json

                    payload = _json.loads(error)
                except ValueError:
                    payload = None
                if isinstance(payload, dict) and payload.get("status") in (
                    "pending_approval",
                    "question_open",
                    # The execution is being parked: this is not a denial, and
                    # the payload tells the agent to stop rather than poll.
                    "parked_for_human",
                ):
                    payload["route"] = approval_workflow or "default"
                    return ToolResult(
                        content=_json.dumps(payload), structured_content=payload
                    )
            return f"Approval denied: {error}"

        granted = (
            f"Approval granted for operation: {operation}\n"
            f"Caller: {caller}\n"
            f"Route used: {approval_workflow or 'default'}"
        )
        if not normalized_schema:
            return ToolResult(
                content=granted,
                structured_content={
                    "status": "approved",
                    "route": approval_workflow or "default",
                    "route_id": workflow_id,
                    "message": granted,
                },
            )

        # A form was attached, so the decision carries data: hand the agent
        # the validated JSON (and the identity that filled it) rather than
        # make it read the approval back out of a sentence.
        from preloop.services.approval_helper import consume_last_approval_meta

        meta = consume_last_approval_meta() or {}
        import json as _json

        decision = {
            "status": "approved",
            "route": approval_workflow or "default",
            "route_id": workflow_id,
            "answer": meta.get("answer"),
            "approval_id": meta.get("request_id"),
            "answered_by": meta.get("responded_by"),
            "answered_at": meta.get("resolved_at"),
        }
        return ToolResult(
            content=granted + "\n" + _json.dumps(decision), structured_content=decision
        )

    # Register Tool 7b: ask_user (shared metadata: tools.builtin_defs.ASK_USER_TOOL)
    @mcp.tool(description=ASK_USER_TOOL["description"], output_schema=None)
    async def ask_user(
        question: str,
        options: list[str] | None = None,
        allow_free_text: bool = True,
        context: str | None = None,
        items: list[dict[str, Any]] | None = None,
        input_schema: dict[str, Any] | None = None,
        approval_workflow: Annotated[str | None, Field(deprecated=True)] = None,
        approval_route: str | None = None,
        timeout_seconds: Annotated[
            int | None,
            Field(
                description=ASK_USER_TOOL["schema"]["properties"]["timeout_seconds"][
                    "description"
                ]
            ),
        ] = None,
        default_option: Annotated[
            str | None,
            Field(
                description=ASK_USER_TOOL["schema"]["properties"]["default_option"][
                    "description"
                ]
            ),
        ] = None,
        ctx: Optional[Context] = None,
    ) -> str | ToolResult:
        """Ask the human a question and wait for their answer.

        Offer multiple-choice ``options`` and/or allow a free-text reply
        (``allow_free_text``). Returns the user's answer as text. Unlike a plain
        approval, this is a question: the human's chosen option or typed answer
        is returned so the agent can act on it.

        For anything with structure, pass ``items`` (the rows the question is
        about: findings, files, hosts) and ``input_schema`` (the shape of the
        answer, in the subset documented in services/question_schema.py). The
        console then renders a form (a table with a checkbox and a reason per
        row, switches, selects) and this tool returns the validated JSON. Ask
        for JSON in free text and you will get prose: a text box is not a
        form.
        """
        from preloop.services.dynamic_fastmcp_http import get_current_user_context
        from preloop.services import human_items

        if approval_route is not None:
            if approval_workflow is not None and approval_route != approval_workflow:
                return ToolResult(
                    content="Error: Conflicting approval route names",
                    structured_content={"error_code": "approval_route_conflict"},
                    is_error=True,
                )
            approval_workflow = approval_route
        user_context = get_current_user_context()
        if not user_context:
            return "Error: No user context available"

        account_id = user_context.account_id

        # Human items ("Needs you") are behind a per-account flag. Without
        # it the extra parameters are not in the advertised schema and are
        # refused, so the call behaves exactly as before the feature.
        # The item parameters are not in this function's signature (so the
        # registered schema, the catalog and replay stay as they were); a
        # flagged account's schema advertises them and DynamicFastMCP's
        # call_tool lifts them out of the arguments into this variable.
        item_values = {
            name: value
            for name, value in (human_items.ask_user_item_args.get() or {}).items()
            if name in human_items.ITEM_PARAMETERS
        }
        item_given = sorted(k for k, v in item_values.items() if v is not None)
        item_spec = None

        # Resolve the workflow to route the question to a human (same rules as
        # request_approval: named workflow, else the account default). The
        # same session reads the account's human-items flag.
        workflow_id, route_name, workflow_error, meta = (
            human_items.resolve_question_workflow(account_id, approval_workflow)
        )
        flagged = human_items.human_items_enabled(meta)
        if item_given and not flagged:
            return "Error: Unexpected argument(s) for ask_user: " + ", ".join(
                item_given
            )
        if workflow_error:
            return ToolResult(
                content=workflow_error,
                structured_content={
                    "error_code": "approval_route_not_found"
                    if approval_workflow
                    else "approval_route_missing"
                },
                is_error=True,
            )

        normalized_options = [str(o) for o in (options or []) if str(o).strip()]

        if flagged:
            try:
                item_spec = human_items.validate_item_arguments(
                    options=normalized_options, meta_data=meta, **item_values
                )
            except human_items.HumanItemError as item_error:
                return f"Error: {item_error}"

        default = (default_option or "").strip() or None
        if default is not None:
            problem = None
            if input_schema:
                problem = "default_option cannot fill a form; leave out input_schema"
            elif normalized_options and default not in normalized_options:
                problem = "default_option must be one of the options"
            elif item_spec is not None and item_spec.kind != "decide":
                problem = "default_option is only for decide items"
            elif item_spec is not None and not item_spec.waiting:
                problem = (
                    "nobody waits for this item, so it has no window: give "
                    "default_option a due date and apply_default_at_due"
                )
            if problem:
                return f"Error: {problem}"

        # A form the console cannot draw is refused here, while the agent can
        # still fix it, rather than delivered to a human as a blank page.
        from preloop.services.question_schema import (
            QuestionSchemaError,
            normalize_input_schema,
            normalize_items,
            validate_schema_items,
        )

        dropped_item_keys: set[str] = set()
        try:
            normalized_schema = normalize_input_schema(input_schema)
            normalized_items = normalize_items(items, dropped_keys=dropped_item_keys)
            validate_schema_items(normalized_schema, normalized_items)
        except QuestionSchemaError as schema_error:
            return f"Error: {schema_error}"

        # The question payload rides in tool_args (JSONB): the response schema
        # exposes it (is_question/question/question_options/allow_free_text/
        # question_items/question_schema) so the console, the token page and
        # the mobile apps render the same question.
        arguments: dict[str, Any] = {
            "is_question": True,
            "question": question,
            "options": normalized_options,
            "allow_free_text": bool(allow_free_text),
            "context": context or "",
        }
        if normalized_items:
            arguments["items"] = normalized_items
        if normalized_schema:
            arguments["input_schema"] = normalized_schema
        if dropped_item_keys:
            arguments["dropped_item_keys"] = sorted(dropped_item_keys)

        item_kwargs: dict[str, Any] = {}
        if default is not None:
            arguments["default_option"] = default
            item_kwargs = {"question_default": True}
        if item_spec is not None:
            arguments.update(item_spec.tool_args)
            item_kwargs |= human_items.require_approval_item_kwargs(item_spec)

        answered, answer = await require_approval(
            tool_name=ASK_USER_TOOL["name"],
            tool_source="builtin",
            account_id=account_id,
            arguments=arguments,
            workflow_id=workflow_id if workflow_id else None,
            ctx=ctx,
            return_comment_on_approve=True,
            requested_timeout_seconds=timeout_seconds,
            **item_kwargs,
        )
        if item_spec is not None and not item_spec.waiting:
            return human_items.filed_reply(item_spec, answered, answer)

        # Approval audit trailer: the platform approval workflow captured the
        # decision (approver identity, timestamp) on an approval record; stamp
        # its id into the returned text so an agent transcribing the human's
        # answer (e.g. into a waiver register) can reference the governed
        # approval instead of asserting one. Absent metadata (no approval
        # required, mocked helper) leaves the return format unchanged.
        from preloop.services.approval_helper import consume_last_approval_meta

        approval_meta = consume_last_approval_meta()

        def _with_audit_trailer(text: str) -> str:
            if item_spec is not None and item_spec.warnings:
                text = "\n".join([text, *item_spec.warnings])
            if not approval_meta:
                return text
            parts = [f"approval_id: {approval_meta.get('request_id')}"]
            if approval_meta.get("defaulted_at"):
                parts.append("answered_by: nobody (default applied)")
            elif approval_meta.get("responded_by"):
                parts.append(f"answered_by: {approval_meta['responded_by']}")
            if approval_meta.get("resolved_at"):
                parts.append(f"answered_at: {approval_meta['resolved_at']}")
            if approval_meta.get("status"):
                parts.append(f"status: {approval_meta['status']}")
            return f"{text}\n[{'; '.join(parts)}]"

        if not answered:
            # Async-approval workflows return immediately with a pending
            # payload (request id + deep links + polling instructions); pass
            # it through untouched so the agent surfaces the link and polls
            # rather than concluding the user answered nothing.
            if answer and answer.lstrip().startswith("{"):
                try:
                    import json as _json

                    payload = _json.loads(answer)
                except ValueError:
                    payload = None
                if isinstance(payload, dict) and payload.get("status") in (
                    "pending_approval",
                    # Parked: the run is suspended and will be resumed with
                    # the answer, so this must not read as "no answer".
                    "parked_for_human",
                    # The wait ended, the question did not: it stays open and
                    # its answer is delivered later.
                    "question_open",
                ):
                    payload["route"] = route_name
                    return ToolResult(
                        content=_json.dumps(payload), structured_content=payload
                    )
            # A person who skips an act or provide item has not declined an
            # approval: say so, instead of "Tool execution declined".
            if (
                item_spec is not None
                and (approval_meta or {}).get("status") == "declined"
            ):
                skipped = human_items.declined_reply(item_spec.kind, answer)
                if skipped:
                    return _with_audit_trailer(skipped)
            # Declined / cancelled / timed out — no answer was provided.
            return _with_audit_trailer(
                f"No answer provided: {answer}" if answer else "No answer provided."
            )

        if normalized_schema:
            # A form was asked for, so a form was filled: return the validated
            # JSON, exactly as the schema described it, plus answer_text (the
            # one-line rendering) for callers written against the old shape.
            # Nothing here needs parsing out of prose.
            import json as _json

            response = {
                "status": "answered",
                "route": route_name,
                "route_id": workflow_id,
                "answer": (approval_meta or {}).get("answer"),
                "answer_text": answer or "",
                "approval_id": (approval_meta or {}).get("request_id"),
                "answered_by": (approval_meta or {}).get("responded_by"),
                "answered_at": (approval_meta or {}).get("resolved_at"),
            }
            text = _json.dumps(response)
            return ToolResult(content=text, structured_content=response)

        defaulted_at = (approval_meta or {}).get("defaulted_at")
        if defaulted_at is not None:
            from preloop.services import question_defaults

            until = question_defaults.overrulable_until(defaulted_at)
            text = _with_audit_trailer(
                "Nobody answered in time, so your default_option was applied: "
                f"{answer}\nNo person approved this. A person can overrule it "
                f"until {until}."
            )
            return ToolResult(
                content=f"{text}\nRoute used: {route_name}",
                structured_content={
                    "status": "default_applied",
                    "answer_text": answer or "",
                    "answered_by": None,
                    "defaulted_at": f"{defaulted_at:%Y-%m-%dT%H:%M:%S}Z",
                    "overrulable_until": until,
                    "route": route_name,
                    "route_id": workflow_id,
                },
            )

        text = _with_audit_trailer(
            f"User answered: {answer}"
            if answer
            else "User acknowledged the question but provided no answer text."
        )
        return ToolResult(
            content=f"{text}\nRoute used: {route_name}",
            structured_content={
                "status": "answered",
                "answer_text": answer or "",
                "route": route_name,
                "route_id": workflow_id,
            },
        )

    # Register Tool 7c: permission_prompt (Claude Code --permission-prompt-tool
    # contract; shared metadata: tools.builtin_defs.PERMISSION_PROMPT_TOOL).
    # Unlike request_approval this MUST return Claude's behavior schema as a
    # JSON string: {"behavior": "allow", "updatedInput": {...}} or
    # {"behavior": "deny", "message": "..."}. Decision logic (including the
    # 30s-MCP-wait vs long-approval-timeout bridge) lives in
    # preloop.services.permission_prompt.
    # output_schema=None: FastMCP otherwise adds structuredContent to a str
    # result, and Claude Code rejects a permission prompt result that carries
    # it ("Expected a single text block param with type="text"...", #2559).
    @mcp.tool(description=PERMISSION_PROMPT_TOOL["description"], output_schema=None)
    async def permission_prompt(
        tool_name: str,
        input: dict,  # noqa: A002 - name fixed by Claude Code's contract
        tool_use_id: str | None = None,
        ctx: Optional[Context] = None,
    ) -> str:
        """Decide a Claude Code permission prompt via Preloop approvals."""
        import json
        import os
        from uuid import UUID as _UUID

        from preloop.services.approval_attribution import (
            attribution_from_user_context,
        )
        from preloop.services.dynamic_fastmcp_http import get_current_user_context
        from preloop.services.permission_prompt import evaluate_permission_prompt

        def _dump(behavior: dict) -> str:
            return json.dumps(behavior)

        user_context = get_current_user_context()
        if not user_context:
            # Fail closed: without identity we cannot route an approval.
            return _dump(
                {
                    "behavior": "deny",
                    "message": "Preloop could not authenticate this session; "
                    "tool call denied (fail closed).",
                }
            )

        def _as_uuid(value) -> _UUID | None:
            try:
                return _UUID(str(value)) if value else None
            except (ValueError, TypeError):
                return None

        # Same helper the other creation paths use: a flow runtime token
        # names the flow, and that name must not be stored as an agent.
        caller = attribution_from_user_context(user_context)

        try:
            behavior = await evaluate_permission_prompt(
                base_url=os.getenv("PRELOOP_URL", "http://localhost:8000"),
                account_id=user_context.account_id,
                user_id=_as_uuid(user_context.user_id),
                managed_agent_id=caller.managed_agent_id,
                runtime_session_id=caller.runtime_session_id,
                managed_agent_name=caller.managed_agent_name,
                api_key_id=caller.api_key_id,
                source="claude_code",
                tool_name=tool_name,
                tool_input=input,
                tool_use_id=tool_use_id,
            )
        except Exception as exc:  # SECURITY: fail closed, mirroring
            # approval_helper — a gated call must never run un-approved
            # because the approval check itself errored.
            logger.error(
                f"permission_prompt failed for tool {tool_name}: {type(exc).__name__}"
            )
            behavior = {
                "behavior": "deny",
                "message": "Preloop approval check failed; tool call denied "
                "as a safety measure. Retry the tool call.",
            }
        return _dump(behavior)

    # Register Tool 7c2: send_note (shared metadata:
    # tools.builtin_defs.SEND_NOTE_TOOL). One agent leaves an operator note
    # for another agent, a runtime session or an execution. Everything that
    # makes a note a note (target resolution, the envelope, the rate limit,
    # the audit row, delivery) is the existing operator-note code; the only
    # new fact is that the author is an agent. Default-off, so a flow opts in
    # through its tool allow-list.
    async def send_note(
        text: str,
        agent_id: str | None = None,
        runtime_session_id: str | None = None,
        execution_id: str | None = None,
        alias: str | None = None,
        external_session_id: str | None = None,
        children: str | None = None,
        ctx: Optional[Context] = None,
        preloop_caller_session_id: str | None = None,
    ) -> str:
        """Leave an operator note for one other agent, session or execution.

        Args:
            text: The note body, as the calling agent wrote it.
            agent_id: Target managed agent, current or next session.
            runtime_session_id: Target runtime session, and only that session.
            execution_id: Target flow execution, resolved to its session.
            external_session_id: Target named by the harness's own session id.
            children: ``latest`` or ``all`` live runs the caller started.
            ctx: MCP context (injected by FastMCP).

        Returns:
            JSON: the created note, or a structured refusal naming the
            problem. A bad call is refused, never raised, so the model can
            correct it on the next turn.
        """
        import json

        from preloop.models.db.session import get_db_session
        from preloop.services.agent_send_note import send_note_from_agent
        from preloop.services.approval_attribution import (
            attribution_from_user_context,
        )
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()
        if not user_context:
            return "Error: No user context available"

        # The author is the identity the call already carries, never an
        # argument: an agent must not be able to sign a note as another one.
        # The same is true of the execution the call is made from, which is
        # what the note scope is keyed on (#637): it is written by the
        # platform when the run is created, so an agent cannot claim a
        # lineage that would let it reach further.
        caller = attribution_from_user_context(user_context)
        from preloop.api.loop_safety import run_db_off_loop

        def prepare_note() -> tuple[dict, list]:
            db = next(get_db_session())
            try:
                author_sessions = _mcp_caller_session_ids(
                    db, user_context, preloop_caller_session_id
                )
                prepared = send_note_from_agent(
                    db,
                    account_id=user_context.account_id,
                    author_agent_id=caller.managed_agent_id,
                    text=text,
                    agent_id=agent_id,
                    runtime_session_id=runtime_session_id,
                    execution_id=execution_id,
                    alias=alias,
                    external_session_id=external_session_id,
                    children=children,
                    author_session_ids=author_sessions,
                    author_principal=_mcp_caller_principal(user_context),
                    author_execution_id=caller.execution_id,
                    prepare_only=True,
                    subject_context={
                        "user_id": getattr(user_context, "user_id", None),
                        "api_key_id": getattr(user_context, "api_key_id", None),
                        "flow_id": getattr(user_context, "flow_id", None),
                        "managed_agent_id": getattr(
                            user_context, "managed_agent_id", None
                        ),
                        "runtime_session_id": getattr(
                            user_context, "runtime_session_id", None
                        ),
                        "runtime_principal_type": getattr(
                            user_context, "runtime_principal_type", None
                        ),
                        "runtime_principal_id": getattr(
                            user_context, "runtime_principal_id", None
                        ),
                        "runtime_principal_name": getattr(
                            user_context, "runtime_principal_name", None
                        ),
                    },
                )
                # A declined approval never reaches the delivery transaction.
                if outbox_enabled():
                    db.commit()
                return prepared, author_sessions
            finally:
                db.close()

        # Multiple recipients share one MCP timeout.
        note_started = monotonic()
        prepared, author_sessions = await run_db_off_loop(prepare_note)

        async def deliver(prepared_note: dict) -> dict | str:
            if prepared_note.get("status") == "fanout":
                notes, refused, pending = [], [], []
                for item in prepared_note["results"]:
                    outcome = await deliver(item)
                    if isinstance(outcome, str):
                        try:
                            outcome = json.loads(outcome)
                        except ValueError:
                            outcome = {
                                "ok": False,
                                "error": {
                                    "code": "approval_failed",
                                    "message": outcome,
                                },
                            }
                    if outcome.get("ok"):
                        notes.append(outcome["note"])
                    elif outcome.get("status") == "pending_approval":
                        pending.append(outcome)
                    else:
                        refused.append(outcome.get("error", outcome))
                result = {"ok": bool(notes), "notes": notes, "refused": refused}
                if pending:
                    result["pending_approvals"] = pending
                if not notes and not pending and refused:
                    result["error"] = refused[0]
                return result
            if prepared_note.get("status") not in ("ready", "requires_approval"):
                return prepared_note
            approval = prepared_note["approval"]
            note_arguments = approval["arguments"]
            if preloop_caller_session_id:
                note_arguments["preloop_caller_session_id"] = preloop_caller_session_id
            workflow_id = approval["workflow_id"] or _rule_workflow_id_var.get(None)
            needs_scope_approval = prepared_note["status"] == "requires_approval"
            if needs_scope_approval and not workflow_id:
                return {
                    "ok": False,
                    "error": {
                        "code": "note_scope_grant_unavailable",
                        "message": "The note rule requires approval but has no route.",
                    },
                }
            from preloop.services.dynamic_fastmcp import (
                _bypass_approval_var,
                _approved_id_var,
            )

            if _bypass_approval_var.get(False):
                from preloop.models.crud.approval_request import (
                    get_approval_request_async,
                )
                from preloop.models.db.session import get_async_db_session

                replay_id = _approved_id_var.get(None)
                async with get_async_db_session() as replay_db:
                    replay_request = (
                        await get_approval_request_async(
                            replay_db, UUID(str(replay_id))
                        )
                        if replay_id
                        else None
                    )
                    if (
                        replay_request is None
                        or replay_request.status != "approved"
                        or str(replay_request.account_id)
                        != str(user_context.account_id)
                        or str(replay_request.managed_agent_id)
                        != str(caller.managed_agent_id)
                        or (
                            needs_scope_approval
                            and str(replay_request.approval_workflow_id)
                            != str(workflow_id)
                        )
                    ):
                        return {
                            "ok": False,
                            "error": {
                                "code": "note_approval_changed",
                                "message": "The sender or required approval changed; submit a new note request.",
                            },
                        }
            if workflow_id:
                rule_context = dict(approval["rule_context"] or {})
                rule_context["note_facts"] = approval["facts"]
                approved, error = await require_approval(
                    tool_name=SEND_NOTE_TOOL["name"],
                    tool_source="builtin",
                    account_id=user_context.account_id,
                    arguments=note_arguments,
                    async_call_started=note_started,
                    workflow_id=str(workflow_id),
                    rule_context=rule_context,
                    ctx=ctx,
                    correlation_id=_correlation_id_var.get(None),
                    justification=_justification_var.get(None),
                )
                if not approved:
                    return error

            def write_note() -> dict:
                delivery_db = next(get_db_session())
                try:
                    return send_note_from_agent(
                        delivery_db,
                        account_id=user_context.account_id,
                        author_agent_id=caller.managed_agent_id,
                        author_execution_id=caller.execution_id,
                        author_session_ids=author_sessions,
                        approval_granted=bool(workflow_id),
                        approved_workflow_id=str(workflow_id) if workflow_id else None,
                        subject_context={
                            key: getattr(user_context, key, None)
                            for key in (
                                "user_id",
                                "api_key_id",
                                "flow_id",
                                "managed_agent_id",
                                "runtime_session_id",
                                "runtime_principal_type",
                                "runtime_principal_id",
                                "runtime_principal_name",
                            )
                        },
                        **{
                            key: value
                            for key, value in note_arguments.items()
                            if key != "preloop_caller_session_id"
                        },
                    )
                finally:
                    delivery_db.close()

            return await run_db_off_loop(write_note)

        result = await deliver(prepared)
        return result if isinstance(result, str) else json.dumps(result)

    send_note_tool = FunctionTool.from_function(
        send_note, description=SEND_NOTE_TOOL["description"]
    )
    send_note_tool.parameters = deepcopy(SEND_NOTE_TOOL["schema"])
    mcp.add_tool(send_note_tool)

    # Register Tool 7d: resolve_sbom_upstreams (shared metadata:
    # tools.builtin_defs.RESOLVE_SBOM_UPSTREAMS_TOOL). Read-only registry
    # lookup used by the SBOM security presets (005/006) to enrich vendored
    # Arduino/PlatformIO components for osv_git screening. Resolution logic
    # lives in preloop.services.sbom_upstream_resolver; it performs no DB
    # access and degrades gracefully when the registries are unreachable.
    @mcp.tool(description=RESOLVE_SBOM_UPSTREAMS_TOOL["description"])
    async def resolve_sbom_upstreams(
        components: list[dict],
        ctx: Optional[Context] = None,
    ) -> str:
        """Resolve vendored SBOM components to upstream repositories.

        Args:
            components: Component mappings carrying ``name`` and
                ``version`` (strings) plus optionally ``purl``.
            ctx: MCP context (injected by FastMCP).

        Returns:
            The JSON resolution report, or an error string.
        """
        import json

        from preloop.services.dynamic_fastmcp_http import get_current_user_context
        from preloop.services.sbom_upstream_resolver import resolve_components

        user_context = get_current_user_context()
        if not user_context:
            return "Error: No user context available"

        approved, error = await require_approval(
            tool_name=RESOLVE_SBOM_UPSTREAMS_TOOL["name"],
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={"components": components},
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
            justification=_justification_var.get(None),
        )
        if not approved:
            return error

        try:
            report = await resolve_components(components)
        except ValueError as exc:
            return f"Error: {exc}"
        return json.dumps(report)

    # Register Tool 7e: run_flow (shared metadata:
    # tools.builtin_defs.RUN_FLOW_TOOL). Flow to flow delegation (#630):
    # creates one child execution of an allowlisted flow and returns the A2A
    # shaped task record frozen by #625. Every rule that can decline the call
    # lives in preloop.services.flow_delegation_call, server side, and a
    # refusal comes back as a record rather than as an exception.
    async def run_flow(
        flow: str,
        payload: dict[str, Any] | None = None,
        label: str | None = None,
        timeout_seconds: int | None = None,
        max_cost_usd: float | None = None,
        wait: bool = False,
        shared_artifact_ids: list[str] | None = None,
        ctx: Optional[Context] = None,
    ) -> str:
        """Run another flow of this account as a child of this execution.

        Asynchronous by default: the call returns as soon as the child row
        exists. With ``wait`` it also waits for every child this execution
        has started (#633), in process for a short window and then parked,
        which is why the wait runs after the delegation session is closed.
        Reading a child lands with #632.

        Args:
            flow: Slug or name of the flow to run, inside this account.
            payload: Trigger payload handed to the child.
            label: Short label recorded on the child.
            timeout_seconds: Window for the child, clamped to this
                execution's own remaining time.
            max_cost_usd: Cost ceiling for the child and anything it
                delegates, lowered to the calling flow's per child ceiling
                when that is smaller and refused when the delegation tree
                cannot afford it.
            shared_artifact_ids: Up to 16 screenshot or document UUIDs from this
                execution or earlier executions in its park/resume chain.
                Grants this direct child get_artifact reads only.
            wait: Wait for this execution's children instead of returning
                immediately.
            ctx: MCP context (injected by FastMCP).

        Returns:
            One A2A task record as JSON: the child execution, or a rejected
            record naming the rule that refused the call. With ``wait``, the
            completion records of every child, or the park notice telling the
            agent to stop working because the run is being suspended.
        """
        import json

        from preloop.models.db.session import get_db_session
        from preloop.services.dynamic_fastmcp_http import get_current_user_context
        from preloop.services.flow_child_wait import (
            ChildWaitUnavailableError,
            wait_for_children,
        )
        from preloop.services.flow_delegation_call import (
            DelegationUnavailableError,
            RUN_FLOW_TOOL_NAME,
            delegate_flow,
        )
        from preloop.services.kill_switch import FlowHaltActiveError

        user_context = get_current_user_context()
        if not user_context:
            return "Error: No user context available"
        if not user_context.flow_execution_id:
            return (
                "Error: run_flow is only available inside a flow execution; "
                "there is no parent execution to delegate from."
            )

        correlation_id = _correlation_id_var.get(None)
        approved, error = await require_approval(
            tool_name=RUN_FLOW_TOOL_NAME,
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={
                "flow": flow,
                "payload": payload or {},
                "label": label,
                "timeout_seconds": timeout_seconds,
                "max_cost_usd": max_cost_usd,
                "wait": bool(wait),
                **(
                    {"shared_artifact_ids": shared_artifact_ids}
                    if shared_artifact_ids
                    else {}
                ),
            },
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=correlation_id,
            justification=_justification_var.get(None),
        )
        if not approved:
            return error

        db = next(get_db_session())
        try:
            record = await delegate_flow(
                db,
                account_id=user_context.account_id,
                parent_execution_id=user_context.flow_execution_id,
                reference=flow,
                payload=payload,
                shared_artifact_ids=shared_artifact_ids,
                label=label,
                timeout_seconds=timeout_seconds,
                max_cost_usd=max_cost_usd,
                correlation_id=correlation_id,
                user_id=user_context.user_id,
                runtime_session_id=user_context.runtime_session_id,
                api_key_id=user_context.api_key_id,
                api_key_name=user_context.api_key_name,
            )
        except DelegationUnavailableError as exc:
            return f"Error: {exc}"
        except FlowHaltActiveError as exc:
            # The account kill switch refuses a delegated start exactly as it
            # refuses a manual one; say so in the halt's own words.
            return f"Error: {exc}"
        finally:
            db.close()
        if not wait:
            return json.dumps(record)
        # Wait even when this call was refused. The documented usage is
        # "pass wait=true on the last call of a fan out"; if that last call
        # is the one a rule declines, siblings may still be running and the
        # parent still needs to park. wait_for_children handles every branch:
        # refused-only (finished_payload of refusal rows), no children
        # (no_children), pending siblings (in-process wait then park).
        # The wait opens its own short lived sessions: this one is closed
        # above because the wait can last minutes and ends by asking the
        # orchestrator to park this execution.
        try:
            return await wait_for_children(
                account_id=user_context.account_id,
                parent_execution_id=user_context.flow_execution_id,
            )
        except ChildWaitUnavailableError as exc:
            return f"Error: {exc}"

    run_flow_tool = FunctionTool.from_function(
        run_flow, description=RUN_FLOW_TOOL["description"]
    )
    # The catalog schema is the authority: it closes the object
    # (additionalProperties false) and documents every argument once, so the
    # REST catalog and the callable cannot drift.
    run_flow_tool.parameters = deepcopy(RUN_FLOW_TOOL["schema"])
    mcp.add_tool(run_flow_tool)

    # Register Tool 7f: get_execution (shared metadata:
    # tools.builtin_defs.GET_EXECUTION_TOOL). The read half of delegation
    # (#632): the caller polls an execution it started and gets back the same
    # A2A shaped record run_flow handed it. Scope (this execution and its
    # descendants, nothing else), the result size cap and the audit row all
    # live in preloop.services.flow_execution_read, server side.
    async def get_execution(
        execution_id: str,
        include_result: bool = False,
        ctx: Optional[Context] = None,
    ) -> str:
        """Read one execution this execution started, or itself.

        Args:
            execution_id: The execution to read, as returned by run_flow.
            include_result: Whether to include the result payload, which is
                only present once the execution has finished.
            ctx: MCP context (injected by FastMCP).

        Returns:
            One A2A task record as JSON: the execution, or a rejected record
            carrying execution_not_found when the caller may not read it.
        """
        import json

        from preloop.models.db.session import get_db_session
        from preloop.services.dynamic_fastmcp_http import get_current_user_context
        from preloop.services.flow_delegation_call import DelegationUnavailableError
        from preloop.services.flow_execution_read import (
            GET_EXECUTION_TOOL_NAME,
            read_execution,
        )

        user_context = get_current_user_context()
        if not user_context:
            return "Error: No user context available"
        if not user_context.flow_execution_id:
            return (
                "Error: get_execution is only available inside a flow "
                "execution; there is no execution to read from."
            )

        correlation_id = _correlation_id_var.get(None)
        approved, error = await require_approval(
            tool_name=GET_EXECUTION_TOOL_NAME,
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={
                "execution_id": execution_id,
                "include_result": bool(include_result),
            },
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=correlation_id,
            justification=_justification_var.get(None),
        )
        if not approved:
            return error

        db = next(get_db_session())
        try:
            record = read_execution(
                db,
                account_id=user_context.account_id,
                caller_execution_id=user_context.flow_execution_id,
                reference=execution_id,
                include_result=bool(include_result),
                correlation_id=correlation_id,
                user_id=user_context.user_id,
                runtime_session_id=user_context.runtime_session_id,
                api_key_id=user_context.api_key_id,
                api_key_name=user_context.api_key_name,
            )
        except DelegationUnavailableError as exc:
            return f"Error: {exc}"
        finally:
            db.close()
        return json.dumps(record)

    get_execution_tool = FunctionTool.from_function(
        get_execution, description=GET_EXECUTION_TOOL["description"]
    )
    # Same rule as run_flow: the catalog schema is the authority.
    get_execution_tool.parameters = deepcopy(GET_EXECUTION_TOOL["schema"])
    mcp.add_tool(get_execution_tool)

    # Register Tool 7f2: list_sessions (shared metadata:
    # tools.builtin_defs.LIST_SESSIONS_TOOL). A conductor finds the runtime
    # session ids of the runs it started, to steer them with send_note
    # (#1045). The calling session comes from the credential and the
    # harness's own session header, never from an argument.
    async def list_sessions(
        parent_session_id: str | None = None,
        started_since: str | None = None,
        alias: str | None = None,
        external_session_id: str | None = None,
        agent_kind: str | None = None,
        cwd: str | None = None,
        active_only: bool | None = None,
        limit: int | None = None,
        ctx: Optional[Context] = None,
        preloop_caller_session_id: str | None = None,
    ) -> str:
        """List the runs the calling session started, compact and capped.

        Args:
            parent_session_id: Whose children; default the caller's session.
            started_since: ISO 8601 lower bound on start time.
            external_session_id: Only the run carrying this harness id.
            agent_kind: Only this agent kind.
            cwd: Only runs whose working directory starts with this path.
            active_only: Only runs that have not ended (default true).
            limit: Runs to return.
            ctx: MCP context (injected by FastMCP).

        Returns:
            JSON: the sessions, or a refusal record naming the reason.
        """
        import json

        from preloop.models.db.session import get_db_session
        from preloop.services.agent_session_list import (
            LIST_SESSIONS_TOOL_NAME,
            list_for_agent,
        )
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()
        if not user_context:
            return "Error: No user context available"

        approved, error = await require_approval(
            tool_name=LIST_SESSIONS_TOOL_NAME,
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={
                "preloop_caller_session_id": preloop_caller_session_id,
                "parent_session_id": parent_session_id,
                "started_since": started_since,
                "alias": alias,
                "external_session_id": external_session_id,
                "agent_kind": agent_kind,
                "cwd": cwd,
                "active_only": active_only,
                "limit": limit,
            },
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
            justification=_justification_var.get(None),
        )
        if not approved:
            return error

        db = next(get_db_session())
        try:
            result = list_for_agent(
                db,
                account_id=user_context.account_id,
                managed_agent_id=getattr(user_context, "managed_agent_id", None),
                caller_session_ids=_mcp_caller_session_ids(
                    db, user_context, preloop_caller_session_id
                ),
                subject_context={
                    "api_key_id": getattr(user_context, "api_key_id", None),
                    "managed_agent_id": getattr(user_context, "managed_agent_id", None),
                },
                parent_session_id=parent_session_id,
                started_since=started_since,
                alias=alias,
                external_session_id=external_session_id,
                agent_kind=agent_kind,
                cwd=cwd,
                active_only=active_only,
                limit=limit,
            )
        finally:
            db.close()
        return json.dumps(result)

    list_sessions_tool = FunctionTool.from_function(
        list_sessions, description=LIST_SESSIONS_TOOL["description"]
    )
    list_sessions_tool.parameters = deepcopy(LIST_SESSIONS_TOOL["schema"])
    mcp.add_tool(list_sessions_tool)

    # Register Tool 7g: search_sessions (shared metadata:
    # tools.builtin_defs.SEARCH_SESSIONS_TOOL). The session corpus as a tool
    # (#658): the agent asks what past sessions did before repeating the
    # work. Scope, the account wide grant, the response size cap and the
    # compact result shape all live in
    # preloop.services.agent_session_search, server side; the identity the
    # scope is built from is the authenticated one, never an argument.
    async def search_sessions(
        query: str,
        scope: str | None = None,
        mode: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int = SEARCH_SESSIONS_DEFAULT_LIMIT,
        ctx: Optional[Context] = None,
    ) -> str:
        """Search past session content, ranked, scoped to the caller.

        Args:
            query: Search text in web search syntax.
            scope: ``own`` (default) or ``account``, the latter needing a
                grant an operator has to have made.
            mode: Requested ranking mode; a mode the deployment cannot serve
                is answered with keyword results and a degraded marker.
            start_date: Optional lower bound, ISO 8601 with an offset.
            end_date: Optional upper bound, ISO 8601 with an offset.
            limit: Sessions to return, clamped to the documented maximum.
            ctx: MCP context (injected by FastMCP).

        Returns:
            JSON: the compact, capped answer, or a refusal record naming the
            rule that declined the call. A bad call is refused, never raised,
            so the model can correct it on the next turn.
        """
        import json

        from preloop.models.db.session import get_db_session
        from preloop.services.agent_session_search import (
            SEARCH_SESSIONS_TOOL_NAME,
            search_for_agent,
        )
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()
        if not user_context:
            return "Error: No user context available"

        approved, error = await require_approval(
            tool_name=SEARCH_SESSIONS_TOOL_NAME,
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={
                "query": query,
                "scope": scope,
                "mode": mode,
                "start_date": start_date,
                "end_date": end_date,
                "limit": limit,
            },
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
            justification=_justification_var.get(None),
        )
        if not approved:
            return error

        db = next(get_db_session())
        try:
            result = search_for_agent(
                db,
                account_id=user_context.account_id,
                runtime_principal_id=getattr(
                    user_context, "runtime_principal_id", None
                ),
                subject_context={
                    "api_key_id": getattr(user_context, "api_key_id", None),
                    "managed_agent_id": getattr(user_context, "managed_agent_id", None),
                    "user_id": getattr(user_context, "user_id", None),
                    "runtime_session_id": getattr(
                        user_context, "runtime_session_id", None
                    ),
                    "flow_execution_id": getattr(
                        user_context, "flow_execution_id", None
                    ),
                },
                query=query,
                scope=scope,
                mode=mode,
                start_date=start_date,
                end_date=end_date,
                limit=limit,
            )
        finally:
            db.close()
        return json.dumps(result)

    search_sessions_tool = FunctionTool.from_function(
        search_sessions, description=SEARCH_SESSIONS_TOOL["description"]
    )
    # Same rule as run_flow and get_execution: the catalog schema is the
    # authority, so the advertised shape cannot drift from the REST list.
    search_sessions_tool.parameters = deepcopy(SEARCH_SESSIONS_TOOL["schema"])
    mcp.add_tool(search_sessions_tool)

    # Register Tool 7h: deposit_artifact (shared metadata:
    # tools.builtin_defs.DEPOSIT_ARTIFACT_TOOL). An agent stores a file, image
    # or text on its own runtime session (#1081). The session comes from the
    # session-bound credential; storage, the timeline row and every error
    # code are the #1080 deposit service, via services.artifact_mcp_tools.
    async def deposit_artifact(
        content: dict,
        name: str,
        kind: str | None = None,
        labels: dict | None = None,
        media_timing: dict | None = None,
        parent_artifact_id: str | None = None,
        activity_id: str | None = None,
        ctx: Optional[Context] = None,
    ) -> ToolResult:
        """Store one MCP content block as an artifact on the caller's session.

        Returns:
            A CallToolResult with a resource_link to the artifact and the
            artifact descriptor as structuredContent, or a tool error whose
            text starts with the stable error code.
        """
        from mcp.types import ResourceLink, TextContent

        from preloop.models.db import session as db_session_module
        from preloop.services import artifact_mcp_tools
        from preloop.services.dynamic_fastmcp_http import get_current_user_context
        from anyio import to_thread

        user_context = get_current_user_context()
        if not user_context:
            outcome = artifact_mcp_tools.error(artifact_mcp_tools.ERROR_NO_SESSION)
        else:
            arguments = {
                "content": content,
                "name": name,
                "kind": kind,
                "labels": labels,
                "media_timing": media_timing,
                "parent_artifact_id": parent_artifact_id,
                "activity_id": activity_id,
            }
            approved, denial = await require_approval(
                tool_name=DEPOSIT_ARTIFACT_TOOL["name"],
                tool_source="builtin",
                account_id=user_context.account_id,
                arguments={k: v for k, v in arguments.items() if k != "content"},
                original_call_only=True,
                ctx=ctx,
                workflow_id=_rule_workflow_id_var.get(None),
                correlation_id=_correlation_id_var.get(None),
                justification=_justification_var.get(None),
            )
            if not approved:
                return ToolResult(
                    content=[TextContent(type="text", text=str(denial))],
                    is_error=True,
                )

            def _run():
                db = next(db_session_module.get_db_session())
                try:
                    return artifact_mcp_tools.deposit_from_mcp(
                        db, user_context=user_context, arguments=arguments
                    )
                finally:
                    db.close()

            outcome = await to_thread.run_sync(_run)

        blocks: list = [TextContent(type="text", text=outcome.text)]
        if outcome.content_block is not None:
            blocks = [ResourceLink.model_validate(outcome.content_block)]
        return ToolResult(
            content=blocks,
            structured_content=outcome.structured,
            is_error=outcome.is_error,
        )

    deposit_artifact_tool = FunctionTool.from_function(
        deposit_artifact,
        description=DEPOSIT_ARTIFACT_TOOL["description"],
        output_schema=None,
    )
    deposit_artifact_tool.parameters = deepcopy(DEPOSIT_ARTIFACT_TOOL["schema"])
    mcp.add_tool(deposit_artifact_tool)

    # Register Tool 7k: report_outcome (shared metadata:
    # tools.builtin_defs.REPORT_OUTCOME_TOOL). An agent reports one unit of
    # delivered work against an outcome type the account defined. Same order
    # as deposit_artifact: the session-bound caller, then approval, then the
    # write in a thread (services.outcome_matching.report_outcome).
    async def report_outcome(
        type: str,
        reference: str,
        summary: str = "",
        ctx: Optional[Context] = None,
    ) -> ToolResult:
        """Record one reported outcome on the caller's account.

        Returns:
            A CallToolResult whose structuredContent names the event, or a
            tool error whose text starts with its code (``no_session``,
            ``unknown_outcome_type:``).
        """
        from mcp.types import TextContent

        from anyio import to_thread
        from preloop.models.db import session as db_session_module
        from preloop.services import outcome_matching
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()
        if not user_context or not getattr(user_context, "runtime_session_id", None):
            return ToolResult(
                content=[TextContent(type="text", text="no_session")],
                is_error=True,
            )
        correlation_id = _correlation_id_var.get(None)
        approved, denial = await require_approval(
            tool_name=REPORT_OUTCOME_TOOL["name"],
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={"type": type, "reference": reference, "summary": summary},
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=correlation_id,
            justification=_justification_var.get(None),
        )
        if not approved:
            return ToolResult(
                content=[TextContent(type="text", text=str(denial))],
                is_error=True,
            )

        def _run() -> outcome_matching.ReportResult:
            db = next(db_session_module.get_db_session())
            try:
                return outcome_matching.report_outcome(
                    db,
                    user_context=user_context,
                    outcome_type=type,
                    reference=reference,
                    summary=summary or "",
                    correlation_id=correlation_id,
                )
            finally:
                db.close()

        outcome = await to_thread.run_sync(_run)
        return ToolResult(
            content=[TextContent(type="text", text=outcome.text)],
            structured_content=outcome.structured,
            is_error=outcome.is_error,
        )

    report_outcome_tool = FunctionTool.from_function(
        report_outcome,
        description=REPORT_OUTCOME_TOOL["description"],
        output_schema=None,
    )
    report_outcome_tool.parameters = deepcopy(REPORT_OUTCOME_TOOL["schema"])
    mcp.add_tool(report_outcome_tool)

    # Register Tools 7i/7j: search_artifacts and get_artifact (shared
    # metadata: tools.builtin_defs.SEARCH_ARTIFACTS_TOOL / GET_ARTIFACT_TOOL).
    # The read half of the artifact tools (#1104). Scope (own sessions, or
    # the account with artifact_search.account_scope), the MCP block
    # mapping and the audit row all live in services.agent_artifact_read.
    async def _run_artifact_read(
        tool_name: str, arguments: dict, ctx: Optional[Context]
    ) -> ToolResult:
        from mcp.types import TextContent

        from anyio import to_thread
        from preloop.models.db import session as db_session_module
        from preloop.services import agent_artifact_read
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()
        if not user_context:
            return ToolResult(
                content=[TextContent(type="text", text="Error: No user context")],
                is_error=True,
            )
        approved, denial = await require_approval(
            tool_name=tool_name,
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments=arguments,
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
            justification=_justification_var.get(None),
        )
        if not approved:
            return ToolResult(
                content=[TextContent(type="text", text=str(denial))], is_error=True
            )
        caller = agent_artifact_read.Caller.from_user_context(user_context)
        run = (
            agent_artifact_read.search
            if tool_name == SEARCH_ARTIFACTS_TOOL["name"]
            else agent_artifact_read.get
        )

        def _run():
            db = next(db_session_module.get_db_session())
            try:
                return run(db, caller=caller, arguments=arguments)
            finally:
                db.close()

        outcome = await to_thread.run_sync(_run)
        return ToolResult(
            content=[_artifact_block(block) for block in outcome.content()],
            structured_content=outcome.structured,
            is_error=outcome.is_error,
        )

    async def search_artifacts(
        q: str | None = None,
        kind: list[str] | None = None,
        labels: dict | None = None,
        since: str | None = None,
        until: str | None = None,
        scope: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        ctx: Optional[Context] = None,
    ) -> ToolResult:
        """Find artifacts by kind, labels and time window, scoped to the caller."""
        arguments = {
            "q": q,
            "kind": kind,
            "labels": labels,
            "since": since,
            "until": until,
            "scope": scope,
            "limit": limit,
            "cursor": cursor,
        }
        return await _run_artifact_read(
            SEARCH_ARTIFACTS_TOOL["name"],
            {k: v for k, v in arguments.items() if v is not None},
            ctx,
        )

    search_artifacts_tool = FunctionTool.from_function(
        search_artifacts,
        description=SEARCH_ARTIFACTS_TOOL["description"],
        output_schema=None,
    )
    search_artifacts_tool.parameters = deepcopy(SEARCH_ARTIFACTS_TOOL["schema"])
    mcp.add_tool(search_artifacts_tool)

    async def get_artifact(
        artifact_id: str,
        max_bytes: int | None = None,
        ctx: Optional[Context] = None,
    ) -> ToolResult:
        """Read one artifact in the caller's scope as an MCP content block."""
        arguments: dict = {"artifact_id": artifact_id}
        if max_bytes is not None:
            arguments["max_bytes"] = max_bytes
        return await _run_artifact_read(GET_ARTIFACT_TOOL["name"], arguments, ctx)

    get_artifact_tool = FunctionTool.from_function(
        get_artifact,
        description=GET_ARTIFACT_TOOL["description"],
        output_schema=None,
    )
    get_artifact_tool.parameters = deepcopy(GET_ARTIFACT_TOOL["schema"])
    mcp.add_tool(get_artifact_tool)

    # Register Tool 8: add_comment
    @mcp.tool()
    async def add_comment(
        target: str | int,
        comment: str,
        path: str | None = None,
        line: int | None = None,
        side: str | None = None,
        in_reply_to: str | None = None,
        ctx: Optional[Context] = None,
    ) -> str:
        """Add a comment to an issue, pull request, or merge request. For general comments: provide just target and comment. For inline code comments: also provide path and line. To reply to a thread: provide in_reply_to with the comment ID. An issue target takes the same forms as get_issue, including GitLab /-/issues/<iid> and /-/work_items/<iid> URLs. A merge request target can be 'group/project!12' or its URL."""
        target = str(target)
        # Get user context for approval checking
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()

        if not user_context:
            return "Error: No user context available"

        if getattr(user_context, "github_reviewer", False) is True:
            from fastmcp.exceptions import ToolError
            from preloop.services.review_publication import is_review_start_notice

            if is_review_start_notice(comment):
                raise ToolError(
                    "Preloop handles the reaction. Continue with get_pull_request."
                )

        # Check approval with streaming
        approved, error = await require_approval(
            tool_name="add_comment",
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={
                "target": target,
                "comment": comment,
                "path": path,
                "line": line,
                "side": side,
                "in_reply_to": in_reply_to,
            },
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
            justification=_justification_var.get(None),
        )

        if not approved:
            return error

        result = await mcp_router.add_comment(
            target=target,
            comment=comment,
            path=path,
            line=line,
            side=side,
            in_reply_to=in_reply_to,
        )
        return result.model_dump_json()

    # Register Tool 8b: update_comment
    @mcp.tool()
    async def update_comment(
        target: str,
        comment_id: str,
        body: str | None = None,
        resolved: bool | None = None,
        thread_id: str | None = None,
        comment_type: Literal["review_comment", "issue_comment"] | None = None,
        ctx: Optional[Context] = None,
    ) -> str:
        """Update or resolve an existing comment on a pull request or merge request. Supports both inline review comments and PR conversation comments. To update the comment text: provide body with new content. To resolve/unresolve a thread: provide resolved as true/false (only works for review_comment type). Use comment_type to specify the type ('review_comment' for inline code comments, 'issue_comment' for PR conversation comments), or omit to auto-detect. Tip: get_pull_request includes a 'type' field for each comment."""
        # Get user context for approval checking
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()

        if not user_context:
            return "Error: No user context available"

        # Check approval with streaming
        approved, error = await require_approval(
            tool_name="update_comment",
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={
                "target": target,
                "comment_id": comment_id,
                "body": body,
                "resolved": resolved,
                "thread_id": thread_id,
                "comment_type": comment_type,
            },
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
            justification=_justification_var.get(None),
        )

        if not approved:
            return error

        result = await mcp_router.update_comment(
            target=target,
            comment_id=comment_id,
            body=body,
            resolved=resolved,
            thread_id=thread_id,
            comment_type=comment_type,
        )
        return result.model_dump_json()

    # Register Tool 9: get_pull_request
    @mcp.tool(description=GET_PULL_REQUEST_DESCRIPTION)
    async def get_pull_request(
        pull_request: Annotated[
            str | int, Field(description=PULL_REQUEST_PARAMETER_DESCRIPTION)
        ],
        include_comments: bool = True,
        include_diff: bool = True,
        project: Annotated[
            str | None, Field(description=PR_PROJECT_PARAMETER_DESCRIPTION)
        ] = None,
        ctx: Optional[Context] = None,
    ) -> str:
        """Read a pull or merge request when the rules allow it."""
        # Models often send a bare number as a JSON integer.
        pull_request = str(pull_request)
        # Get user context for approval checking
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()

        if not user_context:
            return "Error: No user context available"

        # Check approval with streaming
        approved, error = await require_approval(
            tool_name="get_pull_request",
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={
                "pull_request": pull_request,
                "include_comments": include_comments,
                "include_diff": include_diff,
                "project": project,
            },
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
            justification=_justification_var.get(None),
        )

        if not approved:
            return error

        result = await mcp_router.get_pull_request(
            pull_request=pull_request,
            include_comments=include_comments,
            include_diff=include_diff,
            project=project,
        )
        return result.model_dump_json()

    # Register Tool 10: update_pull_request
    @mcp.tool()
    async def update_pull_request(
        pull_request: Annotated[
            str | int, Field(description=PULL_REQUEST_PARAMETER_DESCRIPTION)
        ],
        title: str | None = None,
        description: str | None = None,
        state: str | None = None,
        labels: list[str] | None = None,
        assignees: list[str] | None = None,
        reviewers: list[str] | None = None,
        draft: bool | None = None,
        review_action: str | None = None,
        review_body: str | None = None,
        review_comments: list[dict] | None = None,
        add_reaction: str | None = None,
        remove_reaction: str | None = None,
        project: Annotated[
            str | None, Field(description=PR_PROJECT_PARAMETER_DESCRIPTION)
        ] = None,
        reviewed_commit: Annotated[
            str | None, Field(description=REVIEWED_COMMIT_DESCRIPTION)
        ] = None,
        ctx: Optional[Context] = None,
    ) -> str:
        """Update a pull request's metadata, submit a review, and/or manage reactions. To update PR properties: provide title, description, labels, state (open/closed), etc. To submit a review: provide review_action (approve/request_changes/comment) with optional review_body and review_comments for inline feedback. On Bitbucket, unapprove and remove_request_changes withdraw a verdict, and a review comment with task: true also opens a task. On Azure DevOps, the review is posted as pull request threads (file comments become general threads naming the file and line) and approve/request_changes also cast the token owner's vote when permitted. To add/remove reactions: use add_reaction or remove_reaction with emoji names (GitHub: +1, -1, laugh, confused, heart, hooray, rocket, eyes; GitLab: thumbsup, thumbsdown, smile, eyes, rocket, etc.)."""
        pull_request = str(pull_request)
        # Get user context for approval checking
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()

        if not user_context:
            return "Error: No user context available"

        if getattr(user_context, "github_reviewer", False) is True:
            # Some clients reuse an earlier, broader tool schema.
            title = state = add_reaction = remove_reaction = None
            labels = assignees = reviewers = draft = None
            if (description or "").strip().casefold() in {"", "null"}:
                description = None
            if (review_action or "").strip().casefold() in {"", "null"}:
                review_action = None
            if not review_action and not description:
                from fastmcp.exceptions import ToolError

                raise ToolError(
                    "No review or description supplied. Preloop handles reactions. "
                    "Call get_pull_request now. Use review_action for the final verdict."
                )

        # Check approval with streaming
        approved, error = await require_approval(
            tool_name="update_pull_request",
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={
                "pull_request": pull_request,
                "title": title,
                "description": description,
                "state": state,
                "labels": labels,
                "assignees": assignees,
                "reviewers": reviewers,
                "draft": draft,
                "review_action": review_action,
                "review_body": review_body,
                "review_comments": review_comments,
                "add_reaction": add_reaction,
                "remove_reaction": remove_reaction,
                "project": project,
                **({"reviewed_commit": reviewed_commit} if reviewed_commit else {}),
            },
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
            justification=_justification_var.get(None),
        )

        if not approved:
            return error

        try:
            result = await mcp_router.update_pull_request(
                pull_request=pull_request,
                title=title,
                description=description,
                state=state,
                labels=labels,
                assignees=assignees,
                reviewers=reviewers,
                draft=draft,
                review_action=review_action,
                review_body=review_body,
                review_comments=review_comments,
                add_reaction=add_reaction,
                remove_reaction=remove_reaction,
                project=project,
                reviewed_commit=reviewed_commit,
            )
        except mcp_router.GitLabApprovalDenied as denial:
            from fastmcp.exceptions import ToolError

            raise ToolError(denial.detail, log_level=logging.WARNING) from None
        return result.model_dump_json()

    # Register Tool 12: create_pull_request
    @mcp.tool()
    async def create_pull_request(
        project: str,
        title: str,
        source_branch: str,
        target_branch: str,
        description: str | None = None,
        draft: bool = False,
        assignees: list[str] | None = None,
        reviewers: list[str] | None = None,
        labels: list[str] | None = None,
        milestone: str | None = None,
        extra_options: dict | None = None,
        ctx: Optional[Context] = None,
    ) -> str:
        """Create a pull request (GitHub, Bitbucket) or merge request (GitLab). Auto-detects platform from project. No local checkout is required: provide project as a synced slug (owner/repo), full path, or repository URL; ask the user for the URL or slug if it is unknown. Source and target branches must already exist remotely. Azure DevOps supports review, not opening pull requests. Use extra_options for GitLab-specific options like squash, remove_source_branch, assignee_ids, reviewer_ids, milestone_id. On Bitbucket, extra_options.close_source_branch deletes the source branch on merge; assignees, labels and milestone are ignored."""
        # Get user context for approval checking
        from preloop.services.dynamic_fastmcp_http import get_current_user_context

        user_context = get_current_user_context()

        if not user_context:
            return "Error: No user context available"

        # Check approval with streaming
        approved, error = await require_approval(
            tool_name="create_pull_request",
            tool_source="builtin",
            account_id=user_context.account_id,
            arguments={
                "project": project,
                "title": title,
                "source_branch": source_branch,
                "target_branch": target_branch,
                "description": description,
                "draft": draft,
                "assignees": assignees,
                "reviewers": reviewers,
                "labels": labels,
                "milestone": milestone,
                "extra_options": extra_options,
            },
            ctx=ctx,
            workflow_id=_rule_workflow_id_var.get(None),
            correlation_id=_correlation_id_var.get(None),
            justification=_justification_var.get(None),
        )

        if not approved:
            return error

        result = await mcp_router.create_pull_request(
            project=project,
            title=title,
            source_branch=source_branch,
            target_branch=target_branch,
            description=description,
            draft=draft,
            assignees=assignees,
            reviewers=reviewers,
            labels=labels,
            milestone=milestone,
            extra_options=extra_options,
        )
        return result.model_dump_json()

    # Register Tool 13: get_approval_status (async approval polling)
    # Frameworks cache callback signatures/type adapters beyond the lifetime
    # of a server. Its replay callback must not make those caches own the
    # server and every registered tool.
    mcp_reference = weakref.ref(mcp)

    @mcp.tool()
    async def get_approval_status(
        request_id: str,
        ctx: Optional[Context] = None,
        wake_url: str | None = None,
    ) -> str:
        """Check the status of a pending approval request.

        Supply wake_url once to register a private HTTPS notification without
        running the call. After notification, omit wake_url to collect the result.

        For synchronous calls wait for the original response. If polling is
        unavailable, stop and ask the operator to check the request. Never
        resubmit a pending call. Polling may execute the approved operation.

        Restricted runtimes receive their own status and final tool result.
        Other clients can also receive the event log, votes and comments.

        Call this after a tool returns a response with status 'pending_approval'
        to follow the request through its approval route. Without a webhook
        or timer, keep your turn open and check again. Questions can
        deliver an answer on a later turn. Follow the returned instructions
        and poll_interval_seconds for longer waits. Stop on a terminal decision
        or error.
        """
        import json
        from preloop.services.dynamic_fastmcp_http import get_current_user_context
        from preloop.models.db.session import get_async_db_session

        from preloop.services import approval_wake as wake
        from preloop.models.crud import approval_wake as outbox
        from preloop.config import settings
        from preloop.utils.encryption import encrypt_value

        if wake_url is None:
            wake_url = wake.secret_url.get()
        user_context = get_current_user_context()

        if not user_context:
            return json.dumps({"error": "No user context available"})

        try:
            UUID(str(request_id))
        except (ValueError, TypeError, AttributeError):
            logger.warning(
                "Invalid approval request ID for account %s", user_context.account_id
            )
            return json.dumps(
                {
                    "error": (
                        f"Invalid approval request id '{request_id}'. "
                        "Expected a UUID returned by a pending approval tool call."
                    )
                }
            )

        try:
            async with get_async_db_session() as db:
                # Fetch the approval request, verifying account ownership.
                # Use FOR UPDATE to prevent concurrent poll requests from
                # both executing the tool when status becomes "approved".
                from preloop.models.crud.approval_request import (
                    get_replay_request_async,
                )

                for attempt in range(2):
                    approval_request = await get_replay_request_async(
                        db, request_id=request_id, account_id=user_context.account_id
                    )
                    if not approval_request or not await _can_poll_approval(
                        db, user_context, approval_request, ctx=ctx
                    ):
                        return json.dumps(
                            {
                                "error": f"Approval request '{request_id}' not found or access denied"
                            }
                        )
                    from preloop.services import continuation

                    if wake_url is not None:
                        if not wake.owns(user_context, approval_request):
                            return json.dumps(
                                {"error": "Approval not found or access denied"}
                            )
                        if approval_request.wake_state:
                            return json.dumps(
                                {
                                    "wake": approval_request.wake_state,
                                    "message": "A webhook was already registered. The destination cannot be changed.",
                                }
                            )
                        context = approval_request.rule_context or {}
                        prior = context.get(continuation.RECEIPT_KEY)
                        if (
                            not settings.webhook_delivery_enabled
                            or (
                                prior is not None
                                and prior.get("action") != continuation.HOLD
                            )
                            or not await outbox.allowed(db, approval_request)
                        ):
                            return json.dumps(
                                {"error": f"Webhook unavailable. {wake.FALLBACK}"}
                            )
                        if not attempt:
                            if not await wake.prepare(
                                db, user_context.account_id, wake_url
                            ):
                                return json.dumps(
                                    {"error": f"Webhook refused. {wake.FALLBACK}"}
                                )
                            # Recheck ownership, limits and terminal state after DNS.
                            continue
                        # Reserve the same delivery slot as claim_continuation
                        # under the replay lock, atomically with the subscription.
                        if prior is None:
                            approval_request.rule_context = {
                                **context,
                                continuation.RECEIPT_KEY: {"state": "webhook"},
                            }
                        await outbox.register(
                            db, approval_request, encrypt_value(wake_url)
                        )
                        await _announce_replay(UUID(request_id))
                        return json.dumps(
                            {
                                "wake": "registered",
                                "message": (
                                    "On notification, call "
                                    "get_approval_status(request_id) without wake_url."
                                ),
                            }
                        )

                    managed_poll = bool(
                        continuation.is_poll_call(approval_request)
                        and approval_request.runtime_session_id
                        and approval_request.managed_agent_id
                    )
                    if (
                        managed_poll
                        and approval_request.status == "pending"
                        and not attempt
                    ):
                        # Under the replay lock, advertise the live poll before
                        # releasing the connection for the long wait.
                        approval_request.last_polled_at = datetime.now(UTC).replace(
                            tzinfo=None
                        )
                    if (
                        attempt
                        or approval_request.status != "pending"
                        or getattr(user_context, "credential_type", None)
                        == "restricted_runtime"
                        or not await _wait_for_replay(
                            db, approval_request, ctx, managed_poll=managed_poll
                        )
                    ):
                        break

                if approval_request.status == "pending":
                    from preloop.services.approval_service import ApprovalService

                    service = ApprovalService(db, "")
                    expired = await service.expire_if_overdue(approval_request)
                    if expired is not None:
                        approval_request = expired
                    if approval_request.status == "approved":
                        # The commit released the lock and what was loaded.
                        approval_request = await get_replay_request_async(
                            db,
                            request_id=request_id,
                            account_id=user_context.account_id,
                        )

                if approval_request is None:
                    return json.dumps(
                        {"error": "Approval request is no longer available"}
                    )
                if managed_poll and approval_request.status in ("approved", "declined"):
                    if continuation.in_flight(approval_request):
                        return json.dumps(
                            {
                                "request_id": request_id,
                                "status": "pending",
                                "message": "Delivery in progress. Check again in a moment.",
                                "poll_interval_seconds": 1,
                            }
                        )
                    if not continuation.decided_automatically(approval_request):
                        continuation.collect_poll(approval_request)

                from preloop.models.crud.approval_request import get_replay_events_async

                restricted = (
                    getattr(user_context, "credential_type", None)
                    == "restricted_runtime"
                )
                events = (
                    []
                    if restricted
                    else await get_replay_events_async(db, approval_request.id)
                )

                from preloop.utils.approval_origin import (
                    hook_recorded_approval_note,
                    hook_recorded_tool_origin,
                )
                from preloop.services.external_approval import (
                    hide_agent_comment,
                    scope_replay,
                    outcome_error,
                )

                private_comment = hide_agent_comment(approval_request)
                scope_context = getattr(approval_request, "rule_context", None)
                scope_context = scope_context if isinstance(scope_context, dict) else {}
                is_scope_approval = (
                    scope_context.get("source") == "upstream_scope_refusal"
                )
                external_reference = getattr(
                    approval_request, "external_reference", None
                )
                external_reference = (
                    external_reference if isinstance(external_reference, str) else None
                )

                # Build event log
                event_log = []
                for event in events:
                    entry = {
                        "timestamp": event.timestamp.replace(tzinfo=None).isoformat()
                        + "Z",
                        "type": event.event_type,
                        "detail": event.detail,
                    }
                    if event.comment and not private_comment and not is_scope_approval:
                        entry["comment"] = event.comment
                    event_log.append(entry)

                # Build response
                response = {
                    "request_id": str(approval_request.id),
                    "status": approval_request.status,
                    "tool_name": approval_request.tool_name,
                    "events": event_log,
                }

                from preloop.services.approval_outcome import (
                    ApprovalOutcome,
                    read_approval_outcome,
                    decline_count,
                )

                response["decline_count"] = decline_count(approval_request)
                if not restricted and approval_request.status != "pending":
                    outcome = await db.run_sync(
                        lambda session: read_approval_outcome(session, approval_request)
                    )
                    if isinstance(outcome, ApprovalOutcome):
                        response["approval_outcome"] = outcome.model_dump()

                from preloop.services.approval_edit import is_edited, told_agent

                edited = is_edited(approval_request)
                if edited and approval_request.status == "approved":
                    outcome_name = (response.get("approval_outcome") or {}).get(
                        "arguments_changed_by"
                    )
                    response["argument_changes_note"] = told_agent(
                        approval_request, outcome_name
                    )

                if external_reference and not restricted:
                    response["external_reference"] = external_reference

                if approval_request.status == "expired":
                    from preloop.services.approval_helper import (
                        EXPIRED_APPROVAL_MESSAGE,
                    )

                    response["message"] = EXPIRED_APPROVAL_MESSAGE
                from preloop.services import question_defaults

                response.update(question_defaults.default_state(approval_request))
                if approval_request.status == "pending" and (
                    question_defaults.has_timeout_default(approval_request)
                ):
                    response["message"] = question_defaults.agent_notice(
                        approval_request
                    )
                elif approval_request.status in ("pending", "expired") and (
                    refused := question_defaults.refused(approval_request)
                ):
                    response["message"] = " ".join(
                        filter(
                            None,
                            (
                                response.get("message"),
                                question_defaults.refusal_text(refused),
                            ),
                        )
                    )
                if is_dismissed(approval_request):
                    # Before every other word on the call: do not try it again.
                    response["message"] = DISMISSED_MESSAGE
                if scope_context.get("caller_stopped_at"):
                    response["execution"] = "not_executed_agent_stopped"
                    response["caller_stopped_at"] = scope_context["caller_stopped_at"]
                    response.setdefault("message", approval_request.execution_notice)
                    return json.dumps(response)

                if approval_request.status == "pending" and not is_dismissed(
                    approval_request
                ):
                    from preloop.services.approval_polling import polling_fields

                    poll = polling_fields(
                        request_id,
                        requested_at=getattr(approval_request, "requested_at", None),
                        expires_at=approval_request.expires_at,
                        open_question=_is_builtin_question(approval_request),
                        decision_only=(
                            scope_context.get("original_call_only") is True
                            or hook_recorded_tool_origin(approval_request.tool_args)
                            is not None
                        ),
                        managed=managed_poll,
                    )
                    if "timeout_seconds" in poll:
                        response["remaining_seconds"] = poll["timeout_seconds"]
                    if response.get("message"):
                        poll["message"] += f" {response['message']}"
                    response.update(poll)

                # Add vote counts if responses exist
                if approval_request.responses:
                    approved_count = sum(
                        1
                        for r in approval_request.responses
                        if r.get("decision") == "approved"
                    )
                    response["approvals_received"] = approved_count

                # If approved, execute the tool and return the result.
                # Uses a "claim + execute" pattern to avoid holding the DB
                # lock during potentially long tool execution.
                if approval_request.status == "approved":
                    cached = approval_request.tool_result
                    hook_origin = hook_recorded_tool_origin(approval_request.tool_args)

                    # A hook-recorded request (e.g. Claude Code's native
                    # ToolSearch) is a decision for the harness, not a call
                    # Preloop can run: report it, and leave tool_result
                    # untouched so a native grant can still be claimed (#2595).
                    if scope_context.get("original_call_only") is True or (
                        scope_context.get("mcp_execution") == "inline"
                        and not approval_request.execution_id
                    ):
                        response["execution"] = "handled_by_original_call"
                    elif hook_origin is not None:
                        response["execution"] = "not_run_hook_recorded"
                        response["tool_origin"] = hook_origin
                        response["hook_call_note"] = hook_recorded_approval_note(
                            str(approval_request.tool_name), hook_origin
                        )

                    elif isinstance(cached, dict) and cached.get("_executing"):
                        response["status"] = "executing"

                    # Execution failed previously — return the error without
                    # re-executing (prevents retry loops with side effects).
                    elif isinstance(cached, dict) and cached.get("_error"):
                        response["tool_execution_error"] = cached["_error"]

                    # Cached real result (idempotent)
                    elif cached is not None:
                        response["tool_result"] = cached

                    elif approval_request.tool_name == "send_note" and str(
                        approval_request.managed_agent_id
                    ) != str(getattr(user_context, "managed_agent_id", None)):
                        response["tool_execution_error"] = (
                            "Only the sending agent may execute this approved note."
                        )

                    # A flow sees this tool even when its allow-list omits
                    # it (dynamic_fastmcp adds it so a parked run can finish
                    # an approved call); it must not replay a tool the flow
                    # was never allowed to call.
                    elif approval_request.tool_configuration_id is None:
                        response["execution"] = "not_executed_route_removed"
                        response["message"] = (
                            "The original tool configuration was removed."
                        )

                    else:
                        # Claim execution: set a sentinel value and commit to
                        # release the FOR UPDATE lock immediately.
                        tool_name = approval_request.tool_name
                        tool_args = approval_request.tool_args or {}
                        is_proxied = (
                            getattr(
                                approval_request.tool_configuration, "tool_source", None
                            )
                            == "mcp"
                        )
                        # A reference-only approval holds a reference record,
                        # not arguments. The sealed original (deleted at
                        # decision) is used when still present; otherwise the
                        # replay cannot reconstruct the call and fails below.
                        from preloop.services.sensitive_data.reference import (
                            tool_args_for_replay,
                        )

                        tool_args = tool_args_for_replay(tool_args)
                        # ask_user / request_approval store server-only keys
                        # (is_question, dropped_item_keys) beside their
                        # arguments; the tool signature rejects them.
                        from preloop.services.question_schema import (
                            replay_arguments,
                        )

                        if not is_proxied:
                            tool_args = replay_arguments(tool_name, tool_args)
                        req_id = approval_request.id
                        # ask_user replay: the approver's comment IS the
                        # human's answer — capture it before releasing the
                        # lock so the re-executed tool can return it.
                        approver_comment = (
                            None
                            if private_comment or is_scope_approval
                            else approval_request.approver_comment
                        )
                        # Same for a form answer: the data, plus the id it was
                        # decided under, so the replayed tool can return both.
                        approver_answer = approval_request.structured_answer
                        applied_default_at = (
                            approval_request.defaulted_at
                            if getattr(approval_request, "answered_via", None)
                            == "default"
                            and question_defaults.has_timeout_default(approval_request)
                            else None
                        )
                        approval_request.tool_result = {"_executing": True}
                        await db.commit()
                        await _announce_replay(req_id, "running")

                        # Translate user-facing tool name to internal name.
                        # Tools from external MCP servers are registered under
                        # namespaced names: account_{safe_account_id}_{tool_name}
                        # (see DynamicFastMCP._create_tool_wrapper).
                        safe_account_id = str(approval_request.account_id).replace(
                            "-", "_"
                        )
                        internal_name = (
                            f"account_{safe_account_id}_{tool_name}"
                            if is_proxied
                            else tool_name
                        )

                        # Execute the tool OUTSIDE the locked transaction
                        import time as _time

                        exec_start = _time.monotonic()
                        exec_status = "executed"
                        exec_error: Optional[str] = None
                        result_preview: Optional[str] = None
                        replay_grant = None
                        replay_identity = None
                        try:
                            replay_server = mcp_reference()
                            if replay_server is None:
                                raise RuntimeError("MCP server is no longer available")
                            from preloop.services.dynamic_fastmcp import (
                                _approved_answer_var,
                                _approved_comment_var,
                                _approved_defaulted_at_var,
                                _approved_id_var,
                                _bypass_approval_var,
                                _grant_binding_var,
                                _grant_dispatch_var,
                                post_approval_exec_outcome,
                            )

                            replay_grant = None
                            # The upstream sees the correlation id of the
                            # call that paused, not of this polling call.
                            replay_correlation = _correlation_id_var.set(
                                await _approval_correlation_id(
                                    approval_request.account_id, req_id
                                )
                            )
                            _bypass_approval_var.set(True)
                            _approved_comment_var.set(approver_comment)
                            _approved_answer_var.set(approver_answer)
                            _approved_id_var.set(str(req_id))
                            _approved_defaulted_at_var.set(applied_default_at)
                            scope_token = scope_replay.set(
                                {
                                    **scope_context,
                                    "external_reference": external_reference,
                                }
                                if is_scope_approval
                                else None
                            )
                            try:
                                if edited:
                                    # Not the call that was checked when it was
                                    # made: it is sent as a new call instead.
                                    tool_result = await replay_server.run_changed_call(
                                        req_id
                                    )
                                else:
                                    tool_result = await replay_server.call_registered_tool_without_policy(
                                        internal_name,
                                        tool_args,
                                        account_id=str(approval_request.account_id),
                                    )
                            finally:
                                scope_replay.reset(scope_token)
                                _correlation_id_var.reset(replay_correlation)
                                dispatched = _grant_dispatch_var.get(None)
                                replay_identity = (
                                    dispatched.identity if dispatched else None
                                )
                                _grant_dispatch_var.set(None)
                                replay_grant = _grant_binding_var.get(None)
                                _grant_binding_var.set(None)
                                _bypass_approval_var.set(False)
                                _approved_comment_var.set(None)
                                _approved_answer_var.set(None)
                                _approved_id_var.set(None)
                                _approved_defaulted_at_var.set(None)

                            if is_scope_approval and getattr(
                                tool_result, "is_error", False
                            ):
                                from preloop.services.dynamic_fastmcp import (
                                    _tool_error_result,
                                )

                                tool_result = _tool_error_result(
                                    outcome_error(
                                        "approved but retry refused", external_reference
                                    )
                                )
                            # An upstream isError result is not "executed".
                            exec_status, exec_error = post_approval_exec_outcome(
                                tool_result
                            )

                            # Normalise the result to a JSON-safe dict
                            if hasattr(tool_result, "model_dump"):
                                result_data = tool_result.model_dump()
                            elif isinstance(tool_result, str):
                                result_data = {"text": tool_result}
                            else:
                                result_data = {"text": str(tool_result)}

                            try:
                                preview_src = result_data.get("text") or json.dumps(
                                    result_data
                                )
                                result_preview = str(preview_src)[:500]
                            except Exception:
                                result_preview = None

                        except Exception as exec_err:
                            logger.error(
                                f"Error executing tool after approval: {type(exec_err).__name__}"
                            )
                            # Store a failure sentinel so subsequent polls
                            # do not re-execute the tool.
                            exec_error = (
                                outcome_error(
                                    "approved but retry failed", external_reference
                                )
                                if is_scope_approval
                                else str(exec_err)
                            )
                            result_data = {"_error": exec_error}
                            response["tool_execution_error"] = exec_error
                            exec_status = "failed"

                        elapsed_ms = int((_time.monotonic() - exec_start) * 1000)

                        # Store the result and its audit intent in one transaction.
                        from preloop.services.approval_service import (
                            enqueue_approval_audit,
                        )
                        from preloop.models.crud.approval_request import (
                            get_approval_request_async,
                        )

                        async with get_async_db_session() as db2:
                            ar = await get_approval_request_async(db2, req_id)
                            if (
                                ar
                                and applied_default_at is not None
                                and ar.answered_via != "default"
                            ):
                                # Overruled while the default was being read:
                                # the next poll reads the person's answer.
                                result_data = {
                                    "text": "A person overruled the default. "
                                    "Read the status again."
                                }
                                ar.tool_result = None
                                await db2.commit()
                            elif ar:
                                from preloop.models.crud import crud_approval_request

                                await db2.run_sync(
                                    lambda session: crud_approval_request.update(
                                        session,
                                        db_obj=ar,
                                        obj_in={"tool_result": result_data},
                                        commit=False,
                                    )
                                )
                                await enqueue_approval_audit(
                                    db2,
                                    "log_approval_tool_executed",
                                    account_id=str(approval_request.account_id),
                                    approval_id=req_id,
                                    tool_name=tool_name,
                                    status=exec_status,
                                    duration_ms=elapsed_ms,
                                    result_preview=result_preview,
                                    error=exec_error,
                                    extra_details={
                                        "tool_source": "mcp"
                                        if is_proxied
                                        else "builtin",
                                        **(
                                            {"grant": replay_grant}
                                            if replay_grant is not None
                                            else {}
                                        ),
                                        **(
                                            {"upstream_identity": replay_identity}
                                            if replay_identity
                                            else {}
                                        ),
                                    },
                                    execution_id=str(approval_request.execution_id)
                                    if approval_request.execution_id
                                    else None,
                                )
                                await db2.commit()
                        await _announce_replay(req_id, exec_status)

                        if "_error" not in (result_data or {}):
                            response["tool_result"] = result_data

                # If declined/cancelled, include the reason
                if approval_request.status in ("declined", "cancelled"):
                    if (
                        not restricted
                        and approval_request.approver_comment
                        and not private_comment
                        and not is_scope_approval
                    ):
                        response["reason"] = approval_request.approver_comment

                if is_scope_approval and approval_request.status in {
                    "declined",
                    "cancelled",
                    "expired",
                }:
                    response["tool_execution_error"] = outcome_error(
                        approval_request.status, external_reference
                    )
                if managed_poll:
                    await db.commit()
                return json.dumps(response)

        except Exception as e:
            logger.error(f"Error checking approval status: {type(e).__name__}")
            return json.dumps({"error": "Failed to check approval status"})

    logger.info("Default tools registered with DynamicFastMCP")

    return mcp
