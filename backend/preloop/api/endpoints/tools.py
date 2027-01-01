"""Tools router for managing available tools and their configurations.

IMPORTANT: BUILTIN_TOOLS metadata must match the tool implementations in
preloop/services/initialize_mcp.py to ensure consistency between REST API and MCP.
"""

import json
import logging
import re
from urllib.parse import urlparse
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Dict, List, Literal, Optional
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints import console_rules
from preloop.api.loop_safety import run_db_off_loop
from preloop.api.common import get_account_for_user
from preloop.models import models
from preloop.models.models.user import User
from preloop.models.crud import (
    crud_approval_workflow,
    crud_audit_log,
    crud_managed_agent,
    crud_mcp_server,
    crud_mcp_tool,
    crud_tool_configuration,
    crud_tool_access_rule,
    crud_tracker,
    tool_sets,
)
from preloop.route_fields import RouteFields, tool_output
from preloop.schemas.management_tools import MANAGEMENT_NAMES, MANAGEMENT_TOOLS
from preloop.models.db.session import get_db_session
from preloop.models.models.account import Account
from preloop.models.schemas.tool_configuration import (
    ApprovalWorkflowCreate,
    ApprovalWorkflowResponse,
    ApprovalWorkflowUpdate,
    ToolConfigurationCreate,
    ToolConfigurationResponse,
    ToolConfigurationUpdate,
)
from preloop.schemas.tool_approval_condition import (
    ToolApprovalConditionCreate,
    ToolApprovalConditionResponse,
    ConditionTestRequest,
    ConditionTestResponse,
)
from preloop.services.mcp_tool_discovery import takes_free_form_code
from preloop.services.code_call_profiles import inspection_profile_name
from preloop.services.mcp_tool_collisions import (
    warnings_from_loaded,
    exposed_tool_name,
)
from preloop.services.native_shell_preset import (
    DESTRUCTIVE_SHELL_PRESET,
    NativeShellPreset,
    install_destructive_shell_rules,
)
from preloop.services.policy.loader import _detect_condition_type
from preloop.services.policy_evaluator import evaluate_cel_expression
from preloop.services.runner_mcp import can_use
from preloop.services.tool_schema_tokens import estimate_tool_schema_tokens
from preloop.services.tool_usage_stats import ToolUsageStatsService
from preloop.schemas.flow_change import FLOW_DEFINITION_TOOLS
from preloop.schemas.ci_health import CI_HEALTH_REPORT_TOOL
from preloop.schemas.flow_state import FLOW_STATE_TOOLS
from preloop.schemas.gateway_usage import GatewayUsageByTool
from preloop.schemas.tool_summary import ToolRuleIndexRow, ToolSummaryResponse
from preloop.utils.audit import log_config_change
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

from preloop.tools.builtin_defs import (
    ISSUE_REFERENCE_FORMS,
    GET_PULL_REQUEST_DESCRIPTION,
    PR_PROJECT_PARAMETER_DESCRIPTION,
    PULL_REQUEST_PARAMETER_DESCRIPTION,
    REVIEWED_COMMIT_DESCRIPTION,
    ASK_USER_TOOL,
    DEPOSIT_ARTIFACT_TOOL,
    REPORT_OUTCOME_TOOL,
    GET_ARTIFACT_TOOL,
    GET_EXECUTION_TOOL,
    GET_ISSUE_DESCRIPTION,
    GET_ISSUE_SCHEMA,
    PERMISSION_PROMPT_TOOL,
    REQUEST_APPROVAL_TOOL,
    RESOLVE_SBOM_UPSTREAMS_TOOL,
    RUN_FLOW_TOOL,
    SEARCH_ARTIFACTS_TOOL,
    LIST_SESSIONS_TOOL,
    SEARCH_SESSIONS_TOOL,
    SEND_NOTE_TOOL,
    TOOL_NAME_ALIASES as TOOL_NAME_ALIASES,
    UPDATE_ISSUE_DESCRIPTION,
    UPDATE_ISSUE_SCHEMA,
)
from preloop.tools.native_defs import NATIVE_TOOL_NAMES, NATIVE_TOOLS
from preloop.api.heavy_routes import heavy_route

logger = logging.getLogger(__name__)
router = APIRouter()

# Define builtin tools metadata
# NOTE: Implementations live in initialize_mcp.py; shared defs in builtin_defs.py
BUILTIN_TOOLS = [
    *MANAGEMENT_TOOLS,
    *FLOW_DEFINITION_TOOLS,
    *FLOW_STATE_TOOLS,
    CI_HEALTH_REPORT_TOOL,
    REQUEST_APPROVAL_TOOL,
    ASK_USER_TOOL,
    PERMISSION_PROMPT_TOOL,
    RESOLVE_SBOM_UPSTREAMS_TOOL,
    SEND_NOTE_TOOL,
    RUN_FLOW_TOOL,
    GET_EXECUTION_TOOL,
    SEARCH_SESSIONS_TOOL,
    LIST_SESSIONS_TOOL,
    DEPOSIT_ARTIFACT_TOOL,
    SEARCH_ARTIFACTS_TOOL,
    GET_ARTIFACT_TOOL,
    REPORT_OUTCOME_TOOL,
    {
        "name": "get_issue",
        "description": GET_ISSUE_DESCRIPTION,
        "source": "builtin",
        "requires_tracker": True,
        "required_tracker_types": [],
        "schema": GET_ISSUE_SCHEMA,
    },
    {
        "name": "create_issue",
        "description": "Create a new issue in a project",
        "source": "builtin",
        "requires_tracker": True,
        "required_tracker_types": [],
        "schema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Project identifier"},
                "title": {"type": "string", "description": "Issue title"},
                "description": {"type": "string", "description": "Issue description"},
                "labels": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Issue labels",
                },
                "assignee": {"type": "string", "description": "Assignee username"},
                "priority": {"type": "string", "description": "Issue priority"},
                "status": {"type": "string", "description": "Issue status"},
            },
            "required": ["project", "title", "description"],
        },
    },
    {
        "name": "update_issue",
        "description": UPDATE_ISSUE_DESCRIPTION,
        "source": "builtin",
        "requires_tracker": True,
        "required_tracker_types": [],
        "schema": UPDATE_ISSUE_SCHEMA,
    },
    {
        "name": "search_issues",
        "description": "Search issues and comments across connected trackers using similarity or fulltext search. Read-only.",
        "source": "builtin",
        "requires_tracker": True,
        "required_tracker_types": [],
        "schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "project": {
                    "type": "string",
                    "description": "Project identifier or slug to narrow search scope",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of results to return",
                    "default": 10,
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "search",
        "description": (
            "Search for issues and comments in connected trackers. "
            "(Deprecated: use search_issues instead. Will be removed in 0.18.0.)"
        ),
        "source": "builtin",
        "requires_tracker": True,
        "required_tracker_types": [],
        "default_enabled": False,
        "schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "project": {"type": "string", "description": "Project identifier"},
                "limit": {
                    "type": "integer",
                    "description": "Maximum results",
                    "default": 10,
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "estimate_compliance",
        "description": "Estimate compliance for a list of issues provided as URLs or issue keys",
        "source": "builtin",
        "requires_tracker": True,
        "required_tracker_types": [],
        "default_enabled": False,
        "schema": {
            "type": "object",
            "properties": {
                "issues": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Issue identifiers. " + ISSUE_REFERENCE_FORMS,
                },
                "compliance_metric": {"type": "string", "default": "DoR"},
            },
            "required": ["issues"],
        },
    },
    {
        "name": "improve_compliance",
        "description": "Get suggestions to improve compliance for a list of issues",
        "source": "builtin",
        "requires_tracker": True,
        "required_tracker_types": [],
        "default_enabled": False,
        "schema": {
            "type": "object",
            "properties": {
                "issues": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Issue identifiers. " + ISSUE_REFERENCE_FORMS,
                },
                "compliance_metric": {"type": "string", "default": "DoR"},
            },
            "required": ["issues"],
        },
    },
    {
        "name": "add_comment",
        "description": "Add a comment to an issue, pull request, or merge request. For general comments: provide just target and comment. For inline code comments: also provide path and line. To reply to a thread: provide in_reply_to with the comment ID.",
        "source": "builtin",
        "requires_tracker": True,
        "required_tracker_types": [],
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "Issue, PR, or MR identifier (URL, key, or ID). "
                    "For a merge request: 'group/project!12' or its URL. "
                    "For an issue: " + ISSUE_REFERENCE_FORMS,
                },
                "comment": {
                    "type": "string",
                    "description": "Comment text (supports markdown)",
                },
                "path": {
                    "type": "string",
                    "description": "File path for inline comment",
                },
                "line": {
                    "type": "integer",
                    "description": "Line number in the diff",
                },
                "side": {
                    "type": "string",
                    "enum": ["LEFT", "RIGHT"],
                    "description": "OLD or NEW file",
                    "default": "RIGHT",
                },
                "in_reply_to": {
                    "type": "string",
                    "description": "Comment ID to reply to (creates thread)",
                },
            },
            "required": ["target", "comment"],
        },
    },
    {
        "name": "update_comment",
        "description": "Update or resolve an existing comment on a pull request or merge request. Supports both inline review comments and PR conversation comments (issue comments). To update the comment text: provide body with new content. To resolve/unresolve a thread: provide resolved as true/false (only works for review_comment type). Use comment_type to specify the comment type, or omit to auto-detect.",
        "source": "builtin",
        "requires_tracker": True,
        "required_tracker_types": ["github", "gitlab", "bitbucket", "azure_devops"],
        "schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "PR/MR identifier (URL or owner/repo#number format)",
                },
                "comment_id": {
                    "type": "string",
                    "description": "ID of the comment to update",
                },
                "body": {
                    "type": "string",
                    "description": "New comment content",
                },
                "resolved": {
                    "type": "boolean",
                    "description": "Resolve or unresolve the thread (only works for review_comment type)",
                },
                "thread_id": {
                    "type": "string",
                    "description": "Thread/discussion ID for resolution. For GitHub: the review thread node_id (e.g., 'PRRT_...'). For GitLab: the discussion ID.",
                },
                "comment_type": {
                    "type": "string",
                    "enum": ["review_comment", "issue_comment"],
                    "description": "Type of comment: 'review_comment' for inline code review comments, 'issue_comment' for PR conversation comments. If omitted, tries review_comment first then issue_comment. Tip: get_pull_request includes 'type' field for each comment.",
                },
            },
            "required": ["target", "comment_id"],
        },
    },
    {
        "name": "get_pull_request",
        "description": GET_PULL_REQUEST_DESCRIPTION,
        "source": "builtin",
        "requires_tracker": True,
        "required_tracker_types": ["github", "gitlab", "bitbucket", "azure_devops"],
        "schema": {
            "type": "object",
            "properties": {
                "pull_request": {
                    "type": "string",
                    "description": PULL_REQUEST_PARAMETER_DESCRIPTION,
                },
                "include_comments": {
                    "type": "boolean",
                    "description": "Include all comments/discussions",
                    "default": True,
                },
                "include_diff": {
                    "type": "boolean",
                    "description": "Include file changes",
                    "default": True,
                },
                "project": {
                    "type": "string",
                    "description": PR_PROJECT_PARAMETER_DESCRIPTION,
                },
            },
            "required": ["pull_request"],
        },
    },
    {
        "name": "update_pull_request",
        "description": "Update a pull request's metadata, submit a review, and/or manage reactions. To update PR properties: provide title, description, labels, state, assignees, reviewers, draft. To submit a review: provide review_action (approve/request_changes/comment) with optional review_body and review_comments for inline feedback. To add/remove reactions: use add_reaction or remove_reaction with emoji names.",
        "source": "builtin",
        "requires_tracker": True,
        "required_tracker_types": ["github", "gitlab", "bitbucket", "azure_devops"],
        "schema": {
            "type": "object",
            "properties": {
                "pull_request": {
                    "type": "string",
                    "description": PULL_REQUEST_PARAMETER_DESCRIPTION,
                },
                "project": {
                    "type": "string",
                    "description": PR_PROJECT_PARAMETER_DESCRIPTION,
                },
                "title": {"type": "string", "description": "New title"},
                "description": {
                    "type": "string",
                    "description": "New description/body",
                },
                "state": {
                    "type": "string",
                    "enum": ["open", "closed"],
                    "description": "New state (open/closed for GitHub, close/reopen for GitLab)",
                },
                "labels": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Label names",
                },
                "assignees": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Assignee usernames",
                },
                "reviewers": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Reviewer usernames",
                },
                "draft": {"type": "boolean", "description": "Mark as draft"},
                "review_action": {
                    "type": "string",
                    "enum": [
                        "approve",
                        "request_changes",
                        "comment",
                        "unapprove",
                        "remove_request_changes",
                    ],
                    "description": "Submit a review with this action. unapprove and remove_request_changes withdraw an earlier verdict (Bitbucket only).",
                },
                "review_body": {
                    "type": "string",
                    "description": "Summary comment for the review",
                },
                "review_comments": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Inline comments: [{path, line, body, side}]. Each comment requires path, line, and body. On Bitbucket, task: true also opens a pull request task on the comment.",
                },
                "reviewed_commit": {
                    "type": "string",
                    "description": REVIEWED_COMMIT_DESCRIPTION,
                },
                "add_reaction": {
                    "type": "string",
                    "description": "Add a reaction emoji. GitHub: +1, -1, laugh, confused, heart, hooray, rocket, eyes. GitLab: thumbsup, thumbsdown, smile, eyes, rocket, etc.",
                },
                "remove_reaction": {
                    "type": "string",
                    "description": "Remove a reaction emoji (same names as add_reaction)",
                },
            },
            "required": ["pull_request"],
        },
    },
    {
        "name": "create_pull_request",
        "description": (
            "Create a pull request (GitHub or Bitbucket Cloud) or merge request "
            "(GitLab). Auto-detects the platform from the synced project. "
            "For Bitbucket Cloud, use reviewer account IDs or UUIDs and "
            "extra_options.close_source_branch. GitLab supports options such as "
            "squash, remove_source_branch, assignee_ids, reviewer_ids and milestone_id."
        ),
        "source": "builtin",
        "requires_tracker": True,
        "required_tracker_types": ["github", "gitlab", "bitbucket"],
        "schema": {
            "type": "object",
            "properties": {
                "project": {
                    "type": "string",
                    "description": "Project identifier (slug like owner/repo, full path, or URL)",
                },
                "title": {
                    "type": "string",
                    "description": "PR/MR title",
                },
                "source_branch": {
                    "type": "string",
                    "description": "Branch containing the changes (head branch)",
                },
                "target_branch": {
                    "type": "string",
                    "description": "Branch to merge into (base branch)",
                },
                "description": {
                    "type": "string",
                    "description": "PR/MR description/body",
                },
                "draft": {
                    "type": "boolean",
                    "description": "Create as draft",
                    "default": False,
                },
                "assignees": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Assignee usernames",
                },
                "reviewers": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Reviewer usernames",
                },
                "labels": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Label names",
                },
                "milestone": {
                    "type": "string",
                    "description": "Milestone number or title",
                },
                "extra_options": {
                    "type": "object",
                    "description": "Additional options (GitLab: squash, remove_source_branch, assignee_ids, reviewer_ids, milestone_id, allow_collaboration)",
                },
            },
            "required": ["project", "title", "source_branch", "target_branch"],
        },
    },
    {
        "name": "get_approval_status",
        "description": "Check the status of a pending approval request. Returns a detailed event log of the approval route.",
        "source": "builtin",
        "requires_tracker": False,
        "required_tracker_types": [],
        "schema": {
            "type": "object",
            "properties": {
                "request_id": {
                    "type": "string",
                    "description": "The approval request ID returned by a tool that triggered an approval route",
                },
                "wake_url": {
                    "type": "string",
                    "description": "Register an HTTPS notification without collecting the result.",
                },
            },
            "required": ["request_id"],
        },
    },
]


class ToolUsageStatsResponse(BaseModel):
    """Account-wide tool invocation and schema-cost stats."""

    period_start: datetime
    period_end: datetime
    tools: List[GatewayUsageByTool] = Field(default_factory=list)


class RecentToolCall(BaseModel):
    """One recent call of a tool, to test a rule against."""

    arguments: Dict[str, Any]
    event_id: str | None = None
    called_at: Optional[str] = None
    status: Optional[str] = None


@router.get("/tools/recent-calls", response_model=List[RecentToolCall])
@require_permission("view_audit_logs")
def list_recent_tool_calls(
    tool_name: str = Query(..., description="Tool name agents see"),
    limit: int = Query(5, ge=1, le=20),
    distinct: bool = Query(True, description="Collapse identical argument sets"),
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> List[RecentToolCall]:
    """Return recent calls with retained arguments, newest first.

    Args:
        tool_name: Tool name agents see.
        limit: Maximum number of returned calls.
        distinct: Collapse calls with identical arguments in the example picker.
        account: Current user's account.
        current_user: The signed-in user.
        db: Database session.

    Returns:
        Audit events usable as sample inputs for the policy evaluator.
    """
    if not distinct:
        # A refused call may only have a policy event. Use the same grouping as
        # Audit so the decision and eventual execution count as a single call.
        groups, _ = crud_audit_log.get_grouped_by_correlation(
            db, account_id=account.id, tool_names=[tool_name], limit=50, count_limit=0
        )
        logs = [
            group["primary_event"]
            for group in groups
            if group["primary_event"].action
            in {"tool_call", "policy_deny", "policy_require_approval"}
        ]
    else:
        logs = crud_audit_log.get_by_account(
            db,
            account_id=account.id,
            action="tool_call",
            resource_type="tool",
            resource_id=tool_name,
            limit=50,
        )
    seen: set[str] = set()
    calls: List[RecentToolCall] = []
    for log in logs:
        details = log.details or {}
        arguments = details.get("tool_args", details.get("arguments"))
        if not isinstance(arguments, dict):
            continue
        key = json.dumps(arguments, sort_keys=True, default=str)
        if not distinct:
            if (
                arguments.get("_preloop_reference") is True
                or "_preloop_sealed_args" in arguments
                or "_preloop_policy_held_args" in arguments
                or "[REDACTED:" in key
                or "***REDACTED***" in key
            ):
                continue
        else:
            if key in seen:
                continue
            seen.add(key)
        stamp = getattr(log, "timestamp", None) or getattr(log, "created_at", None)
        calls.append(
            RecentToolCall(
                arguments=arguments,
                event_id=str(log.id) if getattr(log, "id", None) else None,
                called_at=stamp.isoformat() if stamp else None,
                status=log.status,
            )
        )
        if len(calls) >= limit:
            break
    return calls


@router.get("/tools/stats", response_model=ToolUsageStatsResponse)
@heavy_route
@require_permission("view_cost")
def get_tool_usage_stats(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    include_agents: Annotated[
        bool,
        Query(
            description=(
                "Include the per-agent breakdown (usage_by_agent). Lists that "
                "show per-tool totals only pass false for a smaller response."
            )
        ),
    ] = True,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ToolUsageStatsResponse:
    """Return account-wide tool invocation counts and schema-injection cost."""
    service = ToolUsageStatsService(db)
    end = end_date or datetime.now(timezone.utc)
    start = start_date or (end - timedelta(days=30))
    tools = service.get_account_usage_by_tool(
        account_id=str(account.id),
        start_date=start,
        end_date=end,
        include_agents=include_agents,
    )
    return ToolUsageStatsResponse(
        period_start=start,
        period_end=end,
        tools=tools,
    )


def _native_tool_row(
    *,
    name: str,
    description: str,
    adapters: List[str],
    parameters: Dict[str, Any],
    config: Any,
    rules_by_config: Dict[str, list],
    condition_map: Dict[str, bool],
    agent_scoped_enables: Dict[tuple, list],
) -> Dict[str, Any]:
    """Build a list-endpoint row for a native (agent-source) tool."""
    config_id = str(config.id) if config else None
    justification_mode = config.justification_mode if config else None
    if justification_mode is not None and not isinstance(justification_mode, str):
        justification_mode = None
    schema = {"type": "object", "properties": parameters}
    has_condition = bool(config_id and condition_map.get(config_id, False))
    return {
        "name": name,
        "description": description,
        "source": "agent",
        "source_id": None,
        "source_name": "Agent",
        "adapters": list(adapters),
        "parameters": parameters,
        "schema": schema,
        "is_enabled": config.is_enabled if config else True,
        "requires_tracker": False,
        "required_tracker_types": [],
        "is_supported": True,
        "unsupported_reason": None,
        "approval_workflow_id": str(config.approval_workflow_id)
        if config and config.approval_workflow_id
        else None,
        "config_id": config_id,
        "has_condition": has_condition,
        "has_approval_condition": has_condition,
        "access_rules": rules_by_config.get(config_id, []) if config_id else [],
        "justification_mode": justification_mode,
        "enabled_for_agents": agent_scoped_enables.get((name, "agent", None), []),
        "schema_tokens_estimate": estimate_tool_schema_tokens(
            name=name,
            description=description,
            schema=schema,
            justification_mode=justification_mode,
        ),
    }


@router.get("/tools", response_model=List[Dict])
@require_permission("view_tools")
def list_all_tools(
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> List[Dict]:
    """Return full tool definitions, preserving the existing API contract."""
    tools = _list_tools(account=account, db=db, current_user=current_user)
    return [tool_output(tool) for tool in tools]


def _filter_tools(
    rows: List[Dict], *, query: str, sources: Optional[List[str]]
) -> List[Dict]:
    """Keep the catalogue rows a list asked for.

    Args:
        rows: Catalogue rows from ``_list_tools``.
        query: Text to find in the name, description or server name. Case and
            surrounding spaces are ignored, and an empty query matches all.
        sources: Tool sources to keep, or None for every source.

    Returns:
        The matching rows, in their original order.
    """
    needle = query.strip().lower()
    return [
        row
        for row in rows
        if (not sources or row["source"] in sources)
        and (
            not needle
            or needle
            in f"{row['name']} {row['description']} {row['source_name']}".lower()
        )
    ]


def _page_tools(rows: List[Dict], *, limit: int, offset: int) -> List[Dict]:
    """Cut one page in an order that is the same for every request.

    Servers and built-in tools already have a fixed order, but the tools of
    one server come back in whatever order the database reads them. Without a
    sort, a tool could appear on two pages or on none.

    Args:
        rows: Filtered catalogue rows.
        limit: Page size.
        offset: Rows to skip.

    Returns:
        The rows of the page.
    """
    groups: Dict[tuple, int] = {}
    for row in rows:
        groups.setdefault((row["source"], row["source_id"]), len(groups))

    def position(row: Dict) -> tuple[int, str, str]:
        group = groups[(row["source"], row["source_id"])]
        if row["source"] == "builtin":
            return group, "", ""
        return group, row["name"], row["config_id"] or ""

    return sorted(rows, key=position)[offset : offset + limit]


@router.get("/tools/summary", response_model=List[ToolSummaryResponse])
@require_permission("view_tools")
def list_tool_summaries(
    response: Response,
    limit: Annotated[
        Optional[int],
        Query(ge=1, le=200, description="Page size. Omit to list every tool."),
    ] = None,
    offset: Annotated[
        int, Query(ge=0, description="Rows to skip. Applies only with limit.")
    ] = 0,
    q: Annotated[
        str,
        Query(
            max_length=200,
            description="Case-insensitive name, description or server search.",
        ),
    ] = "",
    source: Annotated[
        Optional[List[Literal["builtin", "mcp", "agent"]]],
        Query(description="Repeatable tool source. Omit to list every source."),
    ] = None,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> List[ToolSummaryResponse]:
    """Return list metadata and policy state without input schemas/parameters.

    The full ``/tools`` catalogue remains available for editors that need the
    input definitions. Estimates are calculated from those same full definitions.

    With ``limit`` the list is paged and the ``X-Total-Count`` header carries
    how many tools matched the filters. Without it every match is returned.

    Args:
        response: Receives the ``X-Total-Count`` header.
        limit: Page size, or None for every match.
        offset: Rows to skip, when paging.
        q: Name, description or server search.
        source: Tool sources to list, or None for all of them.
        account: Current user's account.
        current_user: The authenticated user.
        db: Database session.

    Returns:
        One row per matching tool.
    """
    from uuid import UUID
    from preloop.models.crud import tool_sets

    surface = tool_sets.resolve(db, account.id, None, None, user_id=current_user.id)
    matches = _filter_tools(
        _list_tools(account, db, current_user), query=q, sources=source
    )
    if limit is not None:
        response.headers["X-Total-Count"] = str(len(matches))
        matches = _page_tools(matches, limit=limit, offset=offset)
    rows = [ToolSummaryResponse.model_validate(tool_output(row)) for row in matches]
    if surface:
        for tool in rows:
            if tool.source == "agent":
                continue
            tool.in_tool_sets = (
                tool.is_enabled
                and tool.is_supported
                and not tool.missing_tool
                and not tool.shadowed
                and surface.allows(
                    UUID(tool.source_id) if tool.source_id else None,
                    tool.upstream_name or tool.name,
                )
            )
    return rows


class NativeShellPresetInstall(RouteFields):
    """Workflow that should handle the preset's approvals."""

    approval_workflow_id: UUID


class NativeShellPresetResult(BaseModel):
    """Counts of added, rebound and already current rules."""

    created: int
    updated: int
    existing: int


@router.get("/tools/presets/destructive-shell", response_model=NativeShellPreset)
@require_permission("manage_tools")
def get_destructive_shell_preset(
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> NativeShellPreset:
    """Preview the catalog rules and their matching examples."""
    ensure_permission_in_oss(db, current_user, "manage_tools")
    return DESTRUCTIVE_SHELL_PRESET


def _ensure_rule_write(db: Session, current_user: User) -> None:
    """Mirror the RBAC overlay when core performs the permission checks."""
    ensure_permission_in_oss(db, current_user, "manage_tools")
    ensure_permission_in_oss(db, current_user, "manage_policies")


@router.post("/tools/presets/destructive-shell", response_model=NativeShellPresetResult)
@require_permission("manage_tools")
def apply_destructive_shell_preset(
    request: NativeShellPresetInstall,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> NativeShellPresetResult:
    """Install the catalog's destructive shell rule set."""
    _ensure_rule_write(db, current_user)
    try:
        counts = install_destructive_shell_rules(
            db,
            account_id=str(current_user.account_id),
            workflow_id=request.approval_workflow_id,
        )
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if counts["created"] or counts["updated"]:
        log_config_change(
            db,
            user=current_user,
            config_type="tool_rule",
            action="updated" if counts["updated"] else "created",
            new_value={
                "name": DESTRUCTIVE_SHELL_PRESET.name,
                "approval_workflow_id": str(request.approval_workflow_id),
                **counts,
            },
        )
    return NativeShellPresetResult(**counts)


@router.get("/tools/rules", response_model=List[ToolRuleIndexRow])
@require_permission("view_tools")
def list_tool_rules(
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> List[ToolRuleIndexRow]:
    """Return each tool's identity and policy state, for the Policies page.

    Args:
        account: Current user's account.
        current_user: The authenticated user.
        db: Database session.

    Returns:
        One row per catalogue tool, without descriptions or input schemas.
    """
    fields = ToolRuleIndexRow.model_fields
    return [
        ToolRuleIndexRow.model_validate(
            tool_output({key: row[key] for key in fields if key in row})
        )
        for row in _list_tools(account, db, current_user)
    ]


def _list_tools(
    account: Account, db: Session, current_user: User | None = None
) -> List[Dict]:
    """List all available tools (builtin + external) with their configuration status.

    Returns a comprehensive list of:
    - All builtin tools
    - All tools from active MCP servers
    - Native agent tools from the catalogue, plus any seen agent-source
      configurations that are not in the catalogue
    - Configuration status for each tool (enabled/disabled, preloop)

    Args:
        account: Current user's account (from dependency)
        db: Database session
        current_user: Viewer whose caller restrictions may be shown.

    Returns:
        List of tool dictionaries with metadata and configuration
    """
    # Get all tool configurations for this account
    tool_configs = crud_tool_configuration.get_multi_by_account(
        db, account_id=str(account.id), limit=None
    )

    # Create a lookup map: (tool_name, source, mcp_server_id) -> config.
    # Only account-wide rows (managed_agent_id is null) drive the page-level
    # is_enabled/config reporting; agent-scoped rows are collected separately
    # so the UI can show which agents have their own enablement without
    # misreporting the account-wide state.
    config_map = {
        (
            tc.tool_name,
            tc.tool_source,
            str(tc.mcp_server_id) if tc.mcp_server_id else None,
        ): tc
        for tc in tool_configs
        if tc.managed_agent_id is None
    }
    agent_scoped_enables: Dict[tuple, list] = {}
    for tc in tool_configs:
        if tc.managed_agent_id is None or not tc.is_enabled:
            continue
        key = (
            tc.tool_name,
            tc.tool_source,
            str(tc.mcp_server_id) if tc.mcp_server_id else None,
        )
        agent_scoped_enables.setdefault(key, []).append(str(tc.managed_agent_id))

    # Get all access rules for this account
    access_rules = crud_tool_access_rule.get_multi_by_account(
        db, account_id=str(account.id)
    )

    # Create map of config_id -> list of rule dicts
    rules_by_config: Dict[str, list] = {}
    condition_map: Dict[str, bool] = {}
    for rule in access_rules:
        config_id_str = str(rule.tool_configuration_id)
        if config_id_str not in rules_by_config:
            rules_by_config[config_id_str] = []
        rules_by_config[config_id_str].append(
            {
                "id": str(rule.id),
                "action": rule.action,
                "condition_expression": rule.condition_expression,
                "condition_type": rule.condition_type,
                "priority": rule.priority,
                "description": rule.description,
                "is_enabled": rule.is_enabled,
                "approval_behavior": rule.approval_behavior,
                "approval_workflow_id": str(rule.approval_workflow_id)
                if rule.approval_workflow_id
                else None,
            }
        )
        if rule.condition_expression and rule.is_enabled:
            condition_map[config_id_str] = True

    trackers = crud_tracker.get_for_account(db, account_id=str(account.id))
    tracker_types = list(set(tracker.tracker_type for tracker in trackers))
    has_tracker = len(tracker_types) > 0

    tools = []

    from preloop.tools.builtin_defs import BUILTIN_TOOL_ANNOTATIONS

    # Add builtin tools
    for builtin_tool in BUILTIN_TOOLS:
        builtin_key = (builtin_tool["name"], "builtin", None)
        config = config_map.get(builtin_key)
        config_id = str(config.id) if config else None

        requires_tracker = builtin_tool.get("requires_tracker", False)
        required_tracker_types = builtin_tool.get("required_tracker_types") or []

        is_supported = True
        unsupported_reason = None
        if requires_tracker and not has_tracker:
            is_supported = False
            unsupported_reason = "Add a tracker to enable this tool"
        elif required_tracker_types and not any(
            t in tracker_types for t in required_tracker_types
        ):
            is_supported = False
            required_str = ", ".join(required_tracker_types)
            unsupported_reason = f"Add a {required_str} tracker to enable this tool"

        justification_mode = config.justification_mode if config else None
        if justification_mode is not None and not isinstance(justification_mode, str):
            justification_mode = None
        tools.append(
            {
                "name": builtin_tool["name"],
                "read_only_hint": BUILTIN_TOOL_ANNOTATIONS.get(
                    builtin_tool["name"], {}
                ).get("readOnlyHint")
                is True,
                "description": builtin_tool["description"],
                "source": "builtin",
                "source_id": None,
                "source_name": "Built-in",
                "schema": builtin_tool["schema"],
                "is_enabled": config.is_enabled
                if config
                else builtin_tool.get("default_enabled", True),
                "requires_tracker": requires_tracker,
                "required_tracker_types": required_tracker_types,
                "is_supported": is_supported,
                "unsupported_reason": unsupported_reason,
                "approval_workflow_id": str(config.approval_workflow_id)
                if config and config.approval_workflow_id
                else None,
                "config_id": config_id,
                "has_approval_condition": condition_map.get(config_id, False)
                if config_id
                else False,
                "access_rules": rules_by_config.get(config_id, []) if config_id else [],
                "justification_mode": justification_mode,
                "enabled_for_agents": agent_scoped_enables.get(builtin_key, []),
                "schema_tokens_estimate": estimate_tool_schema_tokens(
                    name=builtin_tool["name"],
                    description=builtin_tool["description"],
                    schema=builtin_tool["schema"],
                    justification_mode=justification_mode,
                ),
            }
        )

    # Add external MCP tools
    from preloop.plugins.account_hooks import VISIBLE_MCP_SERVER, extra_visible_ids

    has_shared_servers = bool(extra_visible_ids(db, account.id, VISIBLE_MCP_SERVER))
    list_servers = (
        crud_mcp_server.get_active_visible_by_account
        if has_shared_servers
        else crud_mcp_server.get_active_by_account
    )
    mcp_servers = [
        s
        for s in list_servers(db, account_id=str(account.id))
        if can_use(s, current_user)
    ]
    list_tools = (
        crud_mcp_tool.get_by_visible_servers_for_account
        if has_shared_servers
        else crud_mcp_tool.get_by_servers_for_account
    )
    tools_by_server: Dict[str, list] = {}
    for tool in list_tools(
        db, account_id=str(account.id), server_ids=[server.id for server in mcp_servers]
    ):
        tools_by_server.setdefault(str(tool.mcp_server_id), []).append(tool)

    # Warnings from the rows just loaded, so this list does not read them again.
    mcp_warnings = (
        warnings_from_loaded(mcp_servers, tools_by_server) if mcp_servers else {}
    )
    from preloop.models.crud import crud_rest_api
    from preloop.services.effective_access import rest_restriction
    from preloop.services.kill_switch import tools_halted

    methods = crud_rest_api.published_methods(
        db,
        server_ids=[
            server.id
            for server in mcp_servers
            if getattr(server, "transport", None) == "rest-api"
        ],
    )
    halted = tools_halted(db, account.id)
    discovered_keys = set()
    for server in mcp_servers:
        mcp_tools = tools_by_server.get(str(server.id), [])

        for mcp_tool in mcp_tools:
            # Exposed name: '<tool_prefix>_<tool>' on a prefixed server. Tool
            # configuration publishes this spelling alongside its upstream identity.
            exposed_name = exposed_tool_name(server.tool_prefix, mcp_tool.name)
            mcp_key = (exposed_name, "mcp", str(server.id))
            discovered_keys.add(mcp_key)
            config = config_map.get(mcp_key)
            config_id = str(config.id) if config else None
            justification_mode = config.justification_mode if config else None
            if justification_mode is not None and not isinstance(
                justification_mode, str
            ):
                justification_mode = None
            hints = (
                mcp_tool.annotations if isinstance(mcp_tool.annotations, dict) else {}
            )
            read_only = hints.get("readOnlyHint")
            destructive = hints.get("destructiveHint")
            description = mcp_tool.description or ""
            profile = inspection_profile_name(
                server.url,
                mcp_tool.name,
                mcp_tool.input_schema,
                getattr(config, "custom_config", None),
            )
            tools.append(
                {
                    "name": exposed_name,
                    "upstream_name": mcp_tool.name,
                    "gateway_block": rest_restriction(
                        methods.get(server.id), mcp_tool.name
                    ),
                    "description": description,
                    "source": "mcp",
                    "source_id": str(server.id),
                    "source_name": server.name,
                    "schema": mcp_tool.input_schema,
                    "read_only_hint": read_only
                    if isinstance(read_only, bool)
                    else None,
                    "destructive_hint": destructive
                    if isinstance(destructive, bool)
                    else None,
                    "code_inspection": profile in {"cloudflare", "fetch"},
                    "inspection_profile": profile,
                    "free_form_code": takes_free_form_code(
                        mcp_tool.name,
                        mcp_tool.input_schema,
                        (getattr(config, "custom_config", None) or {}).get(
                            "sql_inspection"
                        ),
                    ),
                    "is_enabled": config.is_enabled if config else True,
                    "requires_tracker": False,
                    "required_tracker_types": [],
                    "is_supported": True,
                    "unsupported_reason": None,
                    "approval_workflow_id": str(config.approval_workflow_id)
                    if config and config.approval_workflow_id
                    else None,
                    "config_id": config_id,
                    "has_approval_condition": condition_map.get(config_id, False)
                    if config_id
                    else False,
                    "access_rules": rules_by_config.get(config_id, [])
                    if config_id
                    else [],
                    "justification_mode": justification_mode,
                    "enabled_for_agents": agent_scoped_enables.get(mcp_key, []),
                    "shadowed": bool(mcp_tool.shadowed),
                    "warnings": mcp_warnings.get(str(mcp_tool.id), []),
                    "schema_tokens_estimate": estimate_tool_schema_tokens(
                        name=exposed_name,
                        description=description,
                        schema=mcp_tool.input_schema,
                        justification_mode=justification_mode,
                    ),
                }
            )

    # Keep configured rules editable when a successful rescan retires a tool.
    servers_by_id = {str(server.id): server for server in mcp_servers}
    for config in tool_configs:
        server = servers_by_id.get(str(config.mcp_server_id))
        key = (config.tool_name, config.tool_source, str(config.mcp_server_id))
        if config.tool_source != "mcp" or server is None or key in discovered_keys:
            continue
        config_id = str(config.id)
        rules = rules_by_config.get(config_id, [])
        if not rules and not config.approval_workflow_id:
            continue
        agent_name = (
            config.managed_agent.display_name if config.managed_agent_id else None
        )
        reason = "Rule for a tool that no longer exists"
        if agent_name:
            reason += f" · {agent_name}"
        tools.append(
            {
                "name": config.tool_name,
                "upstream_name": config.upstream_name,
                "source": "mcp",
                "source_id": str(server.id),
                "source_name": server.name,
                "description": reason,
                "missing_tool": True,
                "managed_agent_name": agent_name,
                "is_enabled": config.is_enabled,
                "is_supported": False,
                "unsupported_reason": reason,
                "warnings": [reason],
                "schema": {},
                "requires_tracker": False,
                "required_tracker_types": [],
                "approval_workflow_id": str(config.approval_workflow_id)
                if config.approval_workflow_id
                else None,
                "config_id": config_id,
                "access_rules": rules,
                "has_approval_condition": condition_map.get(config_id, False),
                "justification_mode": config.justification_mode,
                "schema_tokens_estimate": 0,
                "enabled_for_agents": agent_scoped_enables.get(key, []),
            }
        )

    builtin_and_mcp_count = len(tools)

    for native_tool in NATIVE_TOOLS:
        native_key = (native_tool["name"], "agent", None)
        config = config_map.get(native_key)
        tools.append(
            _native_tool_row(
                name=native_tool["name"],
                description=native_tool["description"],
                adapters=native_tool["adapters"],
                parameters=native_tool["parameters"],
                config=config,
                rules_by_config=rules_by_config,
                condition_map=condition_map,
                agent_scoped_enables=agent_scoped_enables,
            )
        )

    for (tool_name, tool_source, mcp_server_id), config in config_map.items():
        if tool_source != "agent" or mcp_server_id is not None:
            continue
        if tool_name in NATIVE_TOOL_NAMES:
            continue
        seen_parameters: Dict[str, Any] = {}
        if isinstance(getattr(config, "tool_schema", None), dict):
            properties = config.tool_schema.get("properties")
            if isinstance(properties, dict):
                seen_parameters = properties
        tools.append(
            _native_tool_row(
                name=tool_name,
                description=config.tool_description or "",
                adapters=[],
                parameters=seen_parameters,
                config=config,
                rules_by_config=rules_by_config,
                condition_map=condition_map,
                agent_scoped_enables=agent_scoped_enables,
            )
        )

    if halted:
        for item in tools:
            item["gateway_block"] = "Emergency stop blocks tool calls."
    native_count = len(tools) - builtin_and_mcp_count
    logger.info(
        f"Returning {len(tools)} tools for account {account.id} "
        f"({len(BUILTIN_TOOLS)} builtin, "
        f"{builtin_and_mcp_count - len(BUILTIN_TOOLS)} external, "
        f"{native_count} native)"
    )

    if current_user is None:
        return tools
    overrides = console_rules.caller_rules(db, current_user, account)
    shared_ids = {
        str(server.id)
        for server in mcp_servers
        if has_shared_servers and str(server.account_id) != str(account.id)
    }
    for item in tools:
        item["caller_rules"] = (
            []
            if item.get("shadowed")
            or item.get("missing_tool")
            or item.get("source_id") in shared_ids
            else overrides.get((item["source"], item["name"]), [])
        )
    return tools


def _can_use_config(db: Session, config: models.ToolConfiguration, user: User) -> bool:
    """Apply private server visibility even for a direct configuration ID."""
    server_id = config.mcp_server_id
    if not server_id:
        return True
    server = crud_mcp_server.get(db, id=server_id, account_id=str(user.account_id))
    return server is not None and can_use(server, user)


def _validate_tool_references(
    db: Session,
    *,
    current_user: User,
    approval_workflow_id: UUID | str | None = None,
    mcp_server_id: UUID | str | None = None,
) -> None:
    """Require each supplied tool reference to belong to the caller's account."""
    for reference_id, crud, detail in (
        (approval_workflow_id, crud_approval_workflow, "Approval route not found"),
        (mcp_server_id, crud_mcp_server, "MCP server not found"),
    ):
        if reference_id is None:
            continue
        try:
            parsed_id = UUID(str(reference_id))
        except ValueError:
            raise HTTPException(status_code=404, detail=detail) from None
        reference = crud.get(db, id=parsed_id, account_id=str(current_user.account_id))
        if not reference or (
            crud is crud_mcp_server and not can_use(reference, current_user)
        ):
            raise HTTPException(status_code=404, detail=detail)


@router.post("/tool-configurations", status_code=status.HTTP_201_CREATED)
@require_permission("manage_tools")
async def create_tool_configuration(
    config_data: ToolConfigurationCreate,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ToolConfigurationResponse:
    """Create a tool configuration or return the existing one for its scope.

    Args:
        config_data: Tool configuration data.
        account: Current user's account.
        current_user: The authenticated user.
        db: Database session.

    Returns:
        The configuration for the requested tool and scope.

    Raises:
        HTTPException: If a reference is invalid or creation fails.
    """
    await run_db_off_loop(lambda: _ensure_rule_write(db, current_user))
    if (
        config_data.tool_source == "builtin"
        and config_data.tool_name in MANAGEMENT_NAMES
        and not await run_db_off_loop(lambda: tool_sets.can_manage(db, current_user))
    ):
        raise HTTPException(403, "Account administrator required for management tools")
    _validate_tool_references(
        db,
        current_user=current_user,
        approval_workflow_id=config_data.approval_workflow_id,
        mcp_server_id=config_data.mcp_server_id,
    )
    # An agent-scoped configuration must reference an agent of this account.
    if config_data.managed_agent_id:
        agent = crud_managed_agent.get_for_account(
            db,
            account_id=str(current_user.account_id),
            agent_id=str(config_data.managed_agent_id),
        )
        if not agent:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Managed agent not found or access denied",
            )

    scope = {
        "account_id": str(account.id),
        "tool_name": config_data.tool_name,
        "tool_source": config_data.tool_source,
        "mcp_server_id": config_data.mcp_server_id,
        "managed_agent_id": config_data.managed_agent_id,
        **(
            {"upstream_name": config_data.upstream_name}
            if config_data.upstream_name
            else {}
        ),
    }
    existing_config = crud_tool_configuration.get_for_scope(db, **scope)
    if existing_config:
        return ToolConfigurationResponse.model_validate(existing_config)

    try:
        # Override account_id from authenticated user for security
        safe_config = config_data.model_copy(
            update={
                "account_id": str(account.id),
                "is_enabled": config_data.is_enabled
                if config_data.is_enabled is not None
                else True,
            }
        )

        new_config = crud_tool_configuration.create(db, config_in=safe_config)

        logger.info(
            f"Created tool configuration for {config_data.tool_name} "
            f"(user: {account.id})"
        )

        return ToolConfigurationResponse.model_validate(new_config)

    except IntegrityError as e:
        db.rollback()
        logger.info(
            f"Tool configuration for {config_data.tool_name} already exists, fetching existing config"
        )

        existing_config = crud_tool_configuration.get_for_scope(db, **scope)

        if existing_config:
            # Configuration already exists - return it (idempotent behavior)
            # This handles race conditions where multiple requests try to create the same config
            logger.info(
                f"Returning existing tool configuration for {config_data.tool_name} "
                f"(idempotent behavior for race condition)"
            )
            return ToolConfigurationResponse.model_validate(existing_config)

        # If we still can't find it, something went wrong
        logger.error(f"IntegrityError but config not found for {config_data.tool_name}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error creating tool configuration: {str(e)}",
        )
    except Exception as e:
        db.rollback()
        logger.error(f"Error creating tool configuration: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error creating tool configuration: {str(e)}",
        )


@router.get(
    "/tool-configurations/{config_id}", response_model=ToolConfigurationResponse
)
@require_permission("view_tools")
def get_tool_configuration(
    config_id: UUID,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ToolConfigurationResponse:
    """Get a specific tool configuration.

    Args:
        config_id: Tool configuration ID
        account: Current user's account (from dependency)
        db: Database session

    Returns:
        Tool configuration details

    Raises:
        HTTPException: If configuration not found or access denied
    """
    config = crud_tool_configuration.get(
        db, id=str(config_id), account_id=str(account.id)
    )

    if not config or not _can_use_config(db, config, current_user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tool configuration not found or access denied",
        )

    return ToolConfigurationResponse.model_validate(config)


@router.put(
    "/tool-configurations/{config_id}", response_model=ToolConfigurationResponse
)
@require_permission("manage_tools")
async def update_tool_configuration(
    config_id: UUID,
    config_update: ToolConfigurationUpdate,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ToolConfigurationResponse:
    """Update an existing tool configuration.

    Args:
        config_id: Tool configuration ID
        config_update: Updated configuration data
        account: Current user's account (from dependency)
        db: Database session

    Returns:
        Updated tool configuration

    Raises:
        HTTPException: If configuration not found or update fails
    """
    await run_db_off_loop(lambda: _ensure_rule_write(db, current_user))
    config = crud_tool_configuration.get(
        db, id=str(config_id), account_id=str(account.id)
    )

    if not config or not _can_use_config(db, config, current_user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tool configuration not found or access denied",
        )

    if (
        config.tool_source == "builtin"
        and config.tool_name in MANAGEMENT_NAMES
        and not await run_db_off_loop(lambda: tool_sets.can_manage(db, current_user))
    ):
        raise HTTPException(403, "Account administrator required for management tools")
    _validate_tool_references(
        db,
        current_user=current_user,
        approval_workflow_id=config_update.approval_workflow_id,
    )

    for field in ("tool_name", "tool_source", "mcp_server_id", "http_endpoint_id"):
        if field in config_update.model_fields_set and str(
            getattr(config_update, field)
        ) != str(getattr(config, field)):
            raise HTTPException(422, "A tool configuration cannot change its identity")

    try:
        old_enabled = config.is_enabled
        updated_config = crud_tool_configuration.update(
            db, db_obj=config, config_in=config_update
        )

        # Determine if this was an enable/disable toggle or a general update
        update_fields = config_update.model_dump(exclude_unset=True, mode="json")
        if "is_enabled" in update_fields and update_fields["is_enabled"] != old_enabled:
            action = "enabled" if updated_config.is_enabled else "disabled"
        else:
            action = "updated"

        log_config_change(
            db,
            user=current_user,
            config_type="tool_configuration",
            action=action,
            new_value={
                "id": str(config_id),
                "tool_name": config.tool_name,
                **update_fields,
            },
        )

        logger.info(f"Updated tool configuration {config_id} for user {account.id}")

        return ToolConfigurationResponse.model_validate(updated_config)

    except Exception as e:
        db.rollback()
        logger.error(
            f"Error updating tool configuration {config_id}: {type(e).__name__}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error updating tool configuration: {str(e)}",
        )


@router.put(
    "/tool-configurations/{config_id}/condition",
    response_model=ToolConfigurationResponse,
)
@require_permission("manage_tools")
async def update_tool_approval_condition(
    config_id: UUID,
    condition_data: Dict[str, Any],
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ToolConfigurationResponse:
    """Update or create approval condition for a tool configuration.

    This endpoint uses the new ToolAccessRule model (replaced ToolApprovalCondition).
    For backward compatibility, it manages a single 'require_approval' rule per tool.

    Args:
        config_id: Tool configuration ID
        condition_data: Condition data with 'approval_condition' field
        account: Current user's account
        db: Database session

    Returns:
        Updated tool configuration

    Raises:
        HTTPException: If configuration not found or update fails
    """
    await run_db_off_loop(lambda: _ensure_rule_write(db, current_user))
    config = crud_tool_configuration.get(
        db, id=str(config_id), account_id=str(account.id)
    )

    if not config or not _can_use_config(db, config, current_user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tool configuration not found or access denied",
        )

    approval_condition_expr = condition_data.get("approval_condition")

    try:
        # Get existing access rule (first one with require_approval action)
        existing_rule = crud_tool_access_rule.get_first_by_config(
            db,
            config_id=str(config_id),
            account_id=str(account.id),
            action="require_approval",
        )

        if approval_condition_expr:
            # Create or update access rule
            if existing_rule:
                # Update existing rule
                crud_tool_access_rule.update(
                    db,
                    db_obj=existing_rule,
                    obj_in={
                        "condition_expression": approval_condition_expr,
                        "is_enabled": True,
                    },
                )
                logger.info(f"Updated access rule for tool config {config_id}")
            else:
                # Create new access rule
                crud_tool_access_rule.create(
                    db,
                    obj_in={
                        "tool_configuration_id": str(config_id),
                        "account_id": str(account.id),
                        "condition_type": "cel",
                        "condition_expression": approval_condition_expr,
                        "action": "require_approval",
                        "priority": 0,
                        "is_enabled": True,
                    },
                )
                logger.info(f"Created access rule for tool config {config_id}")
        else:
            # Delete rule if expression is empty
            if existing_rule:
                crud_tool_access_rule.remove(
                    db,
                    id=str(existing_rule.id),
                    account_id=str(account.id),
                )
                logger.info(f"Deleted access rule for tool config {config_id}")

        db.refresh(config)
        return ToolConfigurationResponse.model_validate(config)

    except Exception as e:
        db.rollback()
        logger.error(
            f"Error updating approval condition for {config_id}: {type(e).__name__}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error updating approval condition: {str(e)}",
        )


@router.delete("/tool-configurations/{config_id}", status_code=status.HTTP_200_OK)
@require_permission("manage_tools")
async def delete_tool_configuration(
    config_id: UUID,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Dict[str, str]:
    """Delete a tool configuration.

    Args:
        config_id: Tool configuration ID
        account: Current user's account (from dependency)
        db: Database session

    Returns:
        Success message

    Raises:
        HTTPException: If configuration not found or deletion fails
    """
    await run_db_off_loop(lambda: _ensure_rule_write(db, current_user))
    config = crud_tool_configuration.get(
        db, id=str(config_id), account_id=str(account.id)
    )

    if not config or not _can_use_config(db, config, current_user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tool configuration not found or access denied",
        )

    try:
        crud_tool_configuration.remove(
            db, id=str(config_id), account_id=str(account.id)
        )

        logger.info(f"Deleted tool configuration {config_id} for user {account.id}")

        return {"message": "Tool configuration deleted successfully"}

    except Exception as e:
        db.rollback()
        logger.error(
            f"Error deleting tool configuration {config_id}: {type(e).__name__}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error deleting tool configuration: {str(e)}",
        )


# Approval workflow endpoints


#: Slack incoming webhook URLs. The test message only ever goes to Slack.
SLACK_WEBHOOK_PATH_PREFIXES = ("/services/", "/workflows/", "/triggers/")
SLACK_WEBHOOK_ORIGIN = "https://hooks.slack.com"
_SLACK_PATH_RE = re.compile(r"^/(services|workflows|triggers)/[A-Za-z0-9_/-]{1,200}$")


def _slack_webhook_path(url: str) -> str:
    """The path of a Slack webhook URL; raises ValueError for anything else."""
    path = urlparse(url.strip()).path
    if not _SLACK_PATH_RE.fullmatch(path):
        raise ValueError("not a Slack webhook path")
    return path


class SlackTestRequest(BaseModel):
    """An incoming webhook URL to send one test message to."""

    webhook_url: str = Field(..., max_length=2048)


class SavedSlackTestRequest(RouteFields):
    """Test the existing destination without disclosing its credential."""

    workflow_id: UUID


def _slack_test_target(
    payload: SlackTestRequest | SavedSlackTestRequest,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SlackTestRequest:
    """Resolve the saved destination only for a manager in the same account."""
    from preloop.services.event_webhooks.approval_shim import resolve_webhook_target

    if isinstance(payload, SlackTestRequest):
        return payload
    ensure_permission_in_oss(db, current_user, "manage_approval_routes")
    workflow = crud_approval_workflow.get(
        db, id=payload.workflow_id, account_id=str(current_user.account_id)
    )
    if workflow is None:
        raise HTTPException(404, "Approval route not found")
    target = resolve_webhook_target(workflow)
    if not target or target[0] != "slack":
        raise HTTPException(422, "This route has no active Slack webhook")
    return SlackTestRequest(webhook_url=target[1])


class SlackTestResponse(BaseModel):
    """Whether Slack accepted the test message."""

    ok: bool
    message: str


def _is_slack_webhook_url(url: str) -> bool:
    """True for ``https://hooks.slack.com/services/...`` and Slack's siblings."""
    try:
        parsed = urlparse(url.strip())
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and parsed.hostname == "hooks.slack.com"
        and port in (None, 443)
        and not parsed.username
        and parsed.path.startswith(SLACK_WEBHOOK_PATH_PREFIXES)
        and not parsed.query
        and bool(_SLACK_PATH_RE.fullmatch(parsed.path))
    )


@router.post(
    "/approval-routes/slack-test",
    response_model=SlackTestResponse,
    tags=["Approval routes"],
    operation_id="send_slack_test_message_api_v1_approval_routes_slack_test_post",
)
@router.post(
    "/approval-workflows/slack-test", response_model=SlackTestResponse, deprecated=True
)
@require_permission("manage_approval_routes")
def send_slack_test_message(
    request: SlackTestRequest = Depends(_slack_test_target),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SlackTestResponse:
    """Post one test message to a Slack incoming webhook.

    Only Slack's own webhook host is accepted, so this cannot be pointed at
    another address. Redirects are not followed.

    Args:
        request: The webhook URL from the approval route form.
        current_user: The signed-in user.
        db: Database session for the permission check.

    Returns:
        Whether Slack accepted the message, in words for the form.
    """
    if not _is_slack_webhook_url(request.webhook_url):
        return SlackTestResponse(
            ok=False,
            message=(
                "That is not a Slack incoming webhook URL. It starts with "
                "https://hooks.slack.com/services/."
            ),
        )
    payload = {
        "text": (
            "Preloop test message. Approval requests from this route will "
            "appear in this channel with a Review button."
        )
    }
    try:
        with httpx.Client(timeout=5.0, follow_redirects=False) as client:
            # Rebuilt from the fixed host so only the validated path comes
            # from the request.
            response = client.post(
                SLACK_WEBHOOK_ORIGIN + _slack_webhook_path(request.webhook_url),
                json=payload,
            )
    except httpx.HTTPError:
        return SlackTestResponse(
            ok=False, message="Slack could not be reached. Try again."
        )
    if response.status_code == 200:
        return SlackTestResponse(
            ok=True, message="Sent. Check the channel you picked in Slack."
        )
    reason = response.text.strip()
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", reason):
        reason = ""
    return SlackTestResponse(
        ok=False,
        message=(
            f"Slack did not accept it ({response.status_code}"
            f"{': ' + reason if reason else ''}). Copy the URL again from "
            "your Slack app's Incoming Webhooks page."
        ),
    )


@router.get(
    "/approval-routes",
    response_model=List[ApprovalWorkflowResponse],
    tags=["Approval routes"],
    operation_id="list_approval_routes_api_v1_approval_routes_get",
)
@router.get(
    "/approval-workflows",
    response_model=List[ApprovalWorkflowResponse],
    deprecated=True,
)
@require_permission("view_approvals")
def list_approval_workflows(
    response: Response,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    include_generated: bool = Query(
        True,
        description=(
            "Pass false to leave out the routes Preloop made for one owner "
            "question each, which nothing uses since."
        ),
    ),
) -> List[ApprovalWorkflowResponse]:
    """List all approval routes for the current user's account.

    The endpoint returns every approval route without pagination, and marks the
    ones Preloop made to ask an owner one question as ``generated``. The
    ``X-Total-Count`` header carries how many it returns.

    Args:
        response: Receives the ``X-Total-Count`` header.
        account: Current user's account (from dependency)
        current_user: Authenticated user.
        db: Database session
        include_generated: False leaves out the generated routes.

    Returns:
        List of approval routes
    """
    policies = crud_approval_workflow.get_multi_by_account(
        db,
        account_id=str(account.id),
        limit=None,
        include_generated=include_generated,
    )
    response.headers["X-Total-Count"] = str(len(policies))

    logger.info(f"Returning {len(policies)} approval workflows for user {account.id}")

    made = (
        console_rules.store.generated_routes(db, account.id)
        if include_generated
        else set()
    )
    result = [ApprovalWorkflowResponse.model_validate(p) for p in policies]
    from preloop.models.crud.approval_workflow import expired_by_route

    counts = expired_by_route(db, account.id) if result else {}
    for route in result:
        route.expired_unanswered_30d = counts.get(route.id, 0)
        route.generated = route.id in made
    return result


WEBHOOK_SECRET_KEY = "webhook_secret"


def _restore_route_credentials(data: dict[str, Any], workflow: Any = None) -> None:
    """Resolve omitted or masked credentials against the route being edited."""
    from preloop.models.schemas.route_credentials import (
        merge_approval_config,
        merge_channel_configs,
    )

    for key, merge in (
        ("approval_config", merge_approval_config),
        ("channel_configs", merge_channel_configs),
    ):
        if key in data:
            try:
                data[key] = merge(data[key], getattr(workflow, key, None))
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc


def _refuse_internal_webhook(data: dict[str, Any], workflow: Any = None) -> None:
    """Say at once that a route's new webhook address cannot be reached.

    The delivery worker checks every address again when it connects.
    """
    from types import SimpleNamespace

    from preloop.services.event_webhooks.approval_shim import config_webhook_url
    from preloop.services.event_webhooks.targets import (
        INTERNAL_TARGET_MESSAGE,
        is_internal_target,
    )

    fields = ("approval_type", "approval_config", "channel_configs")
    url = config_webhook_url(
        SimpleNamespace(
            **{key: data.get(key, getattr(workflow, key, None)) for key in fields}
        )
    )
    if url and url != config_webhook_url(workflow) and is_internal_target(url):
        raise HTTPException(400, INTERNAL_TARGET_MESSAGE)


def _response_with_new_webhook_secret(db: Session, workflow: Any) -> Any:
    """Build the workflow response, generating and showing a secret once.

    When the workflow now has a webhook but no signing secret, one is
    generated, stored and returned in ``webhook_secret``. Later reads only
    carry ``webhook_secret_hint``.
    """
    from preloop.services.event_webhooks.approval_shim import ensure_webhook_secret

    secret = ensure_webhook_secret(workflow)
    if not secret:
        return ApprovalWorkflowResponse.model_validate(workflow)
    db.add(workflow)
    db.flush()
    # Build the response before committing, so a serialization failure rolls
    # the secret back with everything else instead of persisting a secret the
    # caller never saw.
    response = ApprovalWorkflowResponse.model_validate(workflow)
    response.webhook_secret = secret
    db.commit()
    return response


def _empty_human_approver_default(
    *,
    approval_mode: str | None,
    approval_type: str | None,
    approver_user_ids: Optional[List[UUID]],
    approver_team_ids: Optional[List[UUID]],
    actor_id: UUID,
) -> Optional[List[UUID]]:
    """Default empty human routing to the actor.

    ``approval_type`` is the notification mechanism (default slack). Human vs
    AI is ``approval_mode``: the runtime routes every value except ``ai_driven``
    to human approval, including legacy/unknown values. Keep the same rule here.
    Also retain ``manual``/``standard`` mechanism compatibility for callers that
    conflate the fields.
    """
    if approver_user_ids or approver_team_ids:
        return None
    if approval_mode != "ai_driven" or approval_type in {"standard", "manual"}:
        return [actor_id]
    return None


def _require_active_new_approvers(
    db: Session,
    account_id: UUID,
    approver_user_ids: Optional[List[UUID]],
    existing: Optional[List[UUID]] = None,
) -> None:
    """Refuse adding an approver who is not an active member of the account.

    Approvers already on the workflow are left alone so an unrelated edit
    does not fail because one of them was deactivated later.

    Args:
        db: Database session.
        account_id: Account that owns the workflow.
        approver_user_ids: Requested approvers.
        existing: Approvers currently on the workflow.

    Raises:
        HTTPException: 400 when a newly added approver is not an active
            member of this account.
    """
    from preloop.models.crud import crud_user

    current = {str(user_id) for user_id in existing or []}
    for user_id in approver_user_ids or []:
        if str(user_id) in current:
            continue
        user = crud_user.get(db, id=user_id)
        if user is None or user.account_id != account_id or not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Approval recipients must belong to this account",
            )


@router.post(
    "/approval-routes",
    status_code=status.HTTP_201_CREATED,
    tags=["Approval routes"],
    operation_id="create_approval_route_api_v1_approval_routes_post",
)
@router.post(
    "/approval-workflows", status_code=status.HTTP_201_CREATED, deprecated=True
)
@require_permission("manage_approval_routes")
async def create_approval_workflow(
    workflow_data: ApprovalWorkflowCreate,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ApprovalWorkflowResponse:
    """Create a reusable approval route.

    Args:
        workflow_data: Approval route data
        account: Current user's account (from dependency)
        db: Database session

    Returns:
        Created approval route

    Raises:
        HTTPException: If a route with the same name already exists or creation fails
    """
    from starlette.concurrency import run_in_threadpool
    from preloop.services.configuration_gating import (
        authorize_team_approval_configuration,
    )

    from preloop.utils.permissions import ensure_permission_in_oss

    await run_in_threadpool(
        ensure_permission_in_oss, db, current_user, "manage_approval_routes"
    )
    default_approvers = _empty_human_approver_default(
        approval_mode=workflow_data.approval_mode,
        approval_type=workflow_data.approval_type,
        approver_user_ids=workflow_data.approver_user_ids,
        approver_team_ids=workflow_data.approver_team_ids,
        actor_id=current_user.id,
    )
    if default_approvers is not None:
        workflow_data = workflow_data.model_copy(
            update={"approver_user_ids": default_approvers}
        )
    await run_in_threadpool(
        _require_active_new_approvers,
        db,
        account.id,
        workflow_data.approver_user_ids,
    )
    await run_in_threadpool(
        authorize_team_approval_configuration,
        db,
        str(account.id),
        workflow_data.model_dump(),
    )
    try:
        await run_in_threadpool(
            crud_approval_workflow.validate_configuration_references,
            db,
            account_id=str(account.id),
            data=workflow_data.model_dump(),
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    from preloop.services.approval_window import validate_timeout_decision

    try:
        validate_timeout_decision(workflow_data.model_dump(), account=account)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    _restore_route_credentials(workflow_data.model_dump(exclude_unset=True))
    await run_in_threadpool(_refuse_internal_webhook, workflow_data.model_dump())
    # Check if workflow with same name already exists
    existing_workflow = crud_approval_workflow.get_by_name(
        db, account_id=str(account.id), name=workflow_data.name
    )

    if existing_workflow:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Approval route with name '{workflow_data.name}' already exists",
        )

    try:
        # Use CRUD layer for proper default workflow handling
        new_workflow = crud_approval_workflow.create(
            db, obj_in=workflow_data, account_id=str(account.id)
        )

        log_config_change(
            db,
            user=current_user,
            config_type="approval_workflow",
            action="created",
            new_value={
                "id": str(new_workflow.id),
                "name": new_workflow.name,
                "timeout_seconds": new_workflow.timeout_seconds,
                "timeout_decision": new_workflow.timeout_decision,
                "close_on_decline": new_workflow.close_on_decline,
                "question_defaults_on_timeout": (
                    new_workflow.question_defaults_on_timeout
                ),
            },
        )

        logger.info(
            f"Created approval workflow '{workflow_data.name}' (user: {account.id}, is_default: {new_workflow.is_default})"
        )

        return _response_with_new_webhook_secret(db, new_workflow)

    except Exception as e:
        db.rollback()
        logger.error(f"Error creating approval workflow: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error creating approval route",
        )


@router.get(
    "/approval-routes/{workflow_id}",
    response_model=ApprovalWorkflowResponse,
    tags=["Approval routes"],
    operation_id="get_approval_route_api_v1_approval_routes__route_id__get",
)
@router.get(
    "/approval-workflows/{workflow_id}",
    response_model=ApprovalWorkflowResponse,
    deprecated=True,
)
@require_permission("view_approvals")
def get_approval_workflow(
    workflow_id: UUID,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ApprovalWorkflowResponse:
    """Get an approval route by ID.

    Args:
        workflow_id: Approval route ID
        account: Current user's account (from dependency)
        db: Database session

    Returns:
        Approval route details

    Raises:
        HTTPException: If the route is not found or access denied
    """
    workflow = crud_approval_workflow.get(
        db, id=workflow_id, account_id=str(account.id)
    )

    if not workflow:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Approval route not found or access denied",
        )

    route = ApprovalWorkflowResponse.model_validate(workflow)
    from preloop.models.crud.approval_workflow import expired_by_route

    route.expired_unanswered_30d = expired_by_route(db, account.id).get(route.id, 0)
    route.generated = route.id in console_rules.store.generated_routes(db, account.id)
    return route


@router.put(
    "/approval-routes/{workflow_id}",
    response_model=ApprovalWorkflowResponse,
    tags=["Approval routes"],
    operation_id="update_approval_route_api_v1_approval_routes__route_id__put",
)
@router.put(
    "/approval-workflows/{workflow_id}",
    response_model=ApprovalWorkflowResponse,
    deprecated=True,
)
@require_permission("manage_approval_routes")
async def update_approval_workflow(
    workflow_id: UUID,
    workflow_update: ApprovalWorkflowUpdate,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ApprovalWorkflowResponse:
    """Update an approval route.

    Args:
        workflow_id: Approval route ID
        workflow_update: Updated route data
        account: Current user's account (from dependency)
        db: Database session

    Returns:
        Updated approval route

    Raises:
        HTTPException: If the route is not found or update fails
    """
    workflow = crud_approval_workflow.get(
        db, id=workflow_id, account_id=str(account.id)
    )

    if not workflow:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Approval route not found or access denied",
        )

    # Update fields
    try:
        workflow_update.validate_window(workflow.timeout_seconds)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    update_data = workflow_update.model_dump(exclude_unset=True)
    from starlette.concurrency import run_in_threadpool
    from preloop.utils.permissions import ensure_permission_in_oss

    await run_in_threadpool(
        ensure_permission_in_oss, db, current_user, "manage_approval_routes"
    )
    default_approvers = _empty_human_approver_default(
        approval_mode=update_data.get("approval_mode", workflow.approval_mode),
        approval_type=update_data.get("approval_type", workflow.approval_type),
        approver_user_ids=update_data.get(
            "approver_user_ids", workflow.approver_user_ids
        ),
        approver_team_ids=update_data.get(
            "approver_team_ids", workflow.approver_team_ids
        ),
        actor_id=current_user.id,
    )
    if default_approvers is not None:
        update_data["approver_user_ids"] = default_approvers
    if "approver_user_ids" in update_data:
        await run_in_threadpool(
            _require_active_new_approvers,
            db,
            account.id,
            update_data["approver_user_ids"],
            workflow.approver_user_ids,
        )
    try:
        await run_in_threadpool(
            crud_approval_workflow.validate_configuration_references,
            db,
            account_id=str(account.id),
            data=update_data,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    from preloop.services.configuration_gating import (
        authorize_team_approval_configuration,
    )

    await run_in_threadpool(
        authorize_team_approval_configuration,
        db,
        str(account.id),
        update_data,
        workflow,
    )

    try:
        # Check if name is being updated and if it conflicts
        if "name" in update_data and update_data["name"] != workflow.name:
            existing_workflow = crud_approval_workflow.get_by_name(
                db, account_id=str(account.id), name=update_data["name"]
            )
            if existing_workflow and existing_workflow.id != workflow_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Approval route with name '{update_data['name']}' already exists",
                )

        _restore_route_credentials(update_data, workflow)
        await run_in_threadpool(_refuse_internal_webhook, update_data, workflow)

        # A client that round-trips approval_config never sees the stored
        # signing secret (reads hide it), so carry it over rather than wipe it.
        if isinstance(update_data.get("approval_config"), dict):
            stored = (workflow.approval_config or {}).get(WEBHOOK_SECRET_KEY)
            if stored and not update_data["approval_config"].get(WEBHOOK_SECRET_KEY):
                update_data["approval_config"] = {
                    **update_data["approval_config"],
                    WEBHOOK_SECRET_KEY: stored,
                }

        from preloop.services.approval_window import (
            PROTECTED_TIMEOUT_TOOLS,
            validate_timeout_decision,
        )

        try:
            sensitive_binding = update_data.get(
                "timeout_decision", workflow.timeout_decision
            ) == "approve" and crud_approval_workflow.has_protected_tool_binding(
                db,
                workflow_id=workflow_id,
                account_id=str(account.id),
                protected_tools=PROTECTED_TIMEOUT_TOOLS,
            )
            validate_timeout_decision(
                update_data,
                previous=workflow,
                account=account,
                sensitive_binding=sensitive_binding,
            )
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        old_value = {
            "id": str(workflow_id),
            "name": workflow.name,
            "timeout_seconds": workflow.timeout_seconds,
            "timeout_decision": workflow.timeout_decision,
            "close_on_decline": workflow.close_on_decline,
            "question_defaults_on_timeout": (workflow.question_defaults_on_timeout),
        }
        # Use CRUD layer for proper default workflow handling
        updated_workflow = crud_approval_workflow.update(
            db, db_obj=workflow, obj_in=update_data
        )

        log_config_change(
            db,
            user=current_user,
            config_type="approval_workflow",
            action="updated",
            old_value=old_value,
            new_value={
                "id": str(workflow_id),
                "name": updated_workflow.name,
                "timeout_seconds": updated_workflow.timeout_seconds,
                "timeout_decision": updated_workflow.timeout_decision,
                "close_on_decline": updated_workflow.close_on_decline,
                "question_defaults_on_timeout": (
                    updated_workflow.question_defaults_on_timeout
                ),
            },
        )

        logger.info(
            f"Updated approval workflow {workflow_id} for user {account.id} (is_default: {updated_workflow.is_default})"
        )

        return _response_with_new_webhook_secret(db, updated_workflow)

    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.error(
            f"Error updating approval workflow {workflow_id}: {type(e).__name__}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error updating approval route",
        )


@router.post(
    "/approval-routes/{workflow_id}/webhook-secret/rotate",
    response_model=ApprovalWorkflowResponse,
    tags=["Approval routes"],
    operation_id="rotate_approval_route_webhook_secret_api_v1_approval_routes__route_id__webhook_secret_rotate_post",
)
@router.post(
    "/approval-workflows/{workflow_id}/webhook-secret/rotate",
    response_model=ApprovalWorkflowResponse,
    deprecated=True,
)
@require_permission("manage_approval_routes")
def rotate_approval_workflow_webhook_secret(
    workflow_id: UUID,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ApprovalWorkflowResponse:
    """Replace the route's webhook signing secret and return it once.

    Deliveries are signed with the new secret from the next one on. Use this
    to obtain a secret for a route created by policy apply, or one whose
    secret was not kept.

    Sync handler on purpose: FastAPI runs it in the threadpool, so the sync
    session never blocks the event loop.

    Raises:
        HTTPException: 404 if the route is not found, 400 if it has no
            webhook configured.
    """
    from preloop.services.event_webhooks.approval_shim import (
        resolve_webhook_target,
        rotate_webhook_secret,
        sync_shim_endpoint,
    )
    from preloop.utils.permissions import ensure_permission_in_oss

    ensure_permission_in_oss(db, current_user, "manage_approval_routes")
    workflow = crud_approval_workflow.get(
        db, id=workflow_id, account_id=str(account.id)
    )
    if not workflow:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Approval route not found or access denied",
        )
    if resolve_webhook_target(workflow) is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Approval route has no webhook configured",
        )

    secret = rotate_webhook_secret(workflow)
    db.add(workflow)
    sync_shim_endpoint(db, workflow)
    db.commit()
    db.refresh(workflow)
    log_config_change(
        db,
        user=current_user,
        config_type="approval_workflow",
        action="webhook_secret_rotated",
        new_value={"id": str(workflow.id), "name": workflow.name},
    )
    response = ApprovalWorkflowResponse.model_validate(workflow)
    response.webhook_secret = secret
    return response


@router.delete(
    "/approval-routes/{workflow_id}",
    status_code=status.HTTP_200_OK,
    tags=["Approval routes"],
    operation_id="delete_approval_route_api_v1_approval_routes__route_id__delete",
)
@router.delete(
    "/approval-workflows/{workflow_id}", status_code=status.HTTP_200_OK, deprecated=True
)
@require_permission("manage_approval_routes")
async def delete_approval_workflow(
    workflow_id: UUID,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Dict[str, str]:
    """Delete an approval route.

    Note: This will set approval_route_id to NULL for any tool configurations
    using this route (due to ondelete="SET NULL").

    Args:
        workflow_id: Approval route ID
        account: Current user's account (from dependency)
        db: Database session

    Returns:
        Success message

    Raises:
        HTTPException: If the route is not found or deletion fails
    """
    from starlette.concurrency import run_in_threadpool
    from preloop.utils.permissions import ensure_permission_in_oss

    await run_in_threadpool(
        ensure_permission_in_oss, db, current_user, "manage_approval_routes"
    )

    workflow = crud_approval_workflow.get(
        db, id=workflow_id, account_id=str(account.id)
    )

    if not workflow:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Approval route not found or access denied",
        )

    try:
        # Count how many tool configurations use this workflow
        tool_count = crud_tool_configuration.count_by_workflow(
            db, workflow_id=str(workflow_id)
        )

        # Use CRUD layer for proper default workflow handling
        deleted_workflow = crud_approval_workflow.remove(
            db, id=workflow_id, account_id=str(account.id)
        )

        if not deleted_workflow:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Approval route not found or already deleted",
            )

        log_config_change(
            db,
            user=current_user,
            config_type="approval_workflow",
            action="deleted",
            old_value={"id": str(workflow_id), "name": workflow.name},
        )

        logger.info(
            f"Deleted approval workflow {workflow_id} (was used by {tool_count} tools) "
            f"for user {account.id}"
        )

        return {
            "message": f"Approval route deleted successfully. {tool_count} tool(s) were using this route."
        }

    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.error(
            f"Error deleting approval workflow {workflow_id}: {type(e).__name__}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error deleting approval route: {str(e)}",
        )


# Tool Access Rule endpoints (replaces Tool Approval Condition endpoints)


@router.get(
    "/tool-configurations/{config_id}/approval-condition",
    response_model=ToolApprovalConditionResponse,
)
@require_permission("view_tools")
def get_tool_approval_condition(
    config_id: UUID,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ToolApprovalConditionResponse:
    """Get the access rule (approval condition) for a tool configuration.

    This endpoint uses the new ToolAccessRule model (replaced ToolApprovalCondition).
    For backward compatibility, it returns the first 'require_approval' rule.

    Args:
        config_id: Tool configuration ID
        account: Current user's account (from dependency)
        db: Database session

    Returns:
        Tool access rule as approval condition response

    Raises:
        HTTPException: If tool configuration not found or no rules found
    """
    # Verify tool configuration exists and belongs to account
    config = crud_tool_configuration.get(
        db, id=str(config_id), account_id=str(account.id)
    )

    if not config or not _can_use_config(db, config, current_user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tool configuration not found or access denied",
        )

    # Get first access rule (for backward compatibility)
    rule = crud_tool_access_rule.get_first_by_config(
        db, config_id=str(config_id), account_id=str(account.id)
    )

    if not rule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No access rule found for this tool configuration",
        )

    # Map ToolAccessRule to ToolApprovalConditionResponse format
    return ToolApprovalConditionResponse(
        id=rule.id,
        account_id=rule.account_id,
        tool_configuration_id=rule.tool_configuration_id,
        name=rule.description,  # Map description -> name
        description=rule.description,
        is_enabled=rule.is_enabled,
        condition_type=rule.condition_type,
        condition_expression=rule.condition_expression,
        condition_config=None,
        created_at=rule.created_at,
        updated_at=rule.updated_at,
    )


@router.put(
    "/tool-configurations/{config_id}/approval-condition",
    response_model=ToolApprovalConditionResponse,
)
@require_permission("manage_tools")
async def create_or_update_tool_approval_condition(
    config_id: UUID,
    condition_in: ToolApprovalConditionCreate,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ToolApprovalConditionResponse:
    """Create or update the access rule for a tool configuration.

    This endpoint uses the new ToolAccessRule model (replaced ToolApprovalCondition).
    For backward compatibility, it manages a single 'require_approval' rule per tool.

    Args:
        config_id: Tool configuration ID
        condition_in: Condition data
        account: Current user's account (from dependency)
        db: Database session

    Returns:
        Created or updated access rule as approval condition response

    Raises:
        HTTPException: If tool configuration not found or creation fails
    """
    await run_db_off_loop(lambda: _ensure_rule_write(db, current_user))
    # Verify tool configuration exists and belongs to account
    config = crud_tool_configuration.get(
        db, id=str(config_id), account_id=str(account.id)
    )

    if not config or not _can_use_config(db, config, current_user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tool configuration not found or access denied",
        )

    # Validate CEL expression if provided (proprietary feature)
    if condition_in.condition_expression:
        try:
            # Test with empty args to check syntax
            evaluate_cel_expression(condition_in.condition_expression, {})
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid CEL expression: {str(e)}",
            )

    try:
        # Get existing rule or create new one
        existing_rule = crud_tool_access_rule.get_first_by_config(
            db, config_id=str(config_id), account_id=str(account.id)
        )

        if existing_rule:
            # Update existing rule
            rule = crud_tool_access_rule.update(
                db,
                db_obj=existing_rule,
                obj_in={
                    "description": condition_in.description or condition_in.name,
                    "is_enabled": condition_in.is_enabled,
                    "condition_type": condition_in.condition_type or "cel",
                    "condition_expression": condition_in.condition_expression,
                },
            )
        else:
            # Create new rule
            rule = crud_tool_access_rule.create(
                db,
                obj_in={
                    "tool_configuration_id": str(config_id),
                    "account_id": str(account.id),
                    "description": condition_in.description or condition_in.name,
                    "is_enabled": condition_in.is_enabled,
                    "condition_type": condition_in.condition_type or "cel",
                    "condition_expression": condition_in.condition_expression,
                    "action": "require_approval",
                    "priority": 0,
                },
            )

        logger.info(
            f"Created/updated access rule for tool config {config_id} "
            f"(account: {account.id})"
        )

        # Return in ToolApprovalConditionResponse format
        return ToolApprovalConditionResponse(
            id=rule.id,
            account_id=rule.account_id,
            tool_configuration_id=rule.tool_configuration_id,
            name=rule.description,
            description=rule.description,
            is_enabled=rule.is_enabled,
            condition_type=rule.condition_type,
            condition_expression=rule.condition_expression,
            condition_config=None,
            created_at=rule.created_at,
            updated_at=rule.updated_at,
        )

    except Exception as e:
        db.rollback()
        logger.error(
            f"Error creating/updating approval condition for tool config {config_id}: {type(e).__name__}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error creating/updating approval condition: {str(e)}",
        )


@router.delete(
    "/tool-configurations/{config_id}/approval-condition",
    status_code=status.HTTP_200_OK,
)
@require_permission("manage_tools")
async def delete_tool_approval_condition(
    config_id: UUID,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Dict[str, str]:
    """Delete the access rules for a tool configuration.

    This endpoint uses the new ToolAccessRule model (replaced ToolApprovalCondition).
    It deletes all access rules for the specified tool configuration.

    Args:
        config_id: Tool configuration ID
        account: Current user's account (from dependency)
        db: Database session

    Returns:
        Success message

    Raises:
        HTTPException: If tool configuration not found or no rules found
    """
    await run_db_off_loop(lambda: _ensure_rule_write(db, current_user))
    # Verify tool configuration exists and belongs to account
    config = crud_tool_configuration.get(
        db, id=str(config_id), account_id=str(account.id)
    )

    if not config or not _can_use_config(db, config, current_user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tool configuration not found or access denied",
        )

    # Check if any rules exist
    rules = crud_tool_access_rule.get_multi_by_config(
        db, config_id=str(config_id), account_id=str(account.id)
    )

    if not rules:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No access rules found for this tool configuration",
        )

    try:
        # Delete all access rules for this tool configuration
        deleted_count = crud_tool_access_rule.remove_by_config(
            db, config_id=str(config_id), account_id=str(account.id)
        )

        logger.info(
            f"Deleted {deleted_count} access rules for tool config {config_id} "
            f"(account: {account.id})"
        )

        return {"message": "Access rules deleted successfully"}

    except Exception as e:
        db.rollback()
        logger.error(
            f"Error deleting approval condition for tool config {config_id}: {type(e).__name__}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error deleting approval condition: {str(e)}",
        )


@router.post(
    "/tool-configurations/{config_id}/approval-condition/test",
    response_model=ConditionTestResponse,
)
@require_permission("manage_tools")
async def test_approval_condition(
    config_id: UUID,
    test_request: ConditionTestRequest,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ConditionTestResponse:
    """Test a CEL expression against sample arguments.

    This endpoint allows testing approval conditions before saving them.
    It's a proprietary feature for validating CEL expressions.

    Args:
        config_id: Tool configuration ID
        test_request: Test request with expression and sample args
        account: Current user's account (from dependency)
        db: Database session

    Returns:
        Test result with match status and evaluation context

    Raises:
        HTTPException: If tool configuration not found or evaluation fails
    """
    # Verify tool configuration exists and belongs to account
    config = crud_tool_configuration.get(
        db, id=str(config_id), account_id=str(account.id)
    )

    if not config or not _can_use_config(db, config, current_user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tool configuration not found or access denied",
        )

    try:
        # Evaluate CEL expression
        matches = evaluate_cel_expression(
            test_request.expression, test_request.sample_args
        )

        return ConditionTestResponse(
            matches=matches,
            error=None,
            evaluation_context={
                "expression": test_request.expression,
                "sample_args": test_request.sample_args,
                "result": matches,
            },
        )

    except Exception as e:
        logger.warning(
            f"CEL expression evaluation failed for tool config {config_id}: {type(e).__name__}"
        )

        return ConditionTestResponse(
            matches=False,
            error=str(e),
            evaluation_context={
                "expression": test_request.expression,
                "sample_args": test_request.sample_args,
            },
        )


# ============================================================================
# Access Rule CRUD Endpoints
# ============================================================================


class AccessRuleCreate(RouteFields):
    """Schema for creating an access rule."""

    action: str = Field(..., description="Action: 'allow', 'deny', 'require_approval'")
    condition_expression: Optional[str] = Field(
        None, description="CEL or simple expression"
    )
    condition_type: str = Field("cel", description="Type: 'simple' or 'cel'")
    priority: int | None = Field(
        0,
        description="Evaluation order (lower = first). Null appends under the configuration lock.",
    )
    before_rule_action: Literal["allow", "deny", "require_approval"] = Field(
        "require_approval", description="Expected action of the rule to insert before."
    )
    before_approval_rule_id: Optional[UUID] = Field(
        None, description="Insert immediately before this tool's active approval rule."
    )
    description: Optional[str] = Field(
        None, description="Description or denial message"
    )
    is_enabled: bool = Field(True, description="Whether the rule is active")
    approval_behavior: Literal["every_call", "attended_only"] | None = None
    approval_workflow_id: Optional[str] = Field(
        None, description="Approval route ID (for 'require_approval' action)"
    )


class AccessRuleUpdate(RouteFields):
    """Schema for updating an access rule."""

    action: Optional[str] = None
    condition_expression: Optional[str] = None
    condition_type: Optional[str] = None
    priority: Optional[int] = None
    description: Optional[str] = None
    is_enabled: Optional[bool] = None
    approval_behavior: Literal["every_call", "attended_only"] | None = None
    approval_workflow_id: Optional[str] = None


class DuplicateAccessRuleDetail(BaseModel):
    """Human-readable conflict with the ID of the matching active rule."""

    code: Literal["duplicate_access_rule"]
    message: str
    rule_id: UUID


class AccessRuleConflict(BaseModel):
    """Duplicate rule details, or a message if the insertion position changed."""

    detail: DuplicateAccessRuleDetail | str


class AccessRuleResponse(RouteFields):
    """Schema for access rule response."""

    id: str
    account_id: str
    tool_configuration_id: str | None
    caller: dict[str, str] | None = None
    action: str
    condition_expression: Optional[str]
    condition_type: str
    priority: int
    description: Optional[str]
    is_enabled: bool
    approval_behavior: Literal["every_call", "attended_only"] | None = None
    approval_workflow_id: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


@router.get(
    "/tool-configurations/{config_id}/access-rules",
    response_model=List[AccessRuleResponse],
)
@require_permission("view_tools")
def list_access_rules(
    config_id: UUID,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> List[AccessRuleResponse]:
    """List all access rules for a tool configuration."""
    config = crud_tool_configuration.get(
        db, id=str(config_id), account_id=str(account.id)
    )
    if not config or not _can_use_config(db, config, current_user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tool configuration not found",
        )

    rules = crud_tool_access_rule.get_multi_by_config(
        db, config_id=str(config_id), account_id=str(account.id)
    )

    scoped = console_rules.caller_rules(db, current_user, account).get(
        (config.tool_source, config.tool_name), []
    )
    return [
        AccessRuleResponse(
            account_id=str(account.id), tool_configuration_id=str(config_id), **row
        )
        for row in scoped
    ] + [
        AccessRuleResponse(
            id=str(r.id),
            account_id=str(r.account_id),
            tool_configuration_id=str(r.tool_configuration_id),
            action=r.action,
            condition_expression=r.condition_expression,
            condition_type=r.condition_type,
            priority=r.priority,
            description=r.description,
            is_enabled=r.is_enabled,
            approval_behavior=r.approval_behavior,
            approval_workflow_id=str(r.approval_workflow_id)
            if r.approval_workflow_id
            else None,
        )
        for r in rules
    ]


class AccessRuleOrder(BaseModel):
    """The order the viewer saw, and the proposed permutation."""

    previous: list[UUID]
    ordered: list[UUID]


@router.put("/tool-configurations/{config_id}/access-rules/order", status_code=204)
@require_permission("manage_tools")
def reorder_access_rules(
    config_id: UUID,
    order: AccessRuleOrder,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> None:
    """Reorder a tool's access rules together or report a stale ladder."""
    _ensure_rule_write(db, current_user)
    config = crud_tool_configuration.get(
        db, id=str(config_id), account_id=str(account.id), for_update=True
    )
    if not config or not _can_use_config(db, config, current_user):
        raise HTTPException(status_code=404, detail="Tool configuration not found")
    try:
        crud_tool_access_rule.reorder(
            db,
            config_id=config_id,
            account_id=account.id,
            previous=order.previous,
            ordered=order.ordered,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    log_config_change(
        db,
        user=current_user,
        config_type="tool_rule",
        action="updated",
        new_value={
            "tool": config.tool_name,
            "ordered_rule_ids": list(map(str, order.ordered)),
        },
    )


def _reject_duplicate_access_rule(
    db: Session,
    *,
    config_id: str,
    tool_name: str,
    account_id: str,
    action: str,
    condition_expression: str | None,
    approval_workflow_id: str | UUID | None,
    exclude_rule_id: UUID | None = None,
) -> None:
    """Raise a conflict for a duplicate while holding the configuration lock."""
    existing_id = crud_tool_access_rule.find_active_duplicate(
        db,
        config_id=config_id,
        account_id=account_id,
        action=action,
        condition_expression=condition_expression,
        approval_workflow_id=approval_workflow_id,
        exclude_rule_id=exclude_rule_id,
    )
    if existing_id is not None:
        verb = {
            "deny": "deny",
            "allow": "allow",
            "require_approval": "require approval for",
        }[action]
        condition = (condition_expression or "").strip()
        calls = (
            f"calls when {condition}" if condition not in {"", "true"} else "every call"
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=DuplicateAccessRuleDetail(
                code="duplicate_access_rule",
                rule_id=existing_id,
                message=f"{tool_name} already has an active rule to {verb} {calls}.",
            ).model_dump(mode="json"),
        )


@router.post(
    "/tool-configurations/{config_id}/access-rules",
    response_model=AccessRuleResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {"model": AccessRuleConflict, "description": "Access rule conflict"}
    },
)
@require_permission("manage_tools")
async def create_access_rule(
    config_id: UUID,
    rule_in: AccessRuleCreate,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AccessRuleResponse:
    """Create a new access rule for a tool configuration."""
    await run_db_off_loop(lambda: _ensure_rule_write(db, current_user))
    # Serialize rule creation requests for the same configuration.
    config = crud_tool_configuration.get(
        db, id=str(config_id), account_id=str(account.id), for_update=True
    )
    if not config or not _can_use_config(db, config, current_user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tool configuration not found",
        )

    if rule_in.action not in ("allow", "deny", "require_approval"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Action must be 'allow', 'deny', or 'require_approval'",
        )

    _validate_tool_references(
        db,
        current_user=current_user,
        approval_workflow_id=rule_in.approval_workflow_id,
    )

    if rule_in.is_enabled:
        _reject_duplicate_access_rule(
            db,
            config_id=str(config_id),
            tool_name=config.tool_name,
            account_id=str(account.id),
            action=rule_in.action,
            condition_expression=rule_in.condition_expression,
            approval_workflow_id=rule_in.approval_workflow_id,
        )

    priority = rule_in.priority
    if rule_in.before_approval_rule_id is not None:
        try:
            priority = crud_tool_access_rule.reserve_before_approval_rule(
                db,
                config_id=str(config_id),
                account_id=str(account.id),
                before_id=str(rule_in.before_approval_rule_id),
                expected_action=rule_in.before_rule_action,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    elif priority is None:
        rules = crud_tool_access_rule.get_multi_by_config(
            db, config_id=str(config_id), account_id=str(account.id)
        )
        priority = max((rule.priority for rule in rules), default=-1) + 1

    try:
        rule = crud_tool_access_rule.create(
            db,
            obj_in={
                "tool_configuration_id": str(config_id),
                "account_id": str(account.id),
                "action": rule_in.action,
                "condition_expression": rule_in.condition_expression,
                "condition_type": _detect_condition_type(
                    rule_in.condition_expression or ""
                ),
                "priority": priority,
                "description": rule_in.description,
                "is_enabled": rule_in.is_enabled,
                "approval_behavior": rule_in.approval_behavior,
                "approval_workflow_id": rule_in.approval_workflow_id,
            },
        )

        log_config_change(
            db,
            user=current_user,
            config_type="tool_rule",
            action="created",
            new_value={
                "id": str(rule.id),
                "tool_name": config.tool_name,
                "action": rule.action,
                "condition": rule.condition_expression,
            },
        )

        logger.info(
            f"Created access rule {rule.id} for tool config {config_id} "
            f"(account: {account.id})"
        )

        return AccessRuleResponse(
            id=str(rule.id),
            account_id=str(rule.account_id),
            tool_configuration_id=str(rule.tool_configuration_id),
            action=rule.action,
            condition_expression=rule.condition_expression,
            condition_type=rule.condition_type,
            priority=rule.priority,
            description=rule.description,
            is_enabled=rule.is_enabled,
            approval_behavior=rule.approval_behavior,
            approval_workflow_id=str(rule.approval_workflow_id)
            if rule.approval_workflow_id
            else None,
        )
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to create access rule: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create access rule: {str(e)}",
        )


@router.put(
    "/access-rules/{rule_id}",
    response_model=AccessRuleResponse,
    responses={
        409: {"model": AccessRuleConflict, "description": "Access rule conflict"}
    },
)
@require_permission("manage_tools")
async def update_access_rule(
    rule_id: UUID,
    rule_in: AccessRuleUpdate,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AccessRuleResponse:
    """Update an access rule."""
    await run_db_off_loop(lambda: _ensure_rule_write(db, current_user))
    account_id = str(account.id)
    rule = crud_tool_access_rule.get(db, id=rule_id, account_id=account_id)
    if not rule:
        return AccessRuleResponse.model_validate(
            await run_db_off_loop(
                lambda: console_rules.change_caller_rule(
                    db, current_user, rule_id, rule_in.model_dump(exclude_unset=True)
                )
            )
        )
    config = (
        crud_tool_configuration.get(
            db,
            id=str(rule.tool_configuration_id),
            account_id=account_id,
            for_update=True,
        )
        if rule
        else None
    )
    if rule and config:
        # Refresh after taking the parent lock so concurrent edits cannot leave
        # stale rule fields in this session's identity map.
        rule = crud_tool_access_rule.get(
            db, id=rule_id, account_id=account_id, for_update=True
        )

    if not config or not rule or not _can_use_config(db, config, current_user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Access rule not found",
        )

    update_data = rule_in.model_dump(exclude_unset=True)
    if "action" in update_data and update_data["action"] not in (
        "allow",
        "deny",
        "require_approval",
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Action must be 'allow', 'deny', or 'require_approval'",
        )

    expression = update_data.get("condition_expression", rule.condition_expression)
    if expression != rule.condition_expression or (
        update_data.get("condition_type", rule.condition_type) != rule.condition_type
    ):
        update_data["condition_type"] = _detect_condition_type(expression or "")

    _validate_tool_references(
        db,
        current_user=current_user,
        approval_workflow_id=rule_in.approval_workflow_id,
    )

    if update_data.get("is_enabled", rule.is_enabled):
        _reject_duplicate_access_rule(
            db,
            config_id=str(rule.tool_configuration_id),
            tool_name=config.tool_name,
            account_id=account_id,
            action=update_data.get("action", rule.action),
            condition_expression=update_data.get(
                "condition_expression", rule.condition_expression
            ),
            approval_workflow_id=update_data.get(
                "approval_workflow_id", rule.approval_workflow_id
            ),
            exclude_rule_id=rule_id,
        )

    try:
        old_snapshot = {
            "id": str(rule.id),
            "action": rule.action,
            "condition": rule.condition_expression,
        }

        rule = crud_tool_access_rule.update(db, db_obj=rule, obj_in=update_data)

        log_config_change(
            db,
            user=current_user,
            config_type="tool_rule",
            action="updated",
            old_value=old_snapshot,
            new_value={
                "id": str(rule.id),
                "action": rule.action,
                "condition": rule.condition_expression,
            },
        )

        logger.info(f"Updated access rule {rule_id} (account: {account.id})")

        return AccessRuleResponse(
            id=str(rule.id),
            account_id=str(rule.account_id),
            tool_configuration_id=str(rule.tool_configuration_id),
            action=rule.action,
            condition_expression=rule.condition_expression,
            condition_type=rule.condition_type,
            priority=rule.priority,
            description=rule.description,
            is_enabled=rule.is_enabled,
            approval_behavior=rule.approval_behavior,
            approval_workflow_id=str(rule.approval_workflow_id)
            if rule.approval_workflow_id
            else None,
        )
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to update access rule: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update access rule: {str(e)}",
        )


@router.delete(
    "/access-rules/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
@require_permission("manage_tools")
async def delete_access_rule(
    rule_id: UUID,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> None:
    """Delete an access rule."""
    await run_db_off_loop(lambda: _ensure_rule_write(db, current_user))
    rule = crud_tool_access_rule.get(db, id=rule_id, account_id=str(account.id))

    if not rule:
        await run_db_off_loop(
            lambda: console_rules.change_caller_rule(db, current_user, rule_id, None)
        )
        return

    config = crud_tool_configuration.get(
        db, id=str(rule.tool_configuration_id), account_id=str(account.id)
    )
    if not config or not _can_use_config(db, config, current_user):
        raise HTTPException(404, "Access rule not found")

    try:
        rule_snapshot = {
            "id": str(rule.id),
            "action": rule.action,
            "condition": rule.condition_expression,
        }

        crud_tool_access_rule.remove(db, id=str(rule_id), account_id=str(account.id))

        log_config_change(
            db,
            user=current_user,
            config_type="tool_rule",
            action="deleted",
            old_value=rule_snapshot,
        )

        logger.info(f"Deleted access rule {rule_id} (account: {account.id})")
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to delete access rule: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete access rule: {str(e)}",
        )


router.include_router(console_rules.router)
router.include_router(console_rules.scoped_router)
