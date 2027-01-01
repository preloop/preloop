"""Dynamic FastMCP extension that provides per-user tool filtering.

This extends FastMCP to support dynamic tool lists based on authenticated user context
while keeping FastMCP's proven StreamableHTTP transport implementation.

Phase 1B: Added support for proxied tools from external MCP servers.
"""

import asyncio
from copy import deepcopy
from datetime import datetime
from dataclasses import dataclass, field as dataclass_field, replace
import hashlib
import inspect
import json
import keyword
import logging
import threading
import unicodedata
import uuid
from collections.abc import Hashable, Sequence
from contextvars import ContextVar
from typing import (
    TYPE_CHECKING,
    Any,
    Awaitable,
    Callable,
    Dict,
    Iterable,
    List,
    Optional,
    Union,
)

import httpx
import httpx2
import anyio
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException
from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.exceptions import ValidationError as FastMCPValidationError
from fastmcp.server.middleware.dereference import DereferenceRefsMiddleware
from fastmcp.server.middleware.middleware import (
    CallNext,
    Middleware,
    MiddlewareContext,
)
from fastmcp.server.providers.local_provider import LocalProvider
from fastmcp.tools import Tool
from fastmcp.tools import ToolResult
from mcp.server.context import ServerRequestContext
from mcp.shared.inbound import MCP_METHOD_HEADER, MCP_NAME_HEADER, decode_header_value
from mcp.types import (
    AudioContent,
    ContentBlock,
    DiscoverResult,
    EmbeddedResource,
    ImageContent,
    InitializeResult,
    ListToolsResult,
    PaginatedRequestParams,
    ResourceLink,
    TextContent,
    ToolAnnotations,
)
from mcp.types.version import MODERN_PROTOCOL_VERSIONS

from preloop.api.auth.key_scopes import mcp_scope_allowed
from preloop.schemas.management_tools import MANAGEMENT_NAMES
from preloop.services.mcp_catalogue import (
    CatalogueTool,
    ProxiedTool,
    as_catalogue_tool,
    catalogue_store,
    declares_param_headers,
)
from preloop.services import runner_mcp
from preloop.services import mcp_code_gateway
from preloop.services.mcp_code_catalog import CodeCatalog, CodeEntry
from preloop.services.mcp_code_outbound import current_write
from preloop.services.mcp_discovery import (
    CallTool,
    SearchTools,
    discovery_tools,
    search_tools,
)
from preloop.services.approval_outcome import (
    ApprovalOutcome,
    PendingApproval,
    mcp_approval_outcomes,
)
from preloop.services.audit.async_writer import outbox_enabled

from preloop.services.dynamic_mcp_server import (
    UserContext,
    has_tracker,
    get_tracker_types,
)
from preloop.services.member_connections import (
    SignInRequiredError,
    check_dispatch,
    select_connection,
    matches_approval,
    machine_recovery,
)
from preloop.services.mcp_client_pool import (
    get_mcp_client_pool,
    mcp_client_config_fingerprint,
)
from preloop.services.member_inventory import member_inventories
from preloop.models.schemas.grant_introspection import IntrospectionConfig
from preloop.services.grant_introspection import GrantResult, grant_introspector
from preloop.models import models
from preloop.models.crud import crud_account, crud_mcp_server, crud_tool_configuration
from preloop.models.crud.mcp_server import is_call_error
from preloop.services.mcp_tool_collisions import (
    is_valid_mcp_tool_name,
    upstream_tool_name as _upstream_tool_name,
)
from preloop.models.db.session import get_db_session as get_db
from preloop.api.endpoints.tools import BUILTIN_TOOLS, TOOL_NAME_ALIASES
from preloop.tools.builtin_defs import (
    WRITE_NOTE,
    BUILTIN_TOOL_ANNOTATIONS,
    BRIDGE_SCHEMAS,
    CODE_MODE,
)
from preloop.api.loop_safety import run_db_off_loop
from preloop.services import approval_edit
from preloop.services import kill_switch as kill_switch_service
from preloop.services.approval_intent import (
    justification_modes as resolve_justification_modes,
)
from preloop.services.tool_schema_tokens import apply_justification_to_schema
from preloop.services.subject_governance import (
    _tool_enabled_override_names,
    get_scoped_tool_rules,
    oauth_subject,
    tool_enabled_check,
)
from preloop.services.sensitive_data import placeholders
from preloop.services.sensitive_data import tool_policy as sensitive_tool_policy
from preloop.services.sensitive_data.storage import (
    StorageScope,
    apply_storage_redaction,
    attach_result_to_reference,
)
from preloop.services.sensitive_data.storage import (
    cached_config as apply_storage_redaction_config,
)
from preloop.utils.approval_origin import ASKING_TOOLS
from preloop.utils.redaction import redact_dict
from preloop.utils.reserved_arguments import argument_name_error

if TYPE_CHECKING:
    from preloop.services.management_tools import ManagementBridge

logger = logging.getLogger(__name__)


class _ToolRefusalFilter(logging.Filter):
    """Log a tool's client-error answer as a warning instead of an error.

    FastMCP reports every exception of a tool as an error, which opens an
    incident. A 4xx tells the caller what to correct and reaches it as the
    result of the call. A 5xx and any other exception stay errors.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Lower the level of a 4xx refusal and keep every record."""
        error = record.exc_info[1] if record.exc_info else None
        if (
            record.levelno == logging.ERROR
            and isinstance(error, HTTPException)
            and 400 <= error.status_code < 500
        ):
            record.levelno = logging.WARNING
            record.levelname = logging.getLevelName(logging.WARNING)
        return True


# The logger is shared by every server in the process, so it is set up once.
logging.getLogger("fastmcp.server.server").addFilter(_ToolRefusalFilter())

_CONTENT_BLOCKS: TypeAdapter[list[ContentBlock]] = TypeAdapter(list[ContentBlock])

# Invocation uses the same account/tool catalogue as discovery, but does not
# grant the caller discovery authority. Keep this internal lookup local to the
# current task and reset it before dispatching any tool implementation. The value
# is the called tool's exposed name (possibly empty), or None in a listing.
_invocation_catalogue: ContextVar[Optional[str]] = ContextVar(
    "invocation_catalogue", default=None
)

# The tool named by the ``tools/call`` whose headers the SDK is checking. It
# asks for a full ``tools/list`` first, but reads this one schema from it.
_header_check_name: ContextVar[Optional[str]] = ContextVar(
    "header_check_name", default=None
)

# Set while FastMCP looks for local app tools to name in a finished result.
_binding_app_tools: ContextVar[bool] = ContextVar("binding_app_tools", default=False)


def _header_check_target(ctx: ServerRequestContext[Any, Any]) -> Optional[str]:
    """Name the tool being called when the SDK lists tools to check its headers.

    The SDK compares ``Mcp-Method`` and ``Mcp-Name`` with the request body
    before it does this, and only on modern protocol versions. A client's own
    ``tools/list`` can therefore never carry ``tools/call`` here. Older versions
    do not compare them, so their headers mean nothing.

    Args:
        ctx: Context of a ``tools/list`` handler run.

    Returns:
        The called tool, or None for a listing a client asked for.
    """
    headers = getattr(ctx.request, "headers", None)
    if (
        headers is None
        or ctx.protocol_version not in MODERN_PROTOCOL_VERSIONS
        or headers.get(MCP_METHOD_HEADER) != "tools/call"
    ):
        return None
    return decode_header_value(headers.get(MCP_NAME_HEADER))


def with_builtin_annotations(tool: Tool) -> Tool:
    """Attach the declared MCP annotations to a builtin tool.

    Args:
        tool: A builtin tool as registered on the server.

    Returns:
        A copy carrying ``BUILTIN_TOOL_ANNOTATIONS[tool.name]`` (and its
        title), or the tool unchanged when it already has annotations or
        none are declared for its name.
    """
    declared = BUILTIN_TOOL_ANNOTATIONS.get(tool.name)
    if declared is None or tool.annotations is not None:
        return tool
    annotations = ToolAnnotations.model_validate(declared)
    return tool.model_copy(
        update={"annotations": annotations, "title": tool.title or annotations.title}
    )


def github_reviewer_tool(tool: Tool) -> Tool:
    """Offer the reviewer only the fields needed for its two PR writes."""
    schema = dict(tool.parameters)
    schema["properties"] = {
        key: value
        for key, value in schema["properties"].items()
        if key
        in {
            "project",
            "pull_request",
            "review_action",
            "review_body",
            "review_comments",
            "reviewed_commit",
            "description",
        }
    }
    schema["properties"]["review_action"] = {
        "type": "string",
        "enum": ["approve", "request_changes", "comment"],
    }
    schema["properties"]["description"] = {"type": "string", "minLength": 1}
    return tool.model_copy(
        update={
            "parameters": schema,
            "description": "Submit the final review with review_action, review_body and optional inline review_comments. "
            "When you approve, set reviewed_commit to the head_sha you reviewed. "
            "For a separate PR summary edit, send a changed description. Read first with get_pull_request. "
            "Preloop handles reactions. Never send a progress update or repeat a write.",
        }
    )


def _deprecated_alias_names() -> frozenset[str]:
    """Default-disabled builtin names that ``TOOL_NAME_ALIASES`` still exposes.

    The map is symmetric (``search`` ↔ ``search_issues``). Only the
    default-disabled side is hidden until a policy names it. Dropping the
    map entries in 0.18.0 removes this special case from the list and call
    filters without another edit at those sites.
    """
    default_enabled = {
        str(tool.get("name")): bool(tool.get("default_enabled", True))
        for tool in BUILTIN_TOOLS
    }
    return frozenset(
        name
        for name, alias in TOOL_NAME_ALIASES.items()
        if alias and alias != name and not default_enabled.get(name, True)
    )


# Derived once: the alias map and the builtin catalogue are import-time constants.
DEPRECATED_ALIAS_NAMES = _deprecated_alias_names()


def _rule_enables_deprecated_alias(rule: Any) -> bool:
    """True when a scoped rule should advertise a default-disabled alias.

    A rule that is switched off, or that denies the tool, names it without
    offering it. Calls stay gated by policy evaluation either way.
    """
    if not isinstance(rule, dict):
        return False
    if not rule.get("is_enabled", True):
        return False
    return rule.get("action") != "deny"


def _policy_enables_deprecated_alias(
    meta_data: Any,
    *,
    tool_name: str,
    subject_context: dict[str, Any],
) -> bool:
    """Whether a scoped policy should surface ``tool_name`` as an alias."""
    if tool_name not in DEPRECATED_ALIAS_NAMES:
        return False
    rules = get_scoped_tool_rules(
        meta_data, tool_name=tool_name, subject_context=subject_context
    )
    return any(_rule_enables_deprecated_alias(rule) for rule in rules)


def _tool_error_result(text: str) -> ToolResult:
    """Return an MCP error result so refusals survive output-schema checks."""
    return ToolResult(
        content=[TextContent(type="text", text=text)],
        is_error=True,
    )


def _tool_result_error_text(result: Any) -> Optional[str]:
    """Extract the first text block from an error ToolResult, if any."""
    if result is None or not getattr(result, "is_error", False):
        return None
    for block in getattr(result, "content", None) or []:
        text = getattr(block, "text", None)
        if text:
            return str(text)
    return None


def _hash_arguments(arguments: Optional[dict[str, Any]]) -> str:
    """Return a short sha256 of redacted arguments for loop-detection signatures.

    Only the first 16 hex characters are kept. The hash distinguishes same-shape
    calls (e.g. get_pr(123) vs get_pr(124)) without persisting argument values.
    """
    payload = json.dumps(redact_dict(arguments or {}), sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _reference_only_in_scope(
    account_id: Any,
    *,
    tool_name: str,
    server_name: Optional[str],
    managed_agent_id: Optional[str],
    config: Any = None,
) -> bool:
    """True when a reference-only rule covers this call (#1124).

    Fails toward privacy: when the account block cannot be read the call
    is treated as covered, so no unsalted argument hash is stored.
    """
    try:
        from preloop.services.sensitive_data import reference as reference_module
        from preloop.services.sensitive_data import storage as storage_module

        if config is None:
            if storage_module.has_cached_config(account_id):
                config = storage_module.cached_config(account_id)
            else:
                config = storage_module._load_config(account_id)
                storage_module.prime_cache(account_id, config)
        if config is None:
            return False
        return (
            reference_module.reference_rule_for(
                config,
                tool_name=tool_name,
                server_name=server_name,
                managed_agent_id=managed_agent_id,
            )
            is not None
        )
    except Exception:  # noqa: BLE001 - never store the hash on doubt
        return True


# A usage row is a timeline entry, not an audit log of contents: keep the
# per-key argument sizes bounded and never store the values themselves.
MAX_ARGUMENT_SUMMARY_KEYS = 50
MAX_ARGUMENT_KEY_LENGTH = 120
MAX_TOOL_CALL_SUMMARY_LENGTH = 500

# Outcome vocabulary for one governed tool call. ``succeeded`` is the current
# spelling; ``success`` is kept as a success for rows written before the
# outcome was split into succeeded/refused/failed.
TOOL_CALL_STATUS_SUCCEEDED = "succeeded"
TOOL_CALL_STATUS_REFUSED = "refused"
TOOL_CALL_STATUS_FAILED = "failed"


def _summarize_arguments(arguments: Optional[dict[str, Any]]) -> dict[str, int]:
    """Return a bounded ``{top-level key: byte size}`` map.

    The usage row must let an operator see that a call was oversized or
    malformed without retaining the payload, so only the names of the
    top-level keys and the serialized size of each value are recorded. The
    number of keys and the key length are capped; any overflow is folded into
    an ``"..."`` entry carrying the count of keys that were omitted.
    """
    if not arguments:
        return {}
    summary: dict[str, int] = {}
    items = list(arguments.items())
    for key, value in items[:MAX_ARGUMENT_SUMMARY_KEYS]:
        try:
            size = len(json.dumps(value, default=str))
        except (TypeError, ValueError):
            size = len(str(value))
        summary[str(key)[:MAX_ARGUMENT_KEY_LENGTH]] = size
    overflow = len(items) - MAX_ARGUMENT_SUMMARY_KEYS
    if overflow > 0:
        summary["..."] = overflow
    return summary


def _bounded_summary(text: Optional[str]) -> Optional[str]:
    """Keep a usage row's error/result string small enough for a timeline."""
    if not text:
        return None
    return str(text)[:MAX_TOOL_CALL_SUMMARY_LENGTH]


def _configs_visible_to_caller(
    configs: Iterable[Any], caller_managed_agent_id: Optional[str]
) -> List[Any]:
    """Order ToolConfiguration rows by scope for the calling agent.

    A row with ``managed_agent_id`` set applies only to that managed agent:
    rows scoped to a *different* agent are dropped entirely (they must not
    leak enablement, disablement, or justification requirements to other
    callers), and rows scoped to the calling agent are returned *after* the
    account-wide rows so that dict-style ``{tool_name: ...}`` builds let the
    agent-scoped value win.

    Args:
        configs: ToolConfiguration rows for the account.
        caller_managed_agent_id: The calling agent's id (from the API key's
            context), or None for callers without an agent identity.

    Returns:
        The visible rows, account-wide first, caller-scoped last.
    """
    caller = str(caller_managed_agent_id) if caller_managed_agent_id else None
    account_rows: List[Any] = []
    agent_rows: List[Any] = []
    for tc in configs:
        row_agent = getattr(tc, "managed_agent_id", None)
        if row_agent is None:
            account_rows.append(tc)
        elif caller is not None and str(row_agent) == caller:
            agent_rows.append(tc)
    return account_rows + agent_rows


# Context variable to pass policy evaluation results from _call_tool() to
# individual tool wrappers (which call require_approval()).
# When set, require_approval() should use this workflow_id instead of looking
# it up from the tool configuration.
_rule_workflow_id_var: ContextVar[Optional[str]] = ContextVar(
    "_rule_workflow_id_var", default=None
)

# Context variable carrying the matched-rule snapshot from _call_tool()'s
# policy evaluation through to require_approval(), which persists it on the
# approval request. Without this the approver sees the tool and the arguments
# but not WHICH rule demanded approval, so a boundary case is indistinguishable
# from a mid-band one. Set in the same places as _rule_workflow_id_var and
# cleared on every non-approval path so a stale rule can never be attributed
# to a later call.
_rule_context_var: ContextVar[Optional[dict]] = ContextVar(
    "_rule_context_var", default=None
)

# Context variable to pass a unique correlation_id from _call_tool() through
# to all audit-logging helpers (policy_evaluator, approval_helper, tool execution).
# Every audit log entry from the same tool invocation shares this ID so the
# frontend can group them into a single timeline entry.
_correlation_id_var: ContextVar[Optional[str]] = ContextVar(
    "_correlation_id_var", default=None
)

# Outcome stamped by a proxied wrapper denial (refused/failed) so call_tool's
# finally can persist the right status when FastMCP returns an error ToolResult.
_tool_outcome_var: ContextVar[Optional[str]] = ContextVar(
    "_tool_outcome_var", default=None
)

# The raw MCP content list an upstream server returned for a proxied call,
# captured by the wrapper before output filters and stringification. The
# outer call_tool finally reads it once to derive a browser_step from a
# Playwright MCP call (and its screenshot image) and then clears it. The
# value handed back to the agent is not affected.
_proxied_raw_result_var: ContextVar[Optional[Any]] = ContextVar(
    "_proxied_raw_result_var", default=None
)


def _wrapper_tool_error(text: str, *, status: str) -> ToolResult:
    """Return a tool error and stamp the outcome for the outer call_tool finally.

    Proxied wrappers used to return plain strings; FastMCP wraps those as a
    successful ToolResult, so the usage row was recorded as succeeded. Stamp
    the intended outcome here so the finally block can persist refused/failed.
    """
    if status == TOOL_CALL_STATUS_REFUSED and _is_pending_approval_payload(text):
        _tool_outcome_var.set(AUDIT_TOOL_CALL_PENDING_APPROVAL)
        return ToolResult(content=[TextContent(type="text", text=text)])
    _tool_outcome_var.set(status)
    return _tool_error_result(text)


# Audit ``tool_call`` statuses. ``executed`` means the upstream (or builtin)
# tool ran and reported success; the others record why it did not.
AUDIT_TOOL_CALL_EXECUTED = "executed"
AUDIT_TOOL_CALL_UPSTREAM_ERROR = "upstream_error"
AUDIT_TOOL_CALL_DECLINED = "declined"
AUDIT_TOOL_CALL_FAILED = "failed"
# Approval still open (async polling or parked): not forwarded, not declined.
AUDIT_TOOL_CALL_PENDING_APPROVAL = "pending_approval"
_PENDING_APPROVAL_PAYLOAD_STATUSES = frozenset({"pending_approval", "parked_for_human"})

# Wrapper outcome stamped when the upstream server answered with an error.
_WRAPPER_OUTCOME_UPSTREAM_ERROR = "upstream_error"
_AUDIT_REASON_MAX_CHARS = 200

# (error_code, short reason) for the audit row, stamped by the wrapper.
_tool_error_detail_var: ContextVar[Optional[tuple[Optional[str], Optional[str]]]] = (
    ContextVar("_tool_error_detail_var", default=None)
)


def _short_reason(text: Any) -> Optional[str]:
    if text is None:
        return None
    text = " ".join(str(text).split())
    if not text:
        return None
    if len(text) > _AUDIT_REASON_MAX_CHARS:
        return text[: _AUDIT_REASON_MAX_CHARS - 3] + "..."
    return text


def _upstream_error_detail(
    content: Any, structured: Optional[dict]
) -> tuple[str, Optional[str]]:
    """Derive an error code and a short reason from an upstream error result."""
    code: Optional[str] = None
    reason: Optional[str] = None
    if isinstance(structured, dict):
        nested = structured.get("error")
        source = nested if isinstance(nested, dict) else structured
        for key in ("code", "error_code", "error"):
            value = source.get(key)
            if isinstance(value, (str, int)) and not isinstance(value, bool):
                code = str(value)
                break
        for key in ("message", "error_description", "detail", "reason"):
            value = source.get(key)
            if isinstance(value, str) and value:
                reason = value
                break
    if reason is None:
        for block in content or []:
            text = getattr(block, "text", None)
            if text:
                reason = text
                break
    return (_short_reason(code) or "tool_error"), _short_reason(reason)


_TYPED_CONTENT_BLOCKS = (AudioContent, EmbeddedResource, ImageContent, ResourceLink)


def _has_typed_content(content: Any) -> bool:
    """True when a proxied result list holds an MCP non-text block (#1151).

    Only the known MCP block types count, so anything else keeps the
    historical text conversion.
    """
    return isinstance(content, list) and any(
        isinstance(item, _TYPED_CONTENT_BLOCKS) for item in content
    )


def _proxied_upstream_result(
    text: str, upstream: Any, content: list[Any] | None = None
) -> Any:
    """Return what the agent receives for a proxied upstream result.

    A plain text success keeps the historical string. When the upstream set
    ``isError`` or ``structuredContent`` both are forwarded unchanged, so a
    refusal reaches the agent as an error, and the outcome is stamped for the
    audit row. Non-text blocks (image, audio, resource links, embedded
    resources) in ``content`` are forwarded with their types intact (#1151).
    """
    is_error = getattr(upstream, "is_error", False) is True
    structured = getattr(upstream, "structured_content", None)
    if not isinstance(structured, dict):
        structured = None
    typed = _has_typed_content(content)
    if not is_error and structured is None and not typed:
        return text
    if is_error:
        _tool_outcome_var.set(_WRAPPER_OUTCOME_UPSTREAM_ERROR)
        _tool_error_detail_var.set(
            _upstream_error_detail(list(upstream or []), structured)
        )
    return ToolResult(
        content=list(content) if typed else [TextContent(type="text", text=text)],
        structured_content=structured,
        is_error=is_error,
    )


@dataclass(frozen=True)
class BuiltinApproval:
    """A tool-set decision valid only for the wrapper of this invocation."""

    account_id: str
    tool_name: str
    correlation_id: str
    request_id: str


_builtin_approval_var: ContextVar[BuiltinApproval | None] = ContextVar(
    "builtin_approval", default=None
)


def _declared_arguments(tools: Sequence[Tool], name: str) -> dict[str, Any]:
    """Properties of a tool's definition, as the caller sees it."""
    tool = next((tool for tool in tools if tool.name == name), None)
    properties = (getattr(tool, "parameters", None) or {}).get("properties")
    return properties if isinstance(properties, dict) else {}


def _with_approval_outcomes(
    result: ToolResult,
    outcomes: list[ApprovalOutcome | PendingApproval],
    *,
    output_schema: dict[str, Any] | None = None,
) -> ToolResult:
    """Attach approval records while retaining the original tool payload.

    A pending request adds no text block: its result already says so in text,
    and a client that reads that text as one JSON object must keep working.
    """
    if not outcomes:
        return result
    blocks = [
        TextContent(
            type="text", text="Preloop approval outcome:\n" + outcome.model_dump_json()
        )
        for outcome in outcomes
        if not isinstance(outcome, PendingApproval)
    ]
    decisions = [outcome.model_dump() for outcome in outcomes]
    structured = result.structured_content
    # Only FastMCP's open wrapper has room for a sibling field. Other
    # declared schemas can forbid extra properties or own the same key.
    if output_schema is None:
        # Undeclared upstream payloads can own any key, including approval_outcomes.
        if structured is not None:
            structured = {"tool_result": structured, "approval_outcomes": decisions}
    elif (
        output_schema.get("x-fastmcp-wrap-result") is True
        and output_schema.keys()
        <= {"type", "properties", "required", "x-fastmcp-wrap-result"}
        and set(output_schema.get("properties", {})) == {"result"}
    ):
        # A segment redaction removes structured content. Only use the
        # released text, never the pre-policy value, for a string result.
        if (
            structured is None
            and not result.is_error
            and output_schema["properties"]["result"] == {"type": "string"}
            and len(result.content) == 1
            and isinstance(result.content[0], TextContent)
        ):
            structured = {"result": result.content[0].text}
        if isinstance(structured, dict) and structured.keys() == {"result"}:
            structured = {**structured, "approval_outcomes": decisions}
    return result.model_copy(
        update={
            "content": [*result.content, *blocks],
            "structured_content": structured,
            "meta": {**(result.meta or {}), "preloop.dev/approval-outcomes": decisions},
        }
    )


def _resolve_proxied_tool_server(
    db: Any, account_id: str, tool_name: str, caller: UserContext | None = None
) -> Any:
    """Return the MCP server that serves ``tool_name`` for the account now.

    Proxied wrappers are registered once per ``account_<id>_<tool>`` on the
    process-wide server, so they must not carry a server id from the time
    they were created: a server deleted and recreated under the same name
    gets a new id. Resolving on every call reads the same rows as
    ``list_tools`` (own and shared active servers), so every pod routes to
    the current server.

    ``tool_name`` is the name agents see (``<tool_prefix>_<tool>`` when the
    server has a prefix). When several servers expose it, the first one
    wins (#1135): own servers before shared ones, then the oldest by
    ``created_at`` and ``id``. Newer servers' same-named tools are shadowed.
    If the owner's tool is disabled by configuration, the name is not
    served at all; it is not handed to a shadowed server.

    One indexed query for this tool name, not a full tool discovery, so it
    stays as cheap as the single-row lookup it replaces.
    """
    candidates = crud_mcp_server.get_active_visible_for_tool(
        db, account_id=account_id, tool_name=tool_name
    )
    candidates = [(s, on) for s, on in candidates if runner_mcp.can_use(s, caller)]
    if not candidates:
        return None
    owner, enabled = min(candidates, key=lambda pair: runner_mcp.private(pair[0]))
    return owner if enabled else None


def _shared_tool_ceiling(
    account_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    agent_id: str | None,
    *,
    is_proxied: bool = True,
) -> str:
    """Owner restrictions can tighten a consumer's policy, with consumer approvals."""
    from preloop.models.crud.resource_share import crud_resource_share, sharing_enabled
    from preloop.services.policy_evaluator import _evaluate_rule_candidates

    if not sharing_enabled():
        return "allow"
    db = next(get_db())
    try:
        candidates: list[list[Any]] = []
        approval = False
        server = (
            _resolve_proxied_tool_server(db, account_id, tool_name)
            if is_proxied
            else None
        )
        if server is not None and str(server.account_id) != str(account_id):
            enabled, mandatory, rules = crud_resource_share.owner_tool_rules(
                db,
                account_id=account_id,
                server=server,
                tool_name=tool_name,
            )
            if not enabled:
                return "deny"
            approval = mandatory
            candidates.append(rules)
        owner = (
            crud_resource_share.shared_agent_spend_owner(
                db, account_id=account_id, agent_id=agent_id
            )
            if agent_id
            else None
        )
        if owner and kill_switch_service.tools_halted(db, owner):
            return "deny"
        config = crud_resource_share.shared_agent_governance(
            db,
            account_id=account_id,
            agent_id=agent_id,
        )
        if (config.get("tool_enabled_overrides") or {}).get(tool_name) is False:
            return "deny"
        candidates.append((config.get("tool_rules") or {}).get(tool_name) or [])
        for rules in candidates:
            decision = _evaluate_rule_candidates(
                rules=rules,
                tool_name=tool_name,
                tool_args=arguments,
                context={
                    "tool_name": tool_name,
                    "args": arguments,
                    "account_id": account_id,
                    "managed_agent_id": agent_id,
                },
                account_id=uuid.UUID(account_id),
                user_id=None,
                execution_id=None,
                record=False,
            )
            if decision is not None:
                if decision.action == "deny":
                    return "deny"
                approval = approval or decision.action == "require_approval"
        return "require_approval" if approval else "allow"
    finally:
        db.close()


@dataclass(frozen=True)
class GrantDispatchSnapshot:
    """One resolved owner and copied configuration for this invocation only."""

    account_id: str
    tool_name: str
    server_name: str
    upstream_name: str
    client_config: dict[str, Any]
    registry_revision: Optional[str] = None
    grant_revision: Optional[str] = None
    identity: dict[str, str] = dataclass_field(
        default_factory=lambda: {"mode": "shared"}
    )
    connection_version: int | None = None
    read_only_arguments: dict[str, Any] | None = None
    #: An earlier call failed at the server. The next answer clears that.
    failing: bool = False
    restoration: placeholders.Restoration | None = None
    restore_schema: dict[str, Any] | None = None


def _check_placeholders(
    arguments: dict[str, Any],
    caller: UserContext | None,
    config: Any,
    snapshot: GrantDispatchSnapshot | None,
    schema: dict[str, Any] | None,
) -> tuple[dict[str, Any], placeholders.Restoration | None]:
    """Only proxied tools with a known server and schema can receive originals."""
    from preloop.services.approval_helper import _last_approval_meta_var

    meta = _last_approval_meta_var.get(None) or {}
    approved = _approved_id_var.get(None) or placeholders.approved_code_review.get()
    if (
        not approved
        and snapshot
        and snapshot.restoration
        and meta.get("status") == "approved"
    ):
        approved = meta.get("request_id")
    return placeholders.resolve(
        arguments,
        approval=approved,
        caller=caller,
        config=config,
        server=snapshot.server_name if snapshot else "",
        tool=snapshot.tool_name if snapshot else "",
        schema=schema or {},
        rest=bool(snapshot and snapshot.client_config.get("transport") == "rest-api"),
    )


_grant_dispatch_var: ContextVar[Optional[GrantDispatchSnapshot]] = ContextVar(
    "_grant_dispatch_var", default=None
)


_approved_identity: ContextVar[dict[str, str] | None] = ContextVar(
    "_approved_identity", default=None
)

_approved_mcp_route: ContextVar[tuple[str, str | None] | None] = ContextVar(
    "_approved_mcp_route", default=None
)

_grant_binding_var: ContextVar[Optional[dict[str, Any]]] = ContextVar(
    "_grant_binding_var", default=None
)


async def _evaluate_snapshot_grant(
    snapshot: GrantDispatchSnapshot,
    *,
    force: bool = False,
) -> Optional[GrantResult]:
    """Check grant state for the token on the copied dispatch configuration."""
    auth = snapshot.client_config["auth_config"]
    revision = snapshot.grant_revision
    if revision and snapshot.identity.get("authorization_id"):
        revision = f"{revision}:{snapshot.identity['authorization_id']}"
    if not isinstance(auth, dict) or auth.get("introspection") is None:
        return None
    if snapshot.client_config["auth_type"] == "oauth":
        from preloop.services.upstream_mcp_oauth import UpstreamMCPOAuthService

        current = await UpstreamMCPOAuthService().credentials(
            uuid.UUID(snapshot.client_config["server_id"]),
            **(
                {"connection_id": uuid.UUID(snapshot.identity["connection_id"])}
                if "connection_id" in snapshot.identity
                else {}
            ),
        )
        auth = current.config
        if revision and type(getattr(current, "version", None)) is int:
            revision = f"{revision}:oauth:{current.version}"
        snapshot.client_config["auth_config"] = auth
    config = IntrospectionConfig.model_validate(auth["introspection"])
    auth_type = snapshot.client_config["auth_type"]
    if auth_type == "api_key" and snapshot.identity.get("credential_kind") == "key":
        token = auth.get("api_key")
    elif auth_type in {"bearer", "oauth"}:
        token = auth.get("token" if auth_type == "bearer" else "access_token")
    else:
        raise ValueError("introspection requires bearer or OAuth authentication")
    result = await grant_introspector.evaluate(
        token if isinstance(token, str) else None,
        config,
        server_id=snapshot.client_config["server_id"],
        **({"force": True} if force else {}),
    )

    if revision:
        return GrantResult(
            {
                **result.binding,
                "server_id": snapshot.client_config["server_id"],
                "server_revision": revision,
            },
            result.deny_reason,
        )
    return result


class _JustificationError(Exception):
    """The call lacks a required reason or its requirement could not be verified."""


def _check_proxy_justification(
    db: Session,
    caller: UserContext,
    tool_name: str,
    server: models.MCPServer,
) -> None:
    """Check the resolved route before contacting the upstream.

    Args:
        db: Session used to select the dispatch owner.
        caller: Authenticated caller and tool sets.
        tool_name: Exposed tool name.
        server: Exact owner selected for this invocation.

    Raises:
        _JustificationError: A reason is required or policy lookup failed.
    """
    try:
        configs = crud_tool_configuration.get_multi_by_account(
            db, account_id=str(caller.account_id), limit=None
        )
        visible = _configs_visible_to_caller(
            configs, getattr(caller, "managed_agent_id", None)
        )
        account = crud_account.get(db, id=caller.account_id)
        upstream = _upstream_tool_name(getattr(server, "tool_prefix", None), tool_name)
        modes = resolve_justification_modes(
            db,
            caller,
            getattr(account, "meta_data", {}) or {},
            visible,
            (),
            [(tool_name, server.id, upstream, server.name)],
        )
    except Exception as error:
        logger.error(
            "Cannot verify justification for '%s': %s", tool_name, type(error).__name__
        )
        raise _JustificationError(
            f"Error: Unable to verify justification requirements "
            f"for tool '{tool_name}'. Please try again."
        ) from error
    if modes.get((False, tool_name)) == "required":
        raise _JustificationError(_missing_justification_message(tool_name))


def _missing_justification_message(name: str) -> str:
    """Show the agent the exact argument needed to retry."""
    return (
        f"Justification required: retry '{name}' with a non-empty "
        "string in the tool arguments, for example "
        '{"justification": "Explain why this action is needed"}.'
    )


async def _prepare_grant_dispatch(
    account_id: str,
    tool_name: str,
    *,
    introspect: bool = True,
    caller: UserContext | None = None,
    check_justification: bool = False,
) -> tuple[Optional[GrantDispatchSnapshot], Optional[GrantResult]]:
    """Resolve through CRUD, release the DB, then introspect the forwarded token."""

    def load() -> Optional[GrantDispatchSnapshot]:
        db = next(get_db())
        try:
            server = _resolve_proxied_tool_server(db, account_id, tool_name, caller)
            if server is None or not runner_mcp.can_use(server, caller):
                return None
            if runner_mcp.private(server):
                from preloop.models.crud.server_access import dispatch_allowed

                if not dispatch_allowed(db, server, caller):
                    return None
            identity = {
                "mode": "shared",
                "source": "shared",
                "owner_kind": "server",
                "owner_id": str(server.id),
            }
            version = None
            per_member = getattr(server, "connection_mode", "shared") == "per_member"
            if per_member:
                auth, identity, version = select_connection(db, server, caller)
            if check_justification and caller is not None:
                _check_proxy_justification(db, caller, tool_name, server)
            local = {}
            if server.transport == "runner":
                machine = runner_mcp.target(db, server, caller)
                local["runner_target"] = machine
                identity["runner_session"] = machine.approval_session
            if not per_member:
                auth = deepcopy(server.auth_config)
            auth_type = server.auth_type
            if identity.get("credential_kind") == "key":
                auth_type = "api_key" if "api_key" in auth else "bearer"
            return GrantDispatchSnapshot(
                identity=identity,
                connection_version=version,
                account_id=account_id,
                tool_name=tool_name,
                server_name=server.name,
                failing=is_call_error(getattr(server, "last_error", None)),
                registry_revision=(
                    server.updated_at.isoformat()
                    if isinstance(getattr(server, "updated_at", None), datetime)
                    else None
                ),
                grant_revision=(
                    str(server.grant_revision)
                    if isinstance(getattr(server, "grant_revision", None), uuid.UUID)
                    else None
                ),
                upstream_name=_upstream_tool_name(
                    getattr(server, "tool_prefix", None), tool_name
                ),
                client_config={
                    "server_id": str(server.id),
                    "url": server.url,
                    "auth_type": auth_type,
                    "auth_config": auth,
                    **(
                        {
                            "connection_id": identity["connection_id"],
                            "connection_version": version,
                            **(
                                {"grant_revision": server.grant_revision}
                                if identity.get("credential_kind") == "key"
                                else {}
                            ),
                        }
                        if "connection_id" in identity
                        else {}
                    ),
                    "transport": server.transport,
                    **local,
                },
            )
        finally:
            db.close()

    snapshot = await asyncio.wait_for(asyncio.to_thread(load), timeout=30)
    if snapshot is None:
        return None, None
    if (
        snapshot.client_config["auth_type"] == "oauth"
        and "connection_id" in snapshot.identity
    ):
        from preloop.services.upstream_mcp_oauth import UpstreamMCPOAuthService

        try:
            current = await UpstreamMCPOAuthService().credentials(
                uuid.UUID(snapshot.client_config["server_id"]),
                connection_id=uuid.UUID(snapshot.identity["connection_id"]),
            )
        except ValueError as error:
            # A failed member refresh, including a provider rate limit, leaves
            # the grant reconnect_required. Only a refresh still in progress in
            # another request is reported as retry_later.
            raise SignInRequiredError(
                snapshot.client_config["server_id"],
                snapshot.server_name,
                reason=getattr(error, "reason", None) or "reconnect_required",
                **machine_recovery(snapshot.identity, caller),
            ) from None
        snapshot.client_config["auth_config"] = current.config
        # A refresh can advance the selected version during preparation.
        snapshot.client_config["connection_version"] = current.version
        snapshot = replace(snapshot, connection_version=current.version)
    return snapshot, await _evaluate_snapshot_grant(snapshot) if introspect else None


def _member_inventory_key(snapshot: GrantDispatchSnapshot) -> Hashable:
    """Identify one sign-in at one state; any change to it asks upstream again.

    Args:
        snapshot: The caller's connection as resolved for this request.

    Returns:
        A process-local key. Credentials enter it only as a digest.
    """
    config = snapshot.client_config
    return (
        snapshot.account_id,
        config["server_id"],
        snapshot.registry_revision,
        snapshot.grant_revision,
        tuple(sorted(snapshot.identity.items())),
        snapshot.connection_version,
        mcp_client_config_fingerprint(
            config.get("url", ""),
            config.get("auth_type", "none"),
            config.get("auth_config"),
            config.get("transport", ""),
        ),
    )


async def _member_inventory(
    caller: UserContext, server_id: str, exposed_name: str
) -> frozenset[str] | None:
    """List a member's upstream names, preserving sign-in prompts on failure.

    The caller's connection and grant are resolved on every call. Only the
    upstream answer for that exact state is shared or reused.

    Args:
        caller: Whose sign-in decides.
        server_id: The per-member server asked.
        exposed_name: Any tool it serves, used to resolve the route.

    Returns:
        The upstream names, or None when they are unknown.
    """
    inventories = member_inventories()
    try:
        async with asyncio.timeout(inventories.lookup_seconds):
            async with inventories.preparing:
                snapshot, grant = await _prepare_grant_dispatch(
                    caller.account_id, exposed_name, caller=caller
                )
            if (
                snapshot is None
                or snapshot.client_config["server_id"] != server_id
                or snapshot.identity.get("mode") != "member"
                or (grant and grant.deny_reason)
            ):
                return None
            config = snapshot.client_config

            async def fetch() -> frozenset[str]:
                client = await get_mcp_client_pool().get_client(**config)
                return frozenset(tool.name for tool in await client.list_tools())

            return await inventories.names(_member_inventory_key(snapshot), fetch)
    except SignInRequiredError:
        return None
    except Exception as error:
        # A failed lookup is not evidence that the member has no tools.
        # Dispatch checks the live inventory again on its own session.
        logger.warning("Member tool listing failed: %s", type(error).__name__)
        return None


def _audit_grant_kwargs(
    audit_service: Any, grant: Optional[dict[str, Any]]
) -> dict[str, Any]:
    """Keep audit call signatures compatible during rolling upgrades."""
    if grant is None:
        return {}
    try:
        params = inspect.signature(audit_service.log_tool_call_async).parameters
    except (TypeError, ValueError):
        params = {}
    if "grant" in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    ):
        return {"grant": grant}
    _warn_dropped_audit_field("grant")
    return {}


async def _record_grant_denial(
    account_id: str,
    tool_name: str,
    grant: GrantResult,
    *,
    user_id: Optional[str] = None,
    correlation_id: Optional[str] = None,
    user_context: Optional[UserContext] = None,
    snapshot: Optional[GrantDispatchSnapshot] = None,
) -> None:
    """Record the hard grant gate through the existing policy-denial audit path."""
    from preloop.services.policy_evaluator import _log_policy_decision_async

    from preloop.models.crud import crud_audit_log

    if (
        grant.deny_reason == "grant_inactive"
        and not grant.binding.get("consent_ref")
        and grant.binding.get("server_id")
        and grant.binding.get("server_revision")
    ):

        def last_consent() -> Optional[str]:
            """Read stored consent only when the call permits clear-text evidence."""
            if _reference_only_in_scope(
                account_id,
                tool_name=tool_name,
                server_name=snapshot.server_name if snapshot else None,
                managed_agent_id=getattr(user_context, "managed_agent_id", None),
            ):
                return None
            db = next(get_db())
            try:
                return crud_audit_log.get_last_grant_consent(
                    db,
                    account_id=account_id,
                    server_id=grant.binding["server_id"],
                    server_revision=grant.binding["server_revision"],
                )
            finally:
                db.close()

        try:
            reference = await asyncio.to_thread(last_consent)
        except Exception as exc:
            # Evidence lookup failure must never replace the grant refusal.
            logger.warning(
                "Could not read last-known consent evidence: error_type=%s",
                type(exc).__name__,
            )
            reference = None
        if reference is not None:
            grant.binding["last_known_consent_ref"] = reference
            bound = _grant_binding_var.get()
            if bound is not None:
                bound["last_known_consent_ref"] = reference

    principal = (
        {
            name: getattr(user_context, name, None)
            for name in (
                "runtime_session_id",
                "runtime_principal_type",
                "runtime_principal_id",
                "runtime_principal_name",
                "api_key_id",
                "api_key_name",
            )
        }
        if user_context is not None
        else {}
    )
    fields = dict(
        account_id=uuid.UUID(account_id),
        tool_name=tool_name,
        action="deny",
        rule_description=grant.deny_reason or "introspection_unavailable",
        condition_matched=None,
        tool_args={},
        user_id=uuid.UUID(user_id) if user_id else None,
        correlation_id=correlation_id,
        extra_details={**principal, "grant": grant.binding},
    )

    if outbox_enabled():
        from preloop.services.db_executor import run_db_async

        def persist(db: Session) -> None:
            _log_policy_decision_async(db=db, **fields)
            db.commit()

        await run_db_async(persist)
    else:
        _log_policy_decision_async(**fields)


def _proxied_exception_outcome(
    cause: BaseException, *, server_id: Optional[str], unavailable: bool
) -> str:
    """Classify a raised proxied call, stamp audit detail, record last_error.

    An upstream HTTP status (e.g. 401) is an ``upstream_error`` with an
    ``http_<status>`` code; anything else is ``failed``. Transport and auth
    failures are written to the MCP server's ``last_error``.
    """
    from preloop.services.mcp_client_pool import MCPAuthenticationError
    from preloop.services.external_approval import scope_refusal_detail

    status_code = (
        cause.status_code
        if isinstance(cause, MCPAuthenticationError)
        else getattr(getattr(cause, "response", None), "status_code", None)
    )
    reason = _short_reason(cause) or type(cause).__name__
    if isinstance(
        cause, (httpx.HTTPStatusError, httpx2.HTTPStatusError, MCPAuthenticationError)
    ) and isinstance(status_code, int):
        outcome = _WRAPPER_OUTCOME_UPSTREAM_ERROR
        code = f"http_{status_code}"
        refusal = scope_refusal_detail(cause)
        if refusal is not None:
            code, reason = "insufficient_scope", refusal.reason
    else:
        outcome = TOOL_CALL_STATUS_FAILED
        code = "unavailable" if unavailable else type(cause).__name__
    if mcp_code_gateway.read_only_call.get() is not None:
        # The server health record is also visible outside the execution.
        reason = "Code Mode upstream request failed"
    _tool_error_detail_var.set((code, reason))
    if server_id and unavailable:
        _record_mcp_server_contact(server_id, unreachable=reason)
    elif server_id and status_code in (401, 403):
        _record_mcp_server_error(server_id, f"{code}: {reason}")
    return outcome


def _record_mcp_server_contact(server_id: str, *, unreachable: str | None) -> None:
    """Best effort: remember that a real call reached the server or did not.

    This is what the console shows. Nothing polls customers' servers for it.
    """
    try:
        db = next(get_db())
        try:
            if unreachable is None:
                crud_mcp_server.record_answer(db, server_id=server_id)
            else:
                crud_mcp_server.record_unreachable(
                    db, server_id=server_id, reason=unreachable
                )
        finally:
            db.close()
    except Exception:
        logger.debug("Failed to record contact with an MCP server", exc_info=True)


def _record_mcp_server_error(server_id: str, message: str) -> None:
    """Best effort: store a transport/auth failure on the MCP server row."""
    try:
        db = next(get_db())
        try:
            server = crud_mcp_server.get(db, id=server_id)
            if server is not None:
                server.last_error = message[:2000]
                db.commit()
        finally:
            db.close()
    except Exception:
        logger.debug("Failed to record MCP server last_error", exc_info=True)


def _is_pending_approval_payload(text: Optional[str]) -> bool:
    """True for the async-polling / parked payload ``require_approval`` returns."""
    if not text or not text.lstrip().startswith("{"):
        return False
    try:
        payload = json.loads(text)
    except ValueError:
        return False
    return (
        isinstance(payload, dict)
        and payload.get("status") in _PENDING_APPROVAL_PAYLOAD_STATUSES
    )


def _audit_tool_call_outcome(
    *,
    exec_status: str,
    exec_error: Optional[str],
    wrapper_outcome: Optional[str],
    result: Any,
    error_detail: Optional[tuple[Optional[str], Optional[str]]],
) -> tuple[str, Optional[str], Optional[str]]:
    """Return (audit status, error code, short reason) for a governed call."""
    code, reason = error_detail or (None, None)
    if exec_status == "cancelled":
        return "cancelled", None, exec_error
    if wrapper_outcome == AUDIT_TOOL_CALL_PENDING_APPROVAL:
        return AUDIT_TOOL_CALL_PENDING_APPROVAL, None, None
    if exec_status == "failed":
        return AUDIT_TOOL_CALL_FAILED, code, reason or _short_reason(exec_error)
    full_error_text = _tool_result_error_text(result)
    error_text = _short_reason(full_error_text)
    if wrapper_outcome == _WRAPPER_OUTCOME_UPSTREAM_ERROR:
        return AUDIT_TOOL_CALL_UPSTREAM_ERROR, code, reason or error_text
    if wrapper_outcome == TOOL_CALL_STATUS_REFUSED and _is_pending_approval_payload(
        full_error_text
    ):
        return AUDIT_TOOL_CALL_PENDING_APPROVAL, None, None
    if wrapper_outcome == TOOL_CALL_STATUS_REFUSED:
        return AUDIT_TOOL_CALL_DECLINED, code, reason or error_text
    if wrapper_outcome == TOOL_CALL_STATUS_FAILED or error_text is not None:
        return AUDIT_TOOL_CALL_FAILED, code, reason or error_text
    return AUDIT_TOOL_CALL_EXECUTED, None, None


def post_approval_exec_outcome(tool_result: Any) -> tuple[str, Optional[str]]:
    """Status and error for a tool replayed after approval (async-poll path).

    That path calls the tool without the governed ``call_tool`` finally, so
    read and clear the wrapper stamps here: an upstream ``isError`` result is
    ``upstream_error``, any other error result is ``failed``.
    """
    wrapper_outcome = _tool_outcome_var.get(None)
    code, reason = _tool_error_detail_var.get(None) or (None, None)
    _tool_outcome_var.set(None)
    _tool_error_detail_var.set(None)
    if getattr(tool_result, "is_error", False) is not True:
        return AUDIT_TOOL_CALL_EXECUTED, None
    reason = reason or _short_reason(_tool_result_error_text(tool_result))
    error = f"{code}: {reason}" if code and reason else (code or reason)
    if wrapper_outcome == _WRAPPER_OUTCOME_UPSTREAM_ERROR:
        return AUDIT_TOOL_CALL_UPSTREAM_ERROR, error
    return AUDIT_TOOL_CALL_FAILED, error


_DROPPED_AUDIT_ERROR_FIELDS: set[str] = set()
_DROPPED_AUDIT_ERROR_FIELDS_LOCK = threading.Lock()


def _warn_dropped_audit_field(field: str) -> None:
    """Warn once per field without including upstream content or credentials."""
    with _DROPPED_AUDIT_ERROR_FIELDS_LOCK:
        if field in _DROPPED_AUDIT_ERROR_FIELDS:
            return
        _DROPPED_AUDIT_ERROR_FIELDS.add(field)
    logger.warning(
        "Audit service does not accept %s; error detail was dropped",
        field,
    )


def _audit_error_kwargs(
    audit_service: Any,
    error_code: Optional[str],
    error_reason: Optional[str],
    upstream_identity: dict[str, str] | None = None,
    tool_source: str | None = None,
    server_name: str | None = None,
) -> dict[str, Any]:
    """Pass optional call metadata only to audit services that accept it."""
    fields = (
        ("error_code", error_code),
        ("error_reason", error_reason),
        ("upstream_identity", upstream_identity),
        ("tool_source", tool_source),
        ("server_name", server_name),
    )
    if all(value is None for _, value in fields):
        return {}
    try:
        params = inspect.signature(audit_service.log_tool_call_async).parameters
    except (TypeError, ValueError):
        params = {}
    accepts_any = any(p.kind is p.VAR_KEYWORD for p in params.values())
    out: dict[str, Any] = {}
    for key, value in fields:
        if value is not None and (accepts_any or key in params):
            out[key] = value
        elif value is not None:
            _warn_dropped_audit_field(key)
    return out


BUILTIN_SERVER_NAME = "preloop-mcp"


def _load_sensitive_data_policy(account_id: str):
    """Load the account's ``sensitive_data`` block and detector config (sync).

    Strict read: a database error or a malformed stored block raises, and
    the caller refuses the call. "No rules" must mean the operator wrote
    none, never that the policy could not be read.
    """
    from preloop.services.sensitive_data.policy_store import (
        detector_config_from,
        load_sensitive_data_config,
    )

    from preloop.services.sensitive_data.storage import prime_cache

    db = next(get_db())
    try:
        config = load_sensitive_data_config(db, account_id, strict=True)
    finally:
        db.close()
    # This read happened off the event loop; the storage hooks in the audit
    # and activity writers reuse it instead of reading again on the loop.
    prime_cache(account_id, config)
    if not config.has_tool_rules():
        return None, None
    return config, detector_config_from(config)


def _evaluate_sensitive_tool_target(
    *,
    config: Any,
    target: str,
    tool_name: str,
    server_name: Optional[str],
    managed_agent_id: Optional[str],
    runtime_session_id: Optional[str],
    **kwargs: Any,
) -> Any:
    """``evaluate_tool_target`` with a classifier runtime when a rule needs one.

    Runs off the event loop. Classifiers used by the rules in scope are
    resolved (locality, transport, keys) in a short session of their own;
    the classifier calls themselves run after it closes (#2760 Phase C).
    """
    runtime = None
    rules = sensitive_tool_policy.applicable_rules(
        config,
        target,
        tool_name=tool_name,
        server_name=server_name,
        managed_agent_id=managed_agent_id,
    )
    names = [rule.classifiers[0] for rule in rules if rule.classifiers]
    if names:
        from preloop.services.classifier_detector.runtime import (
            prepare_tool_runtime,
        )

        session_uuid: Optional[uuid.UUID] = None
        try:
            session_uuid = uuid.UUID(str(runtime_session_id))
        except (TypeError, ValueError):
            session_uuid = None
        db = next(get_db())
        try:
            runtime = prepare_tool_runtime(
                db,
                account_id=kwargs.get("account_id"),
                sensitive=config,
                names=names,
                runtime_session_id=session_uuid,
            )
        except Exception as exc:  # noqa: BLE001 - no runtime fails closed
            logger.warning("Classifier runtime failed: %s", type(exc).__name__)
        finally:
            db.close()
    outcome = sensitive_tool_policy.evaluate_tool_target(
        config=config,
        target=target,
        tool_name=tool_name,
        server_name=server_name,
        managed_agent_id=managed_agent_id,
        rules=rules,
        classifier_runtime=runtime,
        **kwargs,
    )
    outcome.classifier_runtime = runtime
    return outcome


def _segment_redacted_result(result: Any, category: str) -> Any:
    """The tool result with its whole text replaced (segment redaction).

    The call stays a successful call with one text block, so the agent's
    tool-call / tool-result pairing is unchanged; only the text is gone.
    """
    from fastmcp.tools import ToolResult
    from mcp.types import TextContent

    return ToolResult(
        content=[TextContent(type="text", text=f"[REDACTED:{category}]")],
        structured_content=None,
        is_error=bool(getattr(result, "is_error", False)),
    )


def _preclassify_tool_result_sync(account_id: str, result: Any) -> int:
    """Claim and start classifying a tool result for later model requests.

    Reads the account's model I/O rules and sensitive-data block, and for
    each classifier a ``model.request`` rule uses, starts the result's
    classification in the background (#2762 latency item 3). Returns how
    many classifications started.
    """
    from preloop.services.classifier_detector.runtime import (
        preclassify_tool_result,
    )
    from preloop.services.model_content_policy import load_gateway_policy_blocks
    from preloop.services.sensitive_data.tool_policy import (
        compile_model_io_rules,
        merge_model_io_rules,
    )

    db = next(get_db())
    try:
        rules, sensitive = load_gateway_policy_blocks(db, account_id)
        if sensitive.rules:
            rules = merge_model_io_rules(rules, compile_model_io_rules(sensitive))
        return preclassify_tool_result(
            db,
            account_id=account_id,
            rules=rules,
            sensitive=sensitive,
            result=result,
        )
    finally:
        db.close()


async def _preclassify_tool_result(account_id: Optional[str], result: Any) -> None:
    """Pre-classify a tool result off the loop; never fails the tool call.

    A tool result the agent is about to forward to its model is classified
    now, so the ``model.request`` that carries it is a verdict-cache hit or
    waits on this in-flight call instead of starting another. Nothing runs
    while the classifier flag is off.
    """
    from preloop.services.classifier_detector import classifier_detector_enabled

    if (
        not account_id
        or result is None
        or getattr(result, "is_error", False)
        or not classifier_detector_enabled()
    ):
        return
    try:
        await asyncio.get_event_loop().run_in_executor(
            None, _preclassify_tool_result_sync, account_id, result
        )
    except Exception as exc:  # noqa: BLE001 - the request path classifies itself
        logger.warning("Tool result pre-classification failed: %s", type(exc).__name__)


def _resolve_approval_workflow_id(
    account_id: str, workflow_name: Optional[str]
) -> Optional[str]:
    """Workflow id for a sensitive-data rule: by name, else the account default."""
    from preloop.models.crud import crud_approval_workflow

    db = next(get_db())
    try:
        if workflow_name:
            workflow = crud_approval_workflow.get_by_name(
                db, account_id=account_id, name=workflow_name
            )
            return str(workflow.id) if workflow else None
        workflow = crud_approval_workflow.get_default(db, account_id=account_id)
        return str(workflow.id) if workflow else None
    finally:
        db.close()


def _sensitive_denial_text(outcome: Any, *, where: str) -> str:
    """Refusal shown to the agent. Types only, never the matched values."""
    if outcome.rule is not None and outcome.rule.condition is not None:
        return f"Access denied: {outcome.reason or outcome.rule.description or outcome.rule_id}"
    summary = outcome.detector_summary()
    types = ", ".join(summary.get("pii.types_found") or []) or "sensitive data"
    if summary.get("detector_timeout"):
        return (
            f"Access denied: sensitive data rule '{outcome.rule_id}' could not "
            f"scan {where} in time (fail closed)."
        )
    return (
        f"Access denied: sensitive data rule '{outcome.rule_id}' matched "
        f"{where} (types: {types})."
    )


# Context variable to pass justification extracted from tool arguments
# through to require_approval(). The justification is injected into the tool
# schema by _list_tools() and popped from arguments in _call_tool() before
# the actual tool function is invoked.
_justification_var: ContextVar[Optional[str]] = ContextVar(
    "_justification_var", default=None
)

# Context variable to bypass approval checks during re-execution of an
# already-approved async tool call.  Set by get_approval_status() before
# replaying the tool so that require_approval() returns (True, "") immediately.
_bypass_approval_var: ContextVar[bool] = ContextVar(
    "_bypass_approval_var", default=False
)

# The approver's comment from the already-approved request being re-executed.
# Set by get_approval_status() alongside _bypass_approval_var so tools that
# consume the comment as their result (ask_user: the comment IS the human's
# answer) do not lose it when require_approval() short-circuits during replay.
_approved_comment_var: ContextVar[Optional[str]] = ContextVar(
    "_approved_comment_var", default=None
)

# The validated form answer and the approval id of the request being
# re-executed. A structured ask_user returns JSON built from both, so an
# async-approval replay has to carry them the same way it carries the
# comment; without them the agent would get an answer with no provenance.
_approved_answer_var: ContextVar[Optional[dict]] = ContextVar(
    "_approved_answer_var", default=None
)
_approved_id_var: ContextVar[Optional[str]] = ContextVar(
    "_approved_id_var", default=None
)
# When nobody answered a replayed question: the time its default was applied.
_approved_defaulted_at_var: ContextVar[Optional[datetime]] = ContextVar(
    "_approved_defaulted_at_var", default=None
)

# Context variable to ensure internal proxied tool names are only called via proxy translation
_is_proxy_translation_var: ContextVar[bool] = ContextVar(
    "_is_proxy_translation_var", default=False
)


def _strip_fields_from_json_text(text: str, dropped_fields: set[str]) -> Optional[str]:
    """Strip top-level fields from a JSON object or list-of-objects string.

    Args:
        text: Raw text that may contain a JSON document.
        dropped_fields: Top-level keys to remove from each result object.

    Returns:
        The re-serialized JSON with the requested keys removed, or ``None`` if
        the text is not JSON, is not a dict/list-of-dicts, or nothing changed.
    """
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return None

    changed = False

    def _strip_obj(obj: object) -> object:
        nonlocal changed
        if isinstance(obj, dict):
            for field in dropped_fields:
                if field in obj:
                    del obj[field]
                    changed = True
        return obj

    if isinstance(parsed, dict):
        _strip_obj(parsed)
    elif isinstance(parsed, list):
        for item in parsed:
            _strip_obj(item)
    else:
        # Scalars / strings: nothing to strip.
        return None

    if not changed:
        return None
    return json.dumps(parsed)


def apply_output_filters(
    result_items: list,
    *,
    account_id: str,
    tool_name: str,
    server_name: Optional[str] = None,
    managed_agent_id: Optional[str] = None,
) -> list:
    """Strip operator-configured fields from a tool result before the agent sees it.

    Looks up enabled :class:`ToolOutputFilter` rows that match the current
    call and removes the union of their ``dropped_fields`` from every
    JSON-parseable result content block (a dict, or a list of dicts). This
    trims wasted context tokens without changing the upstream tool.

    The function is fully defensive: if no filters match, content is not JSON,
    parsing fails, or anything raises, the original ``result_items`` is
    returned unchanged. It never raises into the proxy path.

    Args:
        result_items: The MCP content blocks returned by the upstream tool.
            Each item is expected to expose a ``.text`` attribute holding the
            block's text (e.g. ``TextContent``); other items pass through.
        account_id: Owning account id for the current call.
        tool_name: Name of the tool that produced the result.
        server_name: MCP server name for the current call, if known.
        managed_agent_id: Managed agent id for the current call, if known.

    Returns:
        The (possibly trimmed) list of content blocks.
    """
    try:
        if not result_items:
            return result_items

        from preloop.models.crud import crud_tool_output_filter
        from preloop.models.db.session import get_db_session as _get_db

        db = next(_get_db())
        try:
            filters = crud_tool_output_filter.list_active_for_tool(
                db,
                account_id=account_id,
                tool_name=tool_name,
                server_name=server_name,
                managed_agent_id=managed_agent_id,
            )
        finally:
            db.close()

        if not filters:
            return result_items

        dropped_fields: set[str] = set()
        for flt in filters:
            for field in flt.dropped_fields or []:
                if isinstance(field, str):
                    dropped_fields.add(field)

        if not dropped_fields:
            return result_items

        applied = False
        for item in result_items:
            text = getattr(item, "text", None)
            if not isinstance(text, str):
                continue
            stripped = _strip_fields_from_json_text(text, dropped_fields)
            if stripped is not None:
                item.text = stripped
                applied = True

        if applied:
            logger.info(
                "Applied output filter(s) to tool '%s' (server=%s, account=%s): "
                "stripped fields %s",
                tool_name,
                server_name,
                account_id,
                sorted(dropped_fields),
            )

        return result_items
    except Exception as exc:  # noqa: BLE001 - never break the proxy path
        logger.debug(
            "apply_output_filters skipped for tool '%s' due to error: %s",
            tool_name,
            exc,
        )
        return result_items


#: Python annotations used for the wrapped function signature of a proxied
#: tool. FastMCP validates ``tools/call`` arguments against that signature, so
#: entries must accept every value the upstream ``inputSchema`` allows --
#: anything rejected here never reaches the upstream server.
_JSON_SCHEMA_PYTHON_TYPES: Dict[str, str] = {
    "string": "str",
    "integer": "int",
    "number": "float",
    "boolean": "bool",
    "array": "List[Any]",
    "object": "Dict[str, Any]",
}


def _schema_type_names(param_def: Dict[str, Any]) -> List[str]:
    """Collect the primitive JSON Schema type names a property allows.

    Handles both ``"type": "array"`` and the union form upstream servers
    commonly emit for nullable properties, ``"type": ["null", "array"]``, as
    well as ``anyOf``/``oneOf`` alternatives.

    Args:
        param_def: JSON Schema fragment for a single tool parameter.

    Returns:
        De-duplicated type names in declaration order; empty when the schema
        does not declare a primitive type.
    """
    raw_type = param_def.get("type")
    if isinstance(raw_type, str):
        return [raw_type]
    if isinstance(raw_type, list):
        names = [t for t in raw_type if isinstance(t, str)]
        return list(dict.fromkeys(names))

    # `anyOf`/`oneOf` are the other common way nullable unions are expressed.
    for key in ("anyOf", "oneOf"):
        alternatives = param_def.get(key)
        if not isinstance(alternatives, list):
            continue
        names: List[str] = []
        for alternative in alternatives:
            if not isinstance(alternative, dict):
                continue
            alternative_type = alternative.get("type")
            if isinstance(alternative_type, str):
                names.append(alternative_type)
            elif isinstance(alternative_type, list):
                names.extend(t for t in alternative_type if isinstance(t, str))
        if names:
            return list(dict.fromkeys(names))

    return []


def _python_type_for_schema(param_def: Dict[str, Any]) -> str:
    """Map a JSON Schema parameter to a Python annotation.

    The annotation feeds the generated wrapper signature that FastMCP uses to
    validate proxied ``tools/call`` arguments, so it must be at least as
    permissive as the schema advertised in ``tools/list``. Unknown or
    unrepresentable shapes fall back to ``Any`` (forwarded unchanged) instead
    of the previous ``str`` default, which rejected every array argument whose
    schema used a union type such as ``["null", "array"]``.

    Args:
        param_def: JSON Schema fragment for a single tool parameter.

    Returns:
        A Python annotation expression, e.g. ``str``, ``List[Any]`` or
        ``Optional[List[Any]]``.
    """
    type_names = _schema_type_names(param_def)
    if not type_names:
        return "Any"

    nullable = "null" in type_names
    mapped: List[str] = []
    for type_name in type_names:
        if type_name == "null":
            continue
        python_type = _JSON_SCHEMA_PYTHON_TYPES.get(type_name)
        if python_type is None:
            # A shape we cannot express (e.g. a custom keyword); accept
            # anything rather than block a call the upstream would allow.
            return "Any"
        if python_type not in mapped:
            mapped.append(python_type)

    if not mapped:
        # Only `null` was declared, so any value is acceptable.
        return "Any"
    if len(mapped) == 1:
        base = mapped[0]
        return f"Optional[{base}]" if nullable else base
    union = ", ".join(mapped)
    return f"Optional[Union[{union}]]" if nullable else f"Union[{union}]"


def _optional_annotation(annotation: str) -> str:
    """Wrap an annotation in ``Optional[...]`` unless it already allows None.

    Args:
        annotation: Python annotation expression.

    Returns:
        The annotation, made nullable exactly once.
    """
    if annotation == "Any":
        return annotation
    if annotation.startswith("Optional["):
        return annotation
    return f"Optional[{annotation}]"


#: Keys supplied to ``exec()`` when generating a proxied-tool wrapper. The
#: generated body reads these as globals (``tool_name``, ``param_names``,
#: ``account_id``, ...). An upstream property with the same name would become
#: a function parameter and shadow the trusted value for the whole body.
_WRAPPER_NAMESPACE_KEYS = (
    "ToolResult",
    "self",
    "account_id",
    "tool_name",
    "_resolve_proxied_tool_server",
    "_upstream_tool_name",
    "_grant_dispatch_var",
    "_grant_binding_var",
    "deepcopy",
    "_prepare_grant_dispatch",
    "_record_grant_denial",
    "GrantResult",
    "SignInRequiredError",
    "matches_approval",
    "machine_recovery",
    "grant_introspector",
    "param_names",
    "logger",
    "get_db",
    "crud_mcp_server",
    "get_mcp_client_pool",
    "apply_output_filters",
    "Optional",
    "Union",
    "Any",
    "List",
    "Dict",
    "Context",
    "_rule_workflow_id_var",
    "_correlation_id_var",
    "_proxied_raw_result_var",
    "_has_typed_content",
    "_wrapper_tool_error",
    "_proxied_upstream_result",
    "_proxied_exception_outcome",
)

#: Locals assigned in the generated wrapper body before argument collection.
#: Colliding parameter names would make ``locals().get(param_name)`` forward
#: the body's own object instead of the caller-supplied argument.
_RESERVED_WRAPPER_BODY_LOCALS = frozenset(
    {
        "ctx",
        "snapshot",
        "grant",
        "arguments",
        "user_context",
        "param_name",
        "value",
        "server_id",
        "approved_route",
        "_approved_mcp_route",
        "_approved_identity",
        "asyncio",
        "upstream_name",
    }
)

#: Builtins the generated wrapper body calls. An upstream property with one
#: of these names would become a parameter and shadow the builtin (``type(ctx)``
#: becomes ``TypeError``). They must not be interpolated raw; alias instead.
_WRAPPER_BODY_BUILTINS = (
    "type",
    "next",
    "list",
    "str",
    "isinstance",
    "getattr",
    "hasattr",
    "locals",
    "Exception",
)

_RESERVED_WRAPPER_LOCALS = (
    frozenset(_WRAPPER_NAMESPACE_KEYS)
    | _RESERVED_WRAPPER_BODY_LOCALS
    | frozenset(_WRAPPER_BODY_BUILTINS)
)


def _schema_fields(schema: Any) -> tuple[frozenset[str], frozenset[str]]:
    """Return the declared and required argument names of an input schema.

    Args:
        schema: The tool's stored ``input_schema``.

    Returns:
        ``(declared, required)`` name sets; empty when the schema has none.
    """
    if not isinstance(schema, dict):
        return frozenset(), frozenset()
    properties = schema.get("properties")
    declared = frozenset(properties) if isinstance(properties, dict) else frozenset()
    required = schema.get("required")
    needed = (
        frozenset(r for r in required if isinstance(r, str))
        if isinstance(required, list)
        else frozenset()
    )
    return declared, needed & declared if declared else needed


def _schema_changed_after_approval(internal_name: str, problems: List[str]) -> str:
    """Build the refusal for an approved call whose tool schema changed.

    Args:
        internal_name: Registered wrapper name (``account_<id>_<tool>``).
        problems: Clauses describing the mismatch, joined with "and".

    Returns:
        The error text returned to the approval poller.
    """
    tool_name = internal_name
    if internal_name.startswith("account_"):
        # The account id contributes five underscore-separated groups.
        tool_name = internal_name[len("account_") :].split("_", 5)[-1]
    return (
        f"Error: the input schema of tool '{tool_name}' changed after this "
        f"call was approved: it {' and '.join(problems)}. The approved call "
        "was not executed; call the tool again with arguments that match "
        "the refreshed schema."
    )


def _stale_schema_error(
    name: str,
    arguments: Dict[str, Any],
    available_tools: List[Tool],
    server_name: Optional[str],
) -> Optional[str]:
    """Explain a proxied call whose arguments the stored schema lacks.

    The wrapper's signature mirrors the schema stored at the last scan, so
    such a call would fail with FastMCP's bare "Unexpected keyword argument".
    The usual cause is an upstream tool that changed after that scan.

    Args:
        name: Client-facing tool name.
        arguments: Call arguments (justification already removed).
        available_tools: The caller's tool list from ``list_tools``.
        server_name: Upstream MCP server name, or None for a builtin tool.

    Returns:
        An error message, or None when the call fits the stored schema or
        the tool is not proxied.
    """
    if server_name is None or not arguments:
        return None
    listed = next((tool for tool in available_tools if tool.name == name), None)
    properties = (getattr(listed, "parameters", None) or {}).get("properties")
    if not isinstance(properties, dict):
        return None
    unknown = sorted(set(arguments) - set(properties) - {"justification"})
    if not unknown:
        return None
    accepted = ", ".join(sorted(set(properties) - {"justification"})) or "none"
    return (
        f"Error: tool '{name}' was called with arguments its stored input "
        f"schema does not declare: {', '.join(unknown)}. Accepted arguments: "
        f"{accepted}. If MCP server '{server_name}' changed this tool, its "
        "schema in Preloop is stale: refresh the server's tools (console: "
        f"Tools > Refresh tools, CLI: preloop mcp-servers scan {server_name}) "
        "and call again."
    )


def _is_safe_tool_identifier(name: str) -> bool:
    """Return whether *name* is a non-keyword Python identifier."""
    return isinstance(name, str) and name.isidentifier() and not keyword.iskeyword(name)


def _folded(name: Any) -> Any:
    """Return *name* as Python reads it when it compiles an identifier."""
    return unicodedata.normalize("NFKC", name) if isinstance(name, str) else name


def _unused_wrapper_alias(base: str, taken: set[str]) -> str:
    """Return a unique identifier derived from *base* that is safe to interpolate.

    Args:
        base: Upstream parameter name, folded as Python reads it.
        taken: Folded names already used by the schema or earlier aliases.

    Returns:
        A unique alias such as ``type_`` or ``type__``.
    """
    candidate = f"{base}_"
    while (
        candidate in taken
        or candidate in _RESERVED_WRAPPER_LOCALS
        or keyword.iskeyword(candidate)
        or not candidate.isidentifier()
    ):
        candidate = f"{candidate}_"
    return candidate


def _wrapper_signature(
    tool_name: str, input_schema: Any
) -> tuple[str, list[tuple[str, str]]]:
    """Derive a wrapper's parameter list from an upstream input schema.

    Upstream ``tools/list`` names are attacker-controlled and end up in source
    that is executed. Only non-keyword identifiers are interpolated, and a name
    that collides with the generated body's locals, its namespace or a builtin
    it calls is replaced by an alias. Python folds identifiers to NFKC when it
    compiles them, so a fullwidth ``tool_name`` would become the real one:
    names are compared folded, and a name that folding changes is aliased.

    Args:
        tool_name: Exposed tool name, for log messages.
        input_schema: The stored upstream schema.

    Returns:
        The source of the parameter list, and ``(alias, original)`` per
        accepted parameter: aliased names are interpolated as aliases while
        ``arguments[original]`` still forwards the upstream key.
    """
    properties = input_schema.get("properties", {})
    required_params = set(input_schema.get("required", []))

    req_params = []
    opt_params = []
    param_names = []
    taken_names = {_folded(name) for name in properties}

    for param_name, param_def in properties.items():
        if not _is_safe_tool_identifier(param_name):
            logger.warning(
                "Skipping unsafe parameter name %r on proxied tool %r",
                param_name,
                tool_name,
            )
            continue
        folded = _folded(param_name)
        if folded != param_name or folded in _RESERVED_WRAPPER_LOCALS:
            alias = _unused_wrapper_alias(folded, taken_names)
            taken_names.add(alias)
            logger.debug(
                "Aliasing wrapper-colliding parameter %r to %r on tool %r",
                param_name,
                alias,
                tool_name,
            )
        else:
            alias = param_name
        param_names.append((alias, param_name))
        if not isinstance(param_def, dict):
            param_def = {}

        # Mirror the advertised JSON Schema instead of flattening complex
        # shapes (arrays, unions, objects) to `str`.
        type_str = _python_type_for_schema(param_def)

        # Add Optional if not required
        if param_name not in required_params:
            opt_params.append(f"{alias}: {_optional_annotation(type_str)} = None")
        else:
            req_params.append(f"{alias}: {type_str}")

    # Add Context parameter at the end
    opt_params.append("ctx: Optional[Context] = None")
    return ", ".join(req_params + opt_params), param_names


def _member_listed(server: Any) -> bool:
    """Whether each member's own sign-in decides which tools a server offers."""
    return (
        getattr(server, "connection_mode", None) == "per_member"
        and server.auth_type == "oauth"
    )


def _wrapper_can_be_built(tool: CatalogueTool) -> bool:
    """Whether a call to this tool could be dispatched; checked once per schema.

    Wrappers are generated on the first call, but a tool that can never be
    called must not be listed.
    """
    if tool.wrapper_ok is None:
        try:
            params, _ = _wrapper_signature(tool.exposed_name, tool.input_schema)
            compile(f"async def wrapper({params}): ...", "<mcp-tool>", "exec")
            tool.advertised()
            tool.wrapper_ok = True
        except Exception as error:
            logger.warning(
                "Proxied tool %r has an unusable schema: %s",
                tool.exposed_name,
                type(error).__name__,
            )
            tool.wrapper_ok = False
    return tool.wrapper_ok


class _DereferenceBuiltins(DereferenceRefsMiddleware):
    """Inline ``$ref`` in listed schemas, except where the catalogue did it.

    The stock middleware walks every schema of every listing on the event
    loop. External tools are inlined once, when their description is built.
    """

    async def on_list_tools(
        self,
        context: MiddlewareContext[Any],
        call_next: CallNext[Any, Any],
    ) -> list[Tool]:
        """Inline the tools that did not come from the shared catalogue."""
        tools = list(await call_next(context))
        pending = [tool for tool in tools if not isinstance(tool, ProxiedTool)]

        async def rest(_: MiddlewareContext[Any]) -> list[Tool]:
            return pending

        inlined = iter(await super().on_list_tools(context, rest))
        return [
            tool if isinstance(tool, ProxiedTool) else next(inlined) for tool in tools
        ]


class _ConnectionNote(Middleware):
    """Send the caller's account note as the server instructions.

    One server object answers every account at once, so the note is added to
    the caller's own response and never stored on the server.
    """

    def __init__(self, caller: Callable[[], UserContext | None]) -> None:
        self._caller = caller

    def _with_note(self, result: Any) -> Any:
        """Copy a handshake result with the note, or return it untouched."""
        note = getattr(self._caller(), "connection_note", None)
        if not isinstance(note, str) or not note:
            return result
        if not isinstance(result, (InitializeResult, DiscoverResult)):
            return result
        return result.model_copy(update={"instructions": note})

    async def on_initialize(
        self, context: MiddlewareContext[Any], call_next: CallNext[Any, Any]
    ) -> Any:
        """Answer the handshake of protocol versions up to 2025-11-25."""
        return self._with_note(await call_next(context))

    async def on_discover(
        self, context: MiddlewareContext[Any], call_next: CallNext[Any, Any]
    ) -> Any:
        """Answer ``server/discover``, which replaces it in later versions."""
        return self._with_note(await call_next(context))


class _ProxiedToolProvider(LocalProvider):
    """Holds call wrappers of external tools; resolves them, never lists them.

    The registry spans every account of the process. Listing goes through the
    caller's own catalogue instead, so no request walks other accounts' tools.
    """

    async def _list_tools(self) -> list[Tool]:
        """Offer nothing to a listing."""
        return []


def _builtin_aliases(caller: UserContext, tools: list[Tool]) -> dict[str, str]:
    """Map public names only to built-ins on this caller's filtered surface."""
    proxies = caller.mcp_proxy_server_names or {}
    return {
        "preloop_" + tool.name: tool.name
        for tool in tools
        if tool.name not in proxies and not tool.name.startswith("preloop_")
    }


def _public_tools(caller: UserContext | None, tools: list[Tool]) -> list[Tool]:
    """Project the wire catalogue without mutating shared tools or route keys."""
    if caller is None or getattr(caller, "prefix_builtin_tools", False) is not True:
        return tools
    aliases = _builtin_aliases(caller, tools)
    # As in the canonical catalogue, a visible built-in owns a collision.
    return [
        tool.model_copy(update={"name": "preloop_" + tool.name})
        if "preloop_" + tool.name in aliases
        else tool
        for tool in tools
        if tool.name not in aliases
    ]


class DynamicFastMCP(FastMCP):
    """FastMCP extension with per-user dynamic tool filtering.

    This subclass overrides FastMCP's tool listing and execution to provide
    per-request filtering based on authenticated user context. It keeps all
    of FastMCP's StreamableHTTP transport functionality while adding dynamic
    tool visibility.
    """

    def __init__(self, *args, **kwargs):
        dereference = kwargs.pop("dereference_schemas", True)
        super().__init__(*args, dereference_schemas=False, **kwargs)
        # Newer FastMCP releases answer the SDK's header check from one cache of
        # schemas by tool name. This server's names mean different tools in
        # different accounts, so the check must keep asking for the caller's.
        self._mcp_server.get_tool_input_schema = None
        if dereference:
            self.add_middleware(_DereferenceBuiltins())
        self.add_middleware(_ConnectionNote(lambda: self._get_current_user_context()))
        self._proxied_provider = _ProxiedToolProvider(on_duplicate="replace")
        self.add_provider(self._proxied_provider)
        self._user_context_provider: Optional[Callable[[], Optional[UserContext]]] = (
            None
        )
        # Only the application host can bind live per-person admission.
        self.management_bridge: ManagementBridge | None = None
        # Track proxied tool -> server mapping for routing
        self._proxied_tool_servers: Dict[str, str] = {}
        self._proxied_tool_server_names: Dict[str, str] = {}
        # Names whose wrapper exists. One is built when a tool is first
        # called: generating thousands to answer a listing blocked the loop.
        self._registered_proxied_tools: set = set()
        # original schema key -> generated wrapper parameter name
        self._proxied_param_aliases: Dict[str, Dict[str, str]] = {}
        # internal name -> fingerprint of the input schema its wrapper was
        # built from; a rescan that changes the schema rebuilds the wrapper.
        self._proxied_schema_fingerprints: Dict[str, str] = {}
        # internal name -> (declared, required) argument names of that schema,
        # used to explain persisted arguments that no longer fit on replay.
        self._proxied_schema_fields: Dict[
            str, tuple[frozenset[str], frozenset[str]]
        ] = {}
        logger.info("DynamicFastMCP initialized")

    def unregister_proxied_tools(
        self, account_id: str, server_id: str, tool_names: List[str]
    ) -> int:
        """Drop this process's wrappers for a deleted MCP server's tools.

        Wrappers resolve their server at call time, so this is cleanup, not
        a routing fix: other pods keep a wrapper that answers "no active MCP
        server" until another server in the account exposes the same name
        again. The next call of a name that is still served builds it again.
        Returns the number of wrappers removed.
        """
        safe_account_id = str(account_id).replace("-", "_")
        removed = 0
        for tool_name in tool_names:
            internal_name = f"account_{safe_account_id}_{tool_name}"
            owner = self._proxied_tool_servers.get(tool_name)
            if owner is not None and owner != str(server_id):
                # Another (owning) server still serves this name; a shadowed
                # server's removal must not drop the owner's wrapper.
                continue
            if internal_name in self._registered_proxied_tools:
                self._registered_proxied_tools.discard(internal_name)
                self._proxied_param_aliases.pop(internal_name, None)
                self._proxied_schema_fingerprints.pop(internal_name, None)
                self._proxied_schema_fields.pop(internal_name, None)
                try:
                    self._proxied_provider.remove_tool(internal_name)
                except Exception:
                    logger.debug("Proxied wrapper already absent", exc_info=True)
                removed += 1
            # The name maps are process-wide and keyed by tool name; only
            # clear entries that still point at the deleted server.
            if self._proxied_tool_servers.get(tool_name) == str(server_id):
                self._proxied_tool_servers.pop(tool_name, None)
                self._proxied_tool_server_names.pop(tool_name, None)
        return removed

    def set_user_context_provider(self, provider: Callable[[], Optional[UserContext]]):
        """Set a function that provides current user context.

        This function will be called during tool listing and execution to get
        the current authenticated user's context.

        Args:
            provider: Function that returns UserContext or None
        """
        self._user_context_provider = provider
        logger.info("User context provider registered")

    def _restricted_protocol(self) -> bool:
        """Unsupported MCP resources/prompts cannot inherit owner authority."""
        context = self._get_current_user_context()
        return getattr(context, "credential_type", "legacy") == "restricted_runtime"

    def _api_key_scope_allowed(self, required_scope: str) -> bool:
        context = self._get_current_user_context()
        return mcp_scope_allowed(
            getattr(context, "api_key_scopes", None), required_scope
        )

    async def list_resources(self, *, run_middleware: bool = True) -> list[Any]:
        if self._restricted_protocol() or not self._api_key_scope_allowed("mcp:read"):
            return []
        return list(await super().list_resources(run_middleware=run_middleware))

    async def list_resource_templates(
        self, *, run_middleware: bool = True
    ) -> list[Any]:
        if self._restricted_protocol() or not self._api_key_scope_allowed("mcp:read"):
            return []
        return list(
            await super().list_resource_templates(run_middleware=run_middleware)
        )

    async def list_prompts(self, *, run_middleware: bool = True) -> list[Any]:
        if self._restricted_protocol() or not self._api_key_scope_allowed("mcp:read"):
            return []
        return list(await super().list_prompts(run_middleware=run_middleware))

    async def read_resource(
        self,
        uri: str,
        *,
        version: Any = None,
        run_middleware: bool = True,
    ) -> Any:
        if not self._api_key_scope_allowed("mcp:read"):
            raise PermissionError("Access denied: API key requires mcp:read")
        if self._restricted_protocol():
            raise PermissionError(
                "Access denied: restricted runtime resource unsupported"
            )
        return await super().read_resource(
            uri, version=version, run_middleware=run_middleware
        )

    async def get_prompt(self, name: str, version: Any = None) -> Any:
        if not self._api_key_scope_allowed("mcp:read"):
            raise PermissionError("Access denied: API key requires mcp:read")
        if self._restricted_protocol():
            raise PermissionError(
                "Access denied: restricted runtime prompt unsupported"
            )
        return await super().get_prompt(name, version)

    async def _on_list_tools(
        self,
        ctx: ServerRequestContext[Any, Any],
        params: PaginatedRequestParams | None,
    ) -> ListToolsResult:
        """Answer ``tools/list``, or the SDK's lookup before a ``tools/call``.

        Args:
            ctx: Request context.
            params: Pagination of the listing.

        Returns:
            The caller's tools, or only the called one for a header check.
        """
        token = _header_check_name.set(_header_check_target(ctx))
        try:
            return await super()._on_list_tools(ctx, params)
        finally:
            _header_check_name.reset(token)

    async def _header_check_tools(self, name: str) -> list[Tool]:
        """Return the called tool if its schema can make the SDK refuse headers.

        Only a schema that declares ``x-mcp-header`` can. Without one the check
        passes whatever is listed, so nothing is. Otherwise the caller must be
        able to see the tool, exactly as in a listing: a refusal here must not
        reveal a hidden one. At most the called server is contacted.

        Args:
            name: Exposed name of the called tool.

        Returns:
            That tool, or nothing. Dispatch decides about the call either way.
        """
        caller = self._get_current_user_context()
        if (
            caller is None
            # The facade's own two tools declare no headers.
            or getattr(caller, "code_mode", False) is True
            or getattr(caller, "discovery_mode", False) is True
            or not self._api_key_scope_allowed("mcp:read")
            or not (
                await self._may_declare_param_headers(caller.account_id, name)
                or (
                    caller.prefix_builtin_tools
                    and name.startswith("preloop_")
                    and await self._may_declare_param_headers(
                        caller.account_id, name.removeprefix("preloop_")
                    )
                )
            )
        ):
            return []
        visible = await self._invocation_tools(name)
        canonical = (
            _builtin_aliases(caller, visible).get(name, name)
            if caller.prefix_builtin_tools
            else name
        )
        tool = next((tool for tool in visible if tool.name == canonical), None)
        if tool is None:
            return []
        if canonical != name:
            return [tool.model_copy(update={"name": name})]
        entry = (
            (caller.mcp_proxied_tools or {}).get(name)
            if name in (caller.mcp_proxy_server_names or {})
            else None
        )
        if entry is not None and _member_listed(entry.server):
            inventory = await _member_inventory(caller, str(entry.server.id), name)
            if inventory is not None and entry.name not in inventory:
                return []
        return [tool]

    async def _may_declare_param_headers(self, account_id: str, name: str) -> bool:
        """Whether any tool of this name declares headers, visible or not.

        Args:
            account_id: Account whose external tools are searched.
            name: Exposed name of the called tool.

        Returns:
            False only when no such tool does. A failed lookup is a yes.
        """

        caller = self._get_current_user_context()

        def external() -> bool:
            db = next(get_db())
            try:
                return any(
                    tool.param_headers
                    for server, tool in catalogue_store.get(db, account_id).enabled
                    if tool.exposed_name == name and runner_mcp.can_use(server, caller)
                )
            finally:
                db.close()

        try:
            builtin = await self.get_tool(name)
            if builtin is not None and declares_param_headers(builtin.parameters):
                return True
            return await run_db_off_loop(external)
        except Exception as error:
            logger.warning("Header declaration lookup: %s", type(error).__name__)
            return True

    async def _rebind_prefab_tool_names(self, result: Any) -> Any:
        """Finish a result without listing every server's tools for it.

        FastMCP names the local app tools a Prefab payload refers to. This
        server has none, and an upstream's references must not bind to other
        tools, so there is nothing to look up.

        Args:
            result: The finished call result.

        Returns:
            The result, with unknown references in their portable form.
        """
        token = _binding_app_tools.set(True)
        try:
            return await super()._rebind_prefab_tool_names(result)
        finally:
            _binding_app_tools.reset(token)

    async def list_tools(self, *, run_middleware: bool = True) -> list[Tool]:
        """Override FastMCP's list_tools to filter based on user context.

        This method is called by FastMCP's protocol handler to get the list
        of available tools. We filter the full tool list based on the current
        user's context.

        Phase 1B: Now includes proxied tools from external MCP servers.

        Args:
            run_middleware: Whether to run middleware (passed to super)

        Returns:
            List of tools available to the current user
        """
        if _binding_app_tools.get():
            return []
        if (checked := _header_check_name.get()) is not None:
            token = _header_check_name.set(None)
            try:
                return await self._header_check_tools(checked)
            finally:
                _header_check_name.reset(token)
        called = _invocation_catalogue.get()
        if called is None and not self._api_key_scope_allowed("mcp:read"):
            return []
        user_context = self._get_current_user_context()
        if getattr(user_context, "tool_set_unavailable", False) is True:
            from mcp import MCPError

            raise MCPError(code=-32004, message="Tool set unavailable")
        surface = getattr(user_context, "tool_surface", None)
        discovery = getattr(user_context, "discovery_mode", False) is True
        if run_middleware:
            # FastMCP re-enters this override with run_middleware=False. Do all
            # the work there, so one listing builds one catalogue and checks
            # one authority snapshot. Doing it on both passes built it again
            # from its own output, which counted external tools as builtins.
            visible = list(await super().list_tools(run_middleware=True))
            # Only change the protocol list. Dispatch and approval replay use
            # the full caller-specific catalogue, including its route metadata.
            if called is None and getattr(user_context, "code_mode", False) is True:
                if not self._api_key_scope_allowed("mcp:write"):
                    return []
                effects = await mcp_code_gateway.effective_routes(
                    user_context.account_id
                )
                catalog = CodeCatalog.build(
                    user_context,
                    visible,
                    builtin_server=BUILTIN_SERVER_NAME,
                    effects=effects,
                )
                return mcp_code_gateway.wrappers() if catalog.has_entries else []
            if discovery and called is None and visible:
                return discovery_tools(getattr(user_context, "connection_note", None))
            return (
                visible if called is not None else _public_tools(user_context, visible)
            )

        logger.debug("User context available: %s", user_context is not None)

        if not user_context:
            logger.warning("No user context available, returning empty tool list")
            return []

        bridge_names: set[str] = set()
        if self.management_bridge is not None:
            admission = await self.management_bridge.admit(user_context)
            if admission:
                bridge_names = {
                    name
                    for name in BRIDGE_SCHEMAS
                    if admission.enabled(user_context, name)
                }

        # Start with empty list
        available_tools = []

        # Add built-in tools (filtered by tracker requirements metadata)
        default_tools = [t for t in await super().list_tools(run_middleware=False)]
        # Filter out internal proxied tool names (they start with "account_")
        builtin_tools = [
            with_builtin_annotations(t)
            for t in default_tools
            if not t.name.startswith("account_")
            and (t.name not in BRIDGE_SCHEMAS or t.name in bridge_names)
            and (not surface or surface.allows(None, t.name))
        ]
        if getattr(user_context, "github_reviewer", False) is True:
            builtin_tools = [
                github_reviewer_tool(tool)
                if tool.name == "update_pull_request"
                else tool
                for tool in builtin_tools
            ]
        if getattr(user_context, "credential_type", "legacy") == "restricted_runtime":
            builtin_tools = [
                tool
                for tool in builtin_tools
                if tool.name == "get_approval_status"
                and "mcp:write" in (user_context.api_key_scopes or ())
            ]

        builtin_meta = {t["name"]: t for t in BUILTIN_TOOLS}

        filtered_tools = []
        for tool in builtin_tools:
            meta = builtin_meta.get(tool.name)
            if not meta:
                filtered_tools.append(tool)
                continue

            required_types = meta.get("required_tracker_types") or []
            requires_tracker = meta.get("requires_tracker", False)

            if requires_tracker and not user_context.has_tracker:
                continue

            if required_types and not any(
                t in user_context.tracker_types for t in required_types
            ):
                continue

            filtered_tools.append(tool)

        available_tools.extend(filtered_tools)
        logger.debug(
            f"Added {len(filtered_tools)} default tools after tracker-type filtering "
            f"(filtered out {len(builtin_tools) - len(filtered_tools)} tracker-specific tools, "
            f"{len(default_tools) - len(builtin_tools)} internal names)"
        )

        if (
            surface is None
            and self.management_bridge is None
            and user_context.mcp_tools_cache is not None
            and user_context.mcp_catalogue_use in (None, (called,))
            and not any(
                tool.name in BRIDGE_SCHEMAS for tool in user_context.mcp_tools_cache
            )
            and getattr(user_context, "credential_type", "legacy")
            != "restricted_runtime"
        ):
            logger.debug("Returning cached tools from UserContext")
            # The cache has no key, so the bridge hide rule (a per-request
            # header) is applied after reading it, never stored in it.
            return await self._hide_ask_user_for_bridge(
                user_context, user_context.mcp_tools_cache
            )

        # Add proxied tools from external MCP servers (Phase 1B)
        # Now with dynamic registration for streaming approval support
        proxied_tools_data: list[tuple[Any, CatalogueTool]] = []
        advertised: dict[str, Tool] = {}
        justification_modes = {}
        builtin_enabled_map = {}
        account_meta = {}
        approval_status_available = True
        proxy_server_names: dict[str, str] = {}
        member_routes: dict[str, str] = {}

        try:
            # One shared DB session for all list_tools metadata lookups so we
            # do not open three concurrent connections per tools/list call.
            def _fetch_list_tools_metadata():
                db = next(get_db())
                try:
                    from preloop.services.mcp_tool_discovery import (
                        _get_proxied_tools_sync,
                    )
                    from preloop.models.crud import crud_account

                    allowed_resources = None
                    if (
                        getattr(user_context, "credential_type", "legacy")
                        == "restricted_runtime"
                    ):
                        from preloop.models.crud import crud_restricted_runtime

                        api_key_id = user_context.api_key_id
                        if not api_key_id:
                            raise PermissionError("Restricted credential unavailable")
                        grants = crud_restricted_runtime.authorized_resources(
                            db,
                            account_id=uuid.UUID(user_context.account_id),
                            api_key_id=uuid.UUID(api_key_id),
                        )
                        allowed_resources = {
                            str(grant.server_id): set(grant.tools) for grant in grants
                        }
                    # Keep the shared pairs. New tuples for every tool of a large
                    # account, on every call, bring on full garbage collections.
                    proxied = [
                        pair
                        if isinstance(pair[1], CatalogueTool)
                        else (pair[0], as_catalogue_tool(*pair))
                        for pair in _get_proxied_tools_sync(user_context.account_id, db)
                        if runner_mcp.can_use(pair[0], user_context)
                    ]
                    if any(runner_mcp.private(pair[0]) for pair in proxied):
                        from preloop.models.crud.server_access import dispatch_allowed

                        personal = next(
                            pair[0] for pair in proxied if runner_mcp.private(pair[0])
                        )
                        if not dispatch_allowed(db, personal, user_context):
                            proxied = [
                                pair
                                for pair in proxied
                                if not runner_mcp.private(pair[0])
                            ]
                    if allowed_resources is not None:
                        # Discovery retains the current deterministic owner of
                        # duplicate exposed names. Filtering that owner cannot
                        # fall through to a shadowed, separately granted server.
                        proxied = [
                            pair
                            for pair in proxied
                            if pair[1].name
                            in allowed_resources.get(str(pair[0].id), set())
                        ]
                    configs = crud_tool_configuration.get_multi_by_account(
                        db, account_id=str(user_context.account_id), limit=None
                    )
                    # Scope-aware: agent-scoped rows apply only to the calling
                    # agent and override the account-wide row; rows scoped to
                    # other agents are invisible here.
                    visible = _configs_visible_to_caller(
                        configs, getattr(user_context, "managed_agent_id", None)
                    )
                    # A disable stored under either alias name disables both.
                    # An enable does not override a disable of the other name.
                    enabled: dict[str, bool] = {}
                    for tc in visible:
                        if tc.tool_source != "builtin":
                            continue
                        for alias_name in _tool_enabled_override_names(tc.tool_name):
                            if enabled.get(alias_name) is False:
                                continue
                            enabled[alias_name] = bool(tc.is_enabled)
                    acc = crud_account.get(db, id=user_context.account_id)
                    meta = getattr(acc, "meta_data", {}) or {}
                    modes = resolve_justification_modes(
                        db,
                        user_context,
                        meta,
                        visible,
                        # Dispatch reads no other tool's settings.
                        (
                            tool.name
                            for tool in filtered_tools
                            if called is None
                            or tool.name == called
                            or (
                                user_context.prefix_builtin_tools
                                and called == "preloop_" + tool.name
                            )
                        ),
                        (
                            (tool.exposed_name, owner.id, tool.name, owner.name)
                            for owner, tool in proxied
                            if called is None or tool.exposed_name == called
                        ),
                    )
                    approval_status = True
                    if (
                        getattr(user_context, "codex_tools", "default") == "lean"
                        and user_context.allowed_flow_tools is not None
                        and len(configs) < 1000
                    ):
                        from preloop.services.flow_approval_discovery import (
                            flow_may_use_approval_status,
                        )
                        from preloop.services.sensitive_data.policy_store import (
                            SensitiveDataPolicyError,
                        )
                        from sqlalchemy.exc import SQLAlchemyError

                        try:
                            approval_status = flow_may_use_approval_status(
                                db,
                                user_context,
                                allowed=flow_allowed_tool_names(
                                    user_context.allowed_flow_tools, user_context
                                ),
                                configs=visible,
                                account_meta=meta,
                                proxied_names={
                                    tool.exposed_name for _, tool in proxied
                                },
                            )
                        except (SQLAlchemyError, SensitiveDataPolicyError, ValueError):
                            # Discovery optimization must not lose replay or
                            # already-loaded external tools on a policy outage.
                            logger.warning(
                                "Approval discovery unavailable; retaining replay tool"
                            )
                    # Describe the tools here, not on the event loop. Every
                    # form is kept, so an unchanged tool costs one lookup.
                    usable, invalid, failures = [], 0, 0
                    shown: dict[str, Tool] = {}
                    for pair in proxied:
                        tool = pair[1]
                        if not is_valid_mcp_tool_name(tool.exposed_name):
                            invalid += 1
                        elif not _wrapper_can_be_built(tool):
                            failures += 1
                        else:
                            usable.append(pair)
                            shown[tool.exposed_name] = tool.advertised(
                                modes.get((False, tool.exposed_name)) if modes else None
                            )
                    if invalid or failures:
                        logger.warning(
                            "Proxied tools left out: invalid_names=%d "
                            "wrapper_failures=%d",
                            invalid,
                            failures,
                        )
                    return usable, shown, modes, enabled, meta, approval_status
                finally:
                    db.close()

            logger.debug("Fetching DB metadata for list_tools...")
            loop = asyncio.get_event_loop()
            (
                proxied_tools_data,
                advertised,
                justification_modes,
                builtin_enabled_map,
                account_meta,
                approval_status_available,
            ) = await asyncio.wait_for(
                loop.run_in_executor(None, _fetch_list_tools_metadata),
                timeout=30,
            )
            logger.debug(f"Fetched {len(proxied_tools_data)} proxied tools")

            if surface is not None:
                proxied_tools_data = [
                    pair
                    for pair in proxied_tools_data
                    if surface.allows(pair[0].id, pair[1].name)
                ]

            # Filter after owner and tool-set selection, never falling through
            # to a shadowed server. Internal routing must not contact unrelated
            # providers whenever the caller invokes a tool.
            for owner, entry in proxied_tools_data:
                if _member_listed(owner):
                    member_routes.setdefault(str(owner.id), entry.exposed_name)
            if member_routes and called is None:
                inventories = await asyncio.gather(
                    *(
                        _member_inventory(user_context, server_id, name)
                        for server_id, name in member_routes.items()
                    )
                )
                known = {
                    server_id: inventory
                    for server_id, inventory in zip(
                        member_routes, inventories, strict=True
                    )
                    if inventory is not None
                }
                proxied_tools_data = [
                    (owner, tool)
                    for owner, tool in proxied_tools_data
                    if str(owner.id) not in known or tool.name in known[str(owner.id)]
                ]

            for owner, entry in proxied_tools_data:
                available_tools.append(advertised[entry.exposed_name])
                proxy_server_names[entry.exposed_name] = owner.name
            # Dispatch builds the called tool's wrapper from this entry.
            user_context.mcp_proxied_tools = {
                tool.exposed_name: tool for _, tool in proxied_tools_data
            }
            # Always track the mapping for name translation
            self._proxied_tool_servers.update(
                (tool.exposed_name, str(owner.id)) for owner, tool in proxied_tools_data
            )
            self._proxied_tool_server_names.update(proxy_server_names)

        except Exception as e:
            logger.error(f"Error loading proxied tools: {type(e).__name__}")
            if (
                discovery
                or getattr(user_context, "code_mode", False) is True
                or surface is not None
                or self._restricted_protocol()
            ):
                return []
            # Continue with just default tools

        # ── Enforce builtin tool enable/disable configuration ────────────
        # A builtin tool is exposed only if:
        #   - an explicit ToolConfiguration row enables it, or
        #   - no config row exists AND its metadata does not default-disable it.
        # Ordinary preset flows opt in via their explicit allow-list. A promoted
        # script must still have its current account grants at each use.
        # A proxied tool can have the same spelling as an opt-in builtin.
        builtin_ids = {id(tool) for tool in filtered_tools}
        available_tools = [
            t
            for t in available_tools
            if id(t) not in builtin_ids
            or t.name not in MANAGEMENT_NAMES
            or builtin_enabled_map.get(t.name) is True
        ]
        if (
            user_context.allowed_flow_tools is None
            or surface is not None
            or getattr(user_context, "code_mode", False) is True
        ):
            subject_context = {
                **oauth_subject(user_context),
                "api_key_id": user_context.api_key_id,
                "managed_agent_id": getattr(user_context, "managed_agent_id", None),
            }
            before_count = len(available_tools)
            enabled_filtered = []
            for tool in available_tools:
                meta = builtin_meta.get(tool.name) if id(tool) in builtin_ids else None
                if meta is None:
                    # Not a builtin tool (proxied); handled elsewhere
                    enabled_filtered.append(tool)
                    continue
                explicit = builtin_enabled_map.get(tool.name)
                if explicit is not None:
                    if explicit:
                        enabled_filtered.append(tool)
                    else:
                        logger.debug(
                            f"Skipping builtin tool '{tool.name}' "
                            "(disabled by tool configuration)"
                        )
                elif meta.get("default_enabled", True):
                    enabled_filtered.append(tool)
                elif _policy_enables_deprecated_alias(
                    account_meta,
                    tool_name=tool.name,
                    subject_context=subject_context,
                ):
                    enabled_filtered.append(tool)
                else:
                    logger.debug(
                        f"Skipping builtin tool '{tool.name}' "
                        "(default-disabled, no explicit enable configured)"
                    )
            available_tools = enabled_filtered
            if before_count != len(available_tools):
                logger.debug(
                    f"Builtin enable/disable filter removed "
                    f"{before_count - len(available_tools)} tools"
                )

        # SECURITY: Enforce flow-specific tool restrictions if present
        # This provides defense-in-depth: even if an agent is compromised,
        # it cannot call tools outside the flow's allowed list
        if user_context.allowed_flow_tools is not None:
            original_count = len(available_tools)
            allowed = flow_allowed_tool_names(
                user_context.allowed_flow_tools, user_context
            )
            if allowed and approval_status_available:
                # A flow whose allowed tool is gated by an approval workflow
                # is parked and resumed; the resumed run needs this tool to
                # execute the approved call (it refuses tools outside the
                # allow-list, see initialize_mcp.get_approval_status).
                from preloop.services.approval_park import APPROVAL_STATUS_TOOL

                # A same-named upstream operation never inherits this exception.
                if any(
                    id(tool) in builtin_ids and tool.name == APPROVAL_STATUS_TOOL
                    for tool in available_tools
                ):
                    allowed.add(APPROVAL_STATUS_TOOL)
            available_tools = [tool for tool in available_tools if tool.name in allowed]
            logger.debug(
                f"Flow execution restriction: filtered {original_count} tools down to "
                f"{len(available_tools)} allowed tools for flow execution "
                f"{user_context.flow_execution_id}"
            )

        # Restricted runtimes previously saw only proxies. Preserve an explicit
        # grant with the same name and keep its approvals inline.
        if self._restricted_protocol() and "get_approval_status" in proxy_server_names:
            available_tools = [
                tool for tool in available_tools if id(tool) not in builtin_ids
            ]

        # A visible builtin owns its name even when a proxy wrapper was
        # registered earlier for this account or another caller.
        builtin_names = {
            tool.name for tool in available_tools if id(tool) in builtin_ids
        }
        available_tools = [
            tool
            for tool in available_tools
            if id(tool) in builtin_ids or tool.name not in builtin_names
        ]

        # ── Inject justification parameter based on ToolConfiguration ────
        # External tools already carry theirs.
        try:
            modified_tools = []
            for tool in available_tools:
                j_mode = (
                    justification_modes.get((True, tool.name))
                    if tool.name in builtin_names
                    else None
                )
                if j_mode:
                    tool = tool.model_copy(
                        update={
                            "parameters": apply_justification_to_schema(
                                tool.parameters, j_mode
                            )
                        }
                    )
                modified_tools.append(tool)

            available_tools = modified_tools
        except Exception as e:
            logger.error(
                f"Error injecting justification parameters: {type(e).__name__}"
            )

        # ── Apply subject governance to filter out disabled tools ─────────
        try:
            subject_context = {
                **oauth_subject(user_context),
                "api_key_id": user_context.api_key_id,
                "flow_id": getattr(user_context, "flow_id", None),
                "managed_agent_id": getattr(user_context, "managed_agent_id", None),
            }

            enabled = tool_enabled_check(account_meta, subject_context=subject_context)
            available_tools = [tool for tool in available_tools if enabled(tool.name)]

        except Exception as e:
            logger.error(
                f"Error filtering tools through subject governance: {type(e).__name__}"
            )
            if (
                discovery
                or getattr(user_context, "code_mode", False) is True
                or surface is not None
                or self._restricted_protocol()
            ):
                return []

        if self._restricted_protocol() and not any(
            tool.name not in builtin_names for tool in available_tools
        ):
            return []

        available_tools = self._ask_user_variant(
            user_context, available_tools, account_meta, builtin_names
        )
        user_context.mcp_proxy_server_names = {
            tool.name: proxy_server_names[tool.name]
            for tool in available_tools
            if tool.name not in builtin_names
        }
        logger.info(
            "Built MCP catalogue: total=%d proxied=%d",
            len(available_tools),
            len(user_context.mcp_proxy_server_names),
        )
        # A dispatch catalogue describes only the called tool completely and is
        # not filtered by member inventories, so nothing else may reuse it.
        user_context.mcp_catalogue_use = (
            (called,) if called is not None or member_routes else None
        )
        user_context.mcp_tools_cache = available_tools
        return await self._hide_ask_user_for_bridge(user_context, available_tools)

    @staticmethod
    def _ask_user_variant(
        user_context: UserContext,
        tools: list[Tool],
        account_meta: Any,
        builtin_names: set[str],
    ) -> list[Tool]:
        """Show ``ask_user`` with or without the human-item parameters."""
        from preloop.services.human_items import (
            ask_user_tool_variant,
            human_items_enabled,
        )

        flagged = human_items_enabled(account_meta)
        user_context.human_items_enabled = flagged
        return [
            ask_user_tool_variant(tool, flagged=flagged)
            if tool.name == "ask_user" and "ask_user" in builtin_names
            else tool
            for tool in tools
        ]

    async def _hide_ask_user_for_bridge(
        self, user_context: UserContext, tools: list[Tool]
    ) -> list[Tool]:
        """Omit ``ask_user`` for the CLI bridge of a flagged account.

        The bridge offers its own ``ask_user`` (a terminal dialog plus the
        item in Preloop). Requests without the header keep the tool, and
        ``call_tool`` is untouched.
        """
        if "ask_user" in (user_context.mcp_proxy_server_names or {}) or not any(
            tool.name == "ask_user" for tool in tools
        ):
            return tools
        from fastmcp.server.dependencies import get_http_headers

        from preloop.services.human_items import (
            account_meta,
            bridge_requested,
            human_items_enabled,
        )

        try:
            headers = get_http_headers()
        except Exception:  # noqa: BLE001 - no HTTP request, no bridge
            return tools
        if not bridge_requested(headers):
            return tools
        flagged = getattr(user_context, "human_items_enabled", None)
        if flagged is None:
            meta = await asyncio.get_event_loop().run_in_executor(
                None, account_meta, user_context.account_id
            )
            flagged = human_items_enabled(meta)
            user_context.human_items_enabled = flagged
        if not flagged:
            return tools
        return [tool for tool in tools if tool.name != "ask_user"]

    def _get_current_user_context(self) -> Optional[UserContext]:
        """Get the current user context for this request.

        This calls the user context provider function that was registered
        via set_user_context_provider().

        Returns:
            UserContext if available, None otherwise
        """
        if not self._user_context_provider:
            logger.warning("No user context provider registered")
            return None

        try:
            context = self._user_context_provider()
            if context:
                logger.debug(f"Got user context: {context.username}")
            else:
                logger.warning("User context provider returned None")
            return context
        except Exception as e:
            logger.error(f"Error getting user context: {type(e).__name__}")
            return None

    def _ensure_proxied_wrapper(
        self, account_id: str, tool: Optional[CatalogueTool]
    ) -> None:
        """Generate the call wrapper of one tool, or renew an outdated one.

        The wrapper's signature is what FastMCP validates calls against, so one
        built before a rescan would reject the fields the list now advertises.

        Args:
            account_id: Account the tool was listed for.
            tool: Its catalogue entry. None leaves the registry alone.
        """
        if tool is None:
            return
        internal_name = f"account_{account_id.replace('-', '_')}_{tool.exposed_name}"
        if (
            internal_name in self._registered_proxied_tools
            and self._proxied_schema_fingerprints.get(internal_name) == tool.fingerprint
        ):
            return
        wrapper = self._create_proxied_tool_wrapper(
            tool_name=tool.exposed_name,
            account_id=account_id,
            description=tool.description or "",
            input_schema=tool.input_schema,
        )
        if wrapper is None:
            return
        self._proxied_provider.tool()(wrapper)
        self._registered_proxied_tools.add(internal_name)
        self._proxied_schema_fingerprints[internal_name] = tool.fingerprint
        self._proxied_schema_fields[internal_name] = _schema_fields(tool.input_schema)

    async def _ensure_replay_wrapper(
        self, account_id: str, client_name: str
    ) -> dict[str, Any] | None:
        """Prepare the wrapper of an approved call that may predate this process.

        Args:
            account_id: Account that owns the approval.
            client_name: Exposed tool name stored with it.
        """
        caller = self._get_current_user_context()
        listed = (
            getattr(caller, "mcp_proxied_tools", None)
            if getattr(caller, "account_id", None) == account_id
            else None
        )
        tool = (listed or {}).get(client_name)
        if tool is None:

            def find() -> tuple[Any, CatalogueTool] | None:
                db = next(get_db())
                try:
                    return next(
                        (
                            pair
                            for pair in catalogue_store.get(db, account_id).enabled
                            if pair[1].exposed_name == client_name
                            and runner_mcp.can_use(pair[0], caller)
                        ),
                        None,
                    )
                finally:
                    db.close()

            try:
                found = await asyncio.to_thread(find)
            except Exception as error:
                logger.warning("Approved tool lookup failed: %s", type(error).__name__)
                return
            if found is None or not _wrapper_can_be_built(found[1]):
                return
            owner, tool = found
            self._proxied_tool_servers[client_name] = str(owner.id)
            self._proxied_tool_server_names[client_name] = owner.name
        self._ensure_proxied_wrapper(account_id, tool)
        return tool.input_schema if isinstance(tool.input_schema, dict) else None

    def _create_proxied_tool_wrapper(
        self,
        tool_name: str,
        account_id: str,
        description: str,
        input_schema: dict,
    ) -> Optional[Callable[..., Any]]:
        """Factory to create wrapper functions for proxied tools with approval and streaming.

        Creates a function with explicit parameters based on the input_schema.
        FastMCP doesn't support **kwargs, so we need to build the function dynamically.

        Args:
            tool_name: Name of the tool. The serving MCP server is resolved
                from ``(account_id, tool_name)`` on every call, never bound
                here, so a recreated server is picked up without a restart.
            account_id: Owner account ID
            description: Tool description
            input_schema: Tool input schema (JSON Schema)

        Returns:
            Async wrapper function with Context support and explicit parameters,
            or ``None`` if *tool_name* is unsupported.
        """
        from fastmcp import Context

        if not is_valid_mcp_tool_name(tool_name):
            logger.warning(
                "Skipping proxied tool wrapper for unsupported tool name %r",
                tool_name,
            )
            return None

        # Match the FastMCP registration key for argument alias lookup.
        safe_account_id = account_id.replace("-", "_")
        internal_name = f"account_{safe_account_id}_{tool_name}"

        params_str, param_names = _wrapper_signature(tool_name, input_schema)

        # Only the validated signature is interpolated into the source.
        # The exposed tool name is passed through the execution namespace.
        wrapper_code = f"""
async def proxied_tool_wrapper({params_str}):
    import asyncio
    # DEBUG: Log Context availability
    logger.info(f"[WRAPPER] {{tool_name}} called with Context: {{ctx is not None}}")
    if ctx:
        logger.info(f"[WRAPPER] Context type: {{type(ctx)}}, has report_progress: {{hasattr(ctx, 'report_progress')}}")

    # SECURITY CHECK: Verify caller owns this tool
    user_context = self._get_current_user_context()
    if not user_context or user_context.account_id != account_id:
        logger.warning(
            f"Security violation: User {{user_context.account_id if user_context else 'None'}} "
            f"attempted to call tool '{{tool_name}}' owned by {{account_id}}"
        )
        return _wrapper_tool_error(
            "Access denied: Tool not available", status="refused"
        )

    # Collect all arguments. ``param_names`` is ``(alias, original)``.
    arguments = {{}}
    for param_name in param_names:
        value = locals().get(param_name[0])
        if value is not None:
            arguments[param_name[1]] = value

    # Read justification from context var — _call_tool() already stripped it
    # from arguments and stored it in _justification_var.
    from preloop.services.dynamic_fastmcp import _justification_var
    justification = _justification_var.get(None)

    from preloop.services.external_approval import scope_replay
    snapshot = _grant_dispatch_var.get(None)
    if snapshot is None or snapshot.account_id != account_id or snapshot.tool_name != tool_name:
        try:
            if scope_replay.get() or getattr(user_context, "credential_type", "legacy") == "restricted_runtime":
                snapshot, grant = await _prepare_grant_dispatch(account_id, tool_name, introspect=False, caller=user_context)
            else:
                snapshot, grant = await _prepare_grant_dispatch(account_id, tool_name, caller=user_context)
        except SignInRequiredError as error:
            await asyncio.to_thread(self._record_attributed_refusal, tool_name, arguments, str(error), upstream_identity=error.identity)
            result = _wrapper_tool_error(str(error), status="refused")
            result.structured_content = error.details
            return result
        except Exception:
            await _record_grant_denial(account_id, tool_name,
                GrantResult(grant_introspector._unavailable(), "introspection_unavailable"),
                user_id=user_context.user_id, user_context=user_context,
                correlation_id=_correlation_id_var.get(None))
            return _wrapper_tool_error("Access denied: introspection_unavailable", status="refused")
        if grant is not None:
            _grant_binding_var.set(deepcopy(grant.binding))
        if grant is not None and grant.deny_reason:
            await _record_grant_denial(account_id, tool_name, grant, user_id=user_context.user_id,
                                user_context=user_context, snapshot=snapshot, correlation_id=_correlation_id_var.get(None))
            return _wrapper_tool_error(f"Access denied: {{grant.deny_reason}}", status="refused")
    if snapshot is None:
        return _wrapper_tool_error("Access denied: no active MCP server provides this tool", status="refused")

    if denial := await self._tool_set_refusal(user_context, tool_name, snapshot,arguments=arguments):
        return _wrapper_tool_error(denial, status="refused")
    from preloop.services.dynamic_fastmcp import _approved_mcp_route, _approved_identity
    approved_route = _approved_mcp_route.get()
    if approved_route is not None and not matches_approval(snapshot.identity, _approved_identity.get()):
        return _wrapper_tool_error("Access denied: approved upstream identity changed", status="refused")
    if approved_route is not None and (
        snapshot.client_config["server_id"] != approved_route[0]
        or approved_route[1] is not None and snapshot.upstream_name != approved_route[1]
    ):
        return _wrapper_tool_error("Access denied: approved MCP route changed", status="refused")
    if getattr(user_context, "credential_type", "legacy") == "restricted_runtime":
        denial = await self._grant_dispatch_denial(snapshot, user_context)
    else:
        denial = None
    if denial:
        return _wrapper_tool_error(denial, status="refused")

    _grant_dispatch_var.set(snapshot)
    # Check approval with streaming (we have Context!)
    # The workflow_id may have been set by _call_tool() after evaluating access rules.
    from preloop.services.approval_helper import require_approval
    rule_workflow_id = _rule_workflow_id_var.get(None)
    corr_id = _correlation_id_var.get(None)

    approved, error = await require_approval(
        tool_name=tool_name,
        tool_source="mcp",
        account_id=account_id,
        arguments=arguments,
        ctx=ctx,
        workflow_id=rule_workflow_id,
        correlation_id=corr_id,
        justification=justification,
        server_name=snapshot.server_name,
        mcp_server_id=snapshot.client_config["server_id"],
        upstream_name=snapshot.upstream_name,
    )

    if not approved:
        return _wrapper_tool_error(error, status="refused")

    denial = await self._grant_dispatch_denial(snapshot, user_context, **({{"force": True}} if scope_replay.get() else {{}}))
    if denial:
        return _wrapper_tool_error(denial, status="refused")

    # Call external MCP server
    try:
        server_id = snapshot.client_config["server_id"]
        server_name = snapshot.server_name
        upstream_name = snapshot.upstream_name
        client_pool = get_mcp_client_pool()
        client = await client_pool.get_client(**snapshot.client_config)

        # Approval and connection setup may outlive the initial halt check.
        denial = await self._halt_dispatch_denial(account_id)
        if denial:
            return _wrapper_tool_error(denial, status="refused")
        denial = await self._grant_dispatch_denial(snapshot, user_context)
        if denial:
            return _wrapper_tool_error(denial, status="refused")
        # Call tool on external server
        result = await self._call_upstream_with_approval(
            client, snapshot, user_context, arguments, ctx=ctx, correlation_id=corr_id
        )
        if isinstance(result, ToolResult):
            return result
        try:
            await self._observe_mcp_dispatch(snapshot, user_context)
        except Exception as observation_error:
            logger.warning(
                "Safe MCP observation could not be scheduled (%s)",
                type(observation_error).__name__,
            )
        # Keep isError/structuredContent before filters rebuild the list.
        upstream = result
        logger.info(
            f"Tool {{tool_name}} returned from external server "
            f"(is_error={{getattr(upstream, 'is_error', False)}})"
        )
        # Keep the raw content list for the outer call_tool finally
        # (browser_step derivation). Filters and the string conversion
        # below only shape what the agent receives.
        _proxied_raw_result_var.set(result)

        # Apply operator-configured output filters BEFORE the result
        # reaches the agent, stripping unused fields to save context tokens.
        if isinstance(result, list):
            result = apply_output_filters(
                result,
                account_id=account_id,
                tool_name=tool_name,
                server_name=server_name,
                managed_agent_id=getattr(
                    user_context, "managed_agent_id", None
                ),
            )

        # Convert result to string; forward isError/structuredContent.
        # Typed results are forwarded as blocks, so skip str() on base64
        # payloads that would be thrown away.
        if _has_typed_content(result):
            text = ""
        elif isinstance(result, list):
            text = "\\n".join(
                item.text if hasattr(item, "text") else str(item)
                for item in result
            )
        else:
            text = str(result)
        return _proxied_upstream_result(
            text, upstream, result if isinstance(result, list) else None
        )

    except Exception as e:
        from preloop.services.mcp_client_pool import (
            _unwrap_exception_group,
            is_mcp_unavailable_error,
            MCPAuthenticationError,
            MCPToolOutcomeUnknownError,
            MCPDiscoveryUnavailableError,
            MCPReadOnlyCallError,
            MCPReadValidationError,
            MCPToolNotAdvertisedError,
        )

        cause = _unwrap_exception_group(e)
        server_label = snapshot.server_name
        server_kind = "API" if snapshot.client_config.get("transport") == "rest-api" else "MCP server"
        if isinstance(cause, MCPAuthenticationError) and cause.status_code in (401, 403):
            logger.warning(
                "Upstream MCP authorization rejected: status=%s dispatched=%s correlation_id=%s",
                cause.status_code, cause.dispatched, corr_id,
            )
        else:
            logger.error(
                "Error executing proxied tool %s: error_type=%s",
                tool_name, type(cause).__name__,
            )
        if isinstance(cause, MCPReadOnlyCallError):
            cause = MCPReadOnlyCallError(tool_name)
        if isinstance(cause, MCPToolNotAdvertisedError):
            cause = MCPToolNotAdvertisedError(
                f"Your {{server_label}} sign-in does not include this tool."
            )
        unavailable = is_mcp_unavailable_error(cause)
        outcome = _proxied_exception_outcome(
            cause, server_id=None if snapshot.identity.get("connection_id") else locals().get("server_id"), unavailable=unavailable
        )
        if getattr(cause, "status_code", None) == 401 and (
            snapshot.identity.get("assignment_id") or
            (snapshot.identity.get("mode") == "member" and snapshot.identity.get("connection_id"))
        ):
            error = SignInRequiredError(snapshot.client_config["server_id"], server_label,
                reason="reconnect_required", **machine_recovery(snapshot.identity, user_context))
            result = _wrapper_tool_error(str(error), status=outcome)
            result.structured_content = error.details
            return result
        if isinstance(cause, (
            MCPDiscoveryUnavailableError, MCPToolOutcomeUnknownError, MCPReadOnlyCallError,
            MCPReadValidationError, MCPToolNotAdvertisedError
        )):
            return _wrapper_tool_error(str(cause), status=outcome)
        from preloop.services.external_approval import scope_refusal_detail
        refusal = scope_refusal_detail(cause)
        if refusal is not None:
            return _wrapper_tool_error(refusal.reason, status=outcome)
        if unavailable:
            return _wrapper_tool_error(
                f"The '{{server_label}}' {{server_kind}} is temporarily unavailable, so the "
                f"'{{tool_name}}' tool could not run. Please retry in a moment; if it "
                f"keeps happening the server may be down.",
                status=outcome,
            )
        return _wrapper_tool_error(
            f"Error executing tool '{{tool_name}}': {{cause}}",
            status=outcome,
        )
"""

        # Create local namespace with required variables. Keys must match
        # ``_WRAPPER_NAMESPACE_KEYS`` so the identifier guard cannot drift.
        namespace_values = {
            "self": self,
            "account_id": account_id,
            "tool_name": tool_name,
            "_resolve_proxied_tool_server": _resolve_proxied_tool_server,
            "_upstream_tool_name": _upstream_tool_name,
            "ToolResult": ToolResult,
            "_grant_dispatch_var": _grant_dispatch_var,
            "_grant_binding_var": _grant_binding_var,
            "deepcopy": deepcopy,
            "_prepare_grant_dispatch": _prepare_grant_dispatch,
            "_record_grant_denial": _record_grant_denial,
            "GrantResult": GrantResult,
            "SignInRequiredError": SignInRequiredError,
            "matches_approval": matches_approval,
            "machine_recovery": machine_recovery,
            "grant_introspector": grant_introspector,
            "param_names": param_names,
            "logger": logger,
            "get_db": get_db,
            "crud_mcp_server": crud_mcp_server,
            "get_mcp_client_pool": get_mcp_client_pool,
            "apply_output_filters": apply_output_filters,
            "Optional": Optional,
            "Union": Union,
            "Any": Any,
            "List": List,
            "Dict": Dict,
            "Context": Context,
            "_rule_workflow_id_var": _rule_workflow_id_var,
            "_correlation_id_var": _correlation_id_var,
            "_has_typed_content": _has_typed_content,
            "_proxied_raw_result_var": _proxied_raw_result_var,
            "_wrapper_tool_error": _wrapper_tool_error,
            "_proxied_upstream_result": _proxied_upstream_result,
            "_proxied_exception_outcome": _proxied_exception_outcome,
        }
        if namespace_values.keys() != set(_WRAPPER_NAMESPACE_KEYS):
            raise RuntimeError(
                "wrapper namespace values must match _WRAPPER_NAMESPACE_KEYS"
            )
        namespace = {key: namespace_values[key] for key in _WRAPPER_NAMESPACE_KEYS}

        # Execute the code to create the function
        exec(wrapper_code, namespace)
        wrapper = namespace["proxied_tool_wrapper"]

        # FastMCP uses the function name as the registration key.
        wrapper.__name__ = internal_name
        wrapper.__doc__ = description
        # Store original name and owner for reference
        wrapper._display_name = tool_name  # type: ignore
        wrapper._account_id = account_id  # type: ignore
        original_to_alias = {original: alias for alias, original in param_names}
        self._proxied_param_aliases[internal_name] = original_to_alias

        return wrapper

    def _remap_wrapper_arguments(
        self, internal_name: str, arguments: Optional[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """Rewrite client keys to generated aliases before FastMCP dispatch.

        When both an original key and its alias are present, the original
        key's value wins so a stray alias cannot replace the in-spec value.
        Remapping an already-aliased dict is a no-op (idempotent).

        Args:
            internal_name: Registered wrapper name (``account_<id>_<tool>``).
            arguments: Client-facing ``tools/call`` arguments.

        Returns:
            Arguments keyed by wrapper parameter names, or *arguments* when
            no alias map exists.
        """
        aliases = self._proxied_param_aliases.get(internal_name)
        if not arguments or not aliases:
            return arguments
        mapped: Dict[str, Any] = {}
        originals_applied: set[str] = set()
        for key, value in arguments.items():
            target = aliases.get(key, key)
            if target != key:
                mapped[target] = value
                originals_applied.add(target)
                continue
            if target in originals_applied:
                continue
            mapped[target] = value
        return mapped

    async def _code_catalog(
        self, effects: dict[tuple[str | None, str], str]
    ) -> CodeCatalog:
        """Rebuild the caller's full filtered catalog before each Code Mode RPC."""
        caller = self._get_current_user_context()
        if (
            caller is None
            or caller.code_mode is not True
            or not self._api_key_scope_allowed("mcp:read")
            or _invocation_catalogue.get() is not None
        ):
            raise PermissionError("Code Mode unavailable")
        caller.mcp_tools_cache = None
        caller.mcp_catalogue_use = None
        caller.mcp_proxy_server_names = None
        caller.mcp_proxied_tools = None
        visible = list(await super().list_tools(run_middleware=True))
        return CodeCatalog.build(
            caller, visible, builtin_server=BUILTIN_SERVER_NAME, effects=effects
        )

    async def _invocation_tools(self, name: str) -> list[Tool]:
        """Get canonical tools for dispatch, including on the discovery endpoint."""
        token = _invocation_catalogue.set(name)
        try:
            return await self.list_tools()
        finally:
            _invocation_catalogue.reset(token)

    async def call_tool(
        self,
        name: str,
        arguments: dict | None = None,
        *,
        version=None,
        run_middleware: bool = True,
        _code_child: tuple[CodeEntry, str] | None = None,
    ):
        """Override tool execution for access validation and name translation.

        This is called by FastMCP's protocol handler before executing a tool.
        We check if the user has access to the requested tool, then translate
        the tool name if it's a proxied tool (client name -> internal name).

        Approval is now handled at the function level (in tool implementations)
        for both builtin and proxied tools, allowing streaming progress updates.

        Args:
            name: Name of the tool
            arguments: Arguments derived from FastMCP
            version: Optional Tool Version
            run_middleware: Whether to run middleware

        Returns:
            ToolResult from tool execution
        """
        arguments = arguments or {}

        # Unwrap once, before any policy, justification or audit decisions.
        # FastMCP re-entry and translated proxy names are already dispatched.
        caller = self._get_current_user_context()
        if (
            run_middleware
            and getattr(caller, "code_mode", False) is True
            and _code_child is None
            and not _is_proxy_translation_var.get(False)
        ):
            return await mcp_code_gateway.handle(self, caller, name, arguments)
        discovery = (
            run_middleware
            and caller is not None
            and getattr(caller, "discovery_mode", False) is True
            and not _is_proxy_translation_var.get(False)
        )
        search = None
        if discovery:
            try:
                if name == "search_tools":
                    search = SearchTools.model_validate(arguments)
                elif name == "call_tool":
                    target = CallTool.model_validate(arguments)
                    name, arguments = target.name, target.arguments
                else:
                    return _tool_error_result(
                        "Use search_tools or call_tool on this endpoint"
                    )
            except ValidationError:
                return _tool_error_result(f"Invalid arguments for {name}")

        invocation_tools = None
        if (
            run_middleware
            and caller is not None
            and getattr(caller, "prefix_builtin_tools", False) is True
            and name.startswith("preloop_")
            and not _is_proxy_translation_var.get(False)
        ):
            invocation_tools = await self._invocation_tools(name)
            name = _builtin_aliases(caller, invocation_tools).get(name, name)

        from preloop.services.approval_wake import secret_url

        token = None
        if run_middleware and name == "get_approval_status":
            arguments = dict(arguments)
            value = arguments.pop("wake_url", None)
            if value is not None and not isinstance(value, str):
                return _tool_error_result("Invalid wake_url")
            token = secret_url.set(value)
        try:
            return await self._dispatch_tool(
                name,
                arguments,
                version,
                run_middleware,
                _code_child,
                caller,
                discovery,
                search,
                invocation_tools,
            )
        finally:
            if token is not None:
                secret_url.reset(token)

    async def _dispatch_tool(
        self,
        name: str,
        arguments: dict,
        version: Any,
        run_middleware: bool,
        _code_child: tuple[CodeEntry, str] | None,
        caller: Any,
        discovery: bool,
        search: SearchTools | None,
        invocation_tools: list[Tool] | None,
    ) -> Any:
        """Authorize, audit and dispatch a canonical tool call."""
        # Check even on FastMCP re-entry and approval replay. Scope grants do
        # not replace the account, tool, runtime or policy checks below.
        # A bridge read needs only read authority. The broker additionally
        # checks write authority for every operation with a mutating class.
        bridge_read = (
            name in BRIDGE_SCHEMAS
            and self.management_bridge is not None
            and self._api_key_scope_allowed("mcp:read")
        )
        if not bridge_read and not self._api_key_scope_allowed("mcp:write"):
            denial = "Access denied: API key requires mcp:write"
            self._record_attributed_refusal(name, arguments, denial)
            return _tool_error_result(denial)

        if search is not None and caller is not None:
            if not self._api_key_scope_allowed("mcp:read"):
                return _tool_error_result("Access denied: API key requires mcp:read")
            # FastMCP applies list middleware and re-enters list_tools with
            # run_middleware=False, just like a direct catalogue request.
            visible = list(await super().list_tools(run_middleware=True))
            servers = caller.mcp_proxy_server_names or {}
            if caller.prefix_builtin_tools:
                aliases = _builtin_aliases(caller, visible)
                servers = {
                    name: label
                    for name, label in servers.items()
                    if name not in aliases
                }
            return await asyncio.to_thread(
                search_tools,
                search,
                _public_tools(caller, visible),
                servers,
                BUILTIN_SERVER_NAME,
            )

        # FastMCP's middleware re-enters this override with
        # run_middleware=False after the outer call has already authorized
        # and will record the outcome. Running this body again records a
        # second succeeded row for one client request (the timeline shows
        # every MCP call twice, ~10ms apart).
        caller = self._get_current_user_context()
        if (
            getattr(caller, "builtin_agent", False) is True
            and name not in BRIDGE_SCHEMAS
        ):
            return _tool_error_result("This tool is unavailable to the Preloop agent.")
        if not run_middleware:
            dispatch_arguments = (
                self._remap_wrapper_arguments(name, arguments)
                if name in self._registered_proxied_tools
                else arguments
            )
            return await super().call_tool(
                name,
                dispatch_arguments,
                version=version,
                run_middleware=False,
            )

        supplied = arguments.pop("justification", None)
        justification = (
            supplied if isinstance(supplied, str) and supplied.strip() else None
        )
        if not _is_proxy_translation_var.get(False):
            _justification_var.set(justification)
        logger.info(f"!!! call_tool called for tool: {name} !!!")

        # ── Internal proxied tool name re-entry ─────────────────────────
        # When we translate a client-facing proxied tool name to its internal
        # `account_<id>_<tool>` form below and call ``super().call_tool``,
        # FastMCP's tool dispatch re-enters this override with the internal
        # name. The access checks, justification/policy evaluation, and audit
        # logging here are scoped to the user-visible tool name and were
        # already performed on the first entry, so we shortcut directly to
        # the FastMCP base implementation. The dynamically-registered wrapper
        # (see ``_create_proxied_tool_wrapper``) still enforces account-level
        # ownership before dispatching to the upstream MCP server.
        if name in self._registered_proxied_tools:
            if not _is_proxy_translation_var.get(False):
                logger.warning(
                    f"Blocked direct invocation of internal proxied tool name: {name}"
                )
                denial = (
                    f"Access denied: Cannot invoke internal tool name '{name}' directly"
                )
                await asyncio.to_thread(
                    self._record_attributed_refusal, name, arguments, denial
                )
                return _tool_error_result(denial)

            logger.info(
                f"Internal proxied tool re-entry: {name} (skipping duplicate checks)"
            )
            return await super().call_tool(
                name,
                self._remap_wrapper_arguments(name, arguments),
                version=version,
                run_middleware=run_middleware,
            )

        _grant_dispatch_var.set(None)
        _grant_binding_var.set(None)
        grant_binding = None

        # Get current user context before allocating a correlation id so a
        # missing-context return cannot leave the context var set.
        user_context = self._get_current_user_context()
        if not user_context:
            logger.warning("No user context available for tool call")
            return _tool_error_result("Error: No user context available")

        if denial := await self._tool_set_refusal(
            user_context, name, consider_builtin=True
        ):
            if user_context.tool_set_unavailable is True:
                from mcp import MCPError

                raise MCPError(code=-32004, message="Tool set unavailable")
            return _tool_error_result(denial)

        if (
            isinstance(getattr(user_context, "oauth_client_id", None), str)
            and user_context.user_id
        ):
            from preloop.services.mcp_client_usage import record_client_use

            await asyncio.to_thread(
                record_client_use,
                str(user_context.account_id),
                str(user_context.user_id),
                user_context.oauth_client_id,
                tool_calls=1,
            )

        # Generate the correlation id before any check that can refuse the
        # call. Every outcome of this invocation — including a refusal that
        # never reaches the tool — must share one id so the usage row and the
        # audit trail can be joined.
        correlation_id = _code_child[1] if _code_child else str(uuid.uuid4())
        _correlation_id_var.set(correlation_id)
        _tool_outcome_var.set(None)
        scope_server_name = self._catalogue_server_name(user_context, name)

        async def _refuse(
            text: str, identity: dict[str, str] | None = None
        ) -> ToolResult:
            """Record a refused call (usage and audit rows), return its error."""
            mcp_code_gateway.refuse_script()
            refusal = "Code Mode operation refused" if _code_child else text
            audit_fields = await asyncio.to_thread(
                self._audit_refused_tool_call,
                user_context,
                client_tool_name=name,
                arguments=None if _code_child else arguments,
                reason=refusal,
                correlation_id=correlation_id,
                grant=grant_binding,
                server_name=scope_server_name,
                upstream_identity=identity
                or (
                    _grant_dispatch_var.get().identity
                    if _grant_dispatch_var.get()
                    else None
                ),
            )
            _grant_dispatch_var.set(None)
            _grant_binding_var.set(None)
            try:
                await asyncio.to_thread(
                    self._persist_tool_call_activity,
                    user_context,
                    tool_name=name,
                    client_tool_name=name,
                    server_name=scope_server_name,
                    status=TOOL_CALL_STATUS_REFUSED,
                    audit_fields=audit_fields,
                    summary=refusal,
                    arguments=None if _code_child else arguments,
                    correlation_id=correlation_id,
                )
            except Exception as exc:  # pragma: no cover - best effort only
                logger.debug(
                    "Failed to persist refused tool call '%s': %s",
                    name,
                    type(exc).__name__,
                )
            _correlation_id_var.set(None)
            _tool_outcome_var.set(None)
            return _tool_error_result(text)

        # ── Account kill switch (#157) ───────────────────────────────────
        # One account-scoped control that halts ALL tool calls. Runs before
        # every other per-call check (justification, enablement, policy) so
        # an emergency stop cannot be shadowed, and also runs on the async
        # post-approval re-execution path (_bypass_approval_var): an
        # approval granted before (or even during) the halt must not let a
        # tool execute while the account is halted.
        try:

            def _check_kill_switch():
                db = next(get_db())
                try:
                    return kill_switch_service.tools_halted(db, user_context.account_id)
                finally:
                    db.close()

            tools_are_halted = await asyncio.wait_for(
                asyncio.get_event_loop().run_in_executor(None, _check_kill_switch),
                timeout=30,
            )
        except Exception as e:
            # SECURITY: fail closed — if halt state cannot be verified,
            # block the call rather than risk executing tools during an
            # emergency.
            logger.error(
                f"Kill-switch check failed for tool '{name}': {type(e).__name__}. Blocking tool call (fail closed)."
            )
            return await _refuse(
                "Error: Unable to verify account halt state "
                f"for tool '{name}'. Please try again."
            )
        if tools_are_halted:
            logger.warning(
                f"Tool '{name}' for user {user_context.username} rejected "
                f"by account kill switch"
            )
            denied_text = kill_switch_service.TOOL_DENIAL_MESSAGE
            if name == "permission_prompt":
                # Claude Code parses this tool's response as its
                # permission behavior schema; a plain string would
                # surface as a confusing parse failure instead of a
                # clean deny.
                denied_text = json.dumps(
                    {
                        "behavior": "deny",
                        "message": kill_switch_service.TOOL_DENIAL_MESSAGE,
                    }
                )
            return await _refuse(denied_text)

        # Use the caller's catalogue to choose the route before applying
        # name-based builtin configuration or translating to a proxy wrapper.
        available_tools = (
            invocation_tools
            if invocation_tools is not None
            else await self._invocation_tools(name)
        )
        listed_tool = next(
            (tool for tool in available_tools if tool.name == name), None
        )
        listed = listed_tool is not None
        if (discovery or _code_child) and not listed:
            # Do not reveal configuration or justification rules for a hidden tool.
            return await _refuse("Access denied: tool is not available")
        proxy_names = user_context.mcp_proxy_server_names
        # A caller-supplied catalogue has no route metadata.
        is_proxied = listed and name in (
            proxy_names if proxy_names is not None else self._proxied_tool_servers
        )
        if _code_child:
            entry = _code_child[0]
            if entry.name != name or is_proxied != (entry.server_id is not None):
                return await _refuse("Code Mode route changed")
        if bridge_read and is_proxied and not self._api_key_scope_allowed("mcp:write"):
            return await _refuse("Access denied: API key requires mcp:write")
        if proxy_names is None:
            proxy_names = self._proxied_tool_server_names
        scope_server_name = proxy_names.get(name) if is_proxied else BUILTIN_SERVER_NAME

        # ── Server-side justification enforcement ─────────────────────────
        # Schema injection alone isn't sufficient — clients can skip
        # validation. Verify server-side that required justifications are
        # actually provided.
        # Skip during async re-execution (_bypass_approval_var=True) because
        # justification was already validated on the original call and is not
        # persisted in tool_args.
        enforce_config = not _bypass_approval_var.get(False)
        # Proxy settings must use the exact server selected for dispatch below.
        if enforce_config and not is_proxied:
            try:

                def _check_tool_config() -> tuple[bool, bool | None]:
                    """Resolve builtin aliases and the account default together."""
                    db = next(get_db())
                    try:
                        configs = crud_tool_configuration.get_multi_by_account(
                            db, account_id=str(user_context.account_id), limit=None
                        )
                        visible = _configs_visible_to_caller(
                            configs, getattr(user_context, "managed_agent_id", None)
                        )
                        builtin_enabled = None
                        for tc in visible:
                            if (
                                tc.tool_source == "builtin"
                                and name in _tool_enabled_override_names(tc.tool_name)
                                and builtin_enabled is not False
                            ):
                                builtin_enabled = bool(tc.is_enabled)
                        if builtin_enabled is False or justification:
                            return False, builtin_enabled
                        account = crud_account.get(db, id=user_context.account_id)
                        modes = resolve_justification_modes(
                            db,
                            user_context,
                            getattr(account, "meta_data", {}) or {},
                            visible,
                            (name,),
                            (),
                        )
                        return modes.get((True, name)) == "required", builtin_enabled
                    finally:
                        db.close()

                (
                    requires_justification,
                    builtin_explicit_enabled,
                ) = await asyncio.wait_for(
                    asyncio.get_event_loop().run_in_executor(None, _check_tool_config),
                    timeout=30,
                )

                # ── Enforce builtin tool enable/disable at call time ──────
                # Mirrors the list_tools filter: a disabled builtin tool must
                # not be invocable by name either. Only ordinary preset flows
                # may opt in through an explicit allow-list alone.
                builtin_call_meta = next(
                    (t for t in BUILTIN_TOOLS if t["name"] == name), None
                )
                if (
                    builtin_call_meta is not None
                    and not is_proxied
                    and (
                        user_context.allowed_flow_tools is None
                        or getattr(user_context, "code_mode", False) is True
                    )
                ):
                    alias_enabled_by_policy = False
                    if (
                        builtin_explicit_enabled is None
                        and name in DEPRECATED_ALIAS_NAMES
                    ):

                        def _alias_account_meta() -> dict:
                            db = next(get_db())
                            try:
                                acc = crud_account.get(db, id=user_context.account_id)
                                meta = getattr(acc, "meta_data", {}) or {}
                                return meta if isinstance(meta, dict) else {}
                            finally:
                                db.close()

                        call_account_meta = await asyncio.wait_for(
                            asyncio.get_event_loop().run_in_executor(
                                None, _alias_account_meta
                            ),
                            timeout=30,
                        )
                        call_subject_context = {
                            **oauth_subject(user_context),
                            "api_key_id": user_context.api_key_id,
                            "managed_agent_id": getattr(
                                user_context, "managed_agent_id", None
                            ),
                        }
                        alias_enabled_by_policy = _policy_enables_deprecated_alias(
                            call_account_meta,
                            tool_name=name,
                            subject_context=call_subject_context,
                        )
                    is_disabled = builtin_explicit_enabled is False or (
                        builtin_explicit_enabled is None
                        and not builtin_call_meta.get("default_enabled", True)
                        and not alias_enabled_by_policy
                    )
                    if is_disabled:
                        logger.warning(f"Blocked call to disabled builtin tool: {name}")
                        denied_text = (
                            f"Access denied: Tool '{name}' is disabled "
                            "for this account. Enable it on the Tools "
                            "page to use it."
                        )
                        if name == "permission_prompt":
                            # Claude Code parses this tool's response as its
                            # permission behavior schema; a plain string would
                            # surface as a confusing parse failure instead of
                            # a clean deny.
                            denied_text = json.dumps(
                                {
                                    "behavior": "deny",
                                    "message": (
                                        "The Preloop permission_prompt tool is "
                                        "disabled for this account. Enable it on "
                                        "the Tools page in the Preloop console, "
                                        "then retry."
                                    ),
                                }
                            )
                        return await _refuse(denied_text)
                if requires_justification:
                    return await _refuse(_missing_justification_message(name))
            except Exception as e:
                # SECURITY: Fail closed — if we cannot verify whether
                # justification is required, block the call rather than
                # allowing potentially unjustified tool executions.
                logger.error(
                    f"Justification enforcement check failed for '{name}': {type(e).__name__}. Blocking tool call (fail closed)."
                )
                return await _refuse(
                    f"Error: Unable to verify justification requirements "
                    f"for tool '{name}'. Please try again."
                )

        if not listed:
            logger.warning(
                f"User {user_context.username} attempted to call "
                f"unauthorized tool: {name}"
            )
            return await _refuse(f"Access denied: Tool '{name}' is not available")

        # Before the rules: some of them store an approval themselves.
        if refused := argument_name_error(arguments):
            if name == "permission_prompt" and not is_proxied:
                # Claude Code reads this tool's answer as its behavior schema.
                refused = json.dumps({"behavior": "deny", "message": refused})
            return await _refuse(refused)

        lifted_item_args: dict[str, Any] = {}
        if name == "ask_user" and not is_proxied:
            # The builtin reads these from context instead of its signature.
            from preloop.services.human_items import (
                ask_user_item_args,
                lifted_parameters,
            )

            lifted_item_args = {
                key: arguments.pop(key) for key in lifted_parameters(arguments)
            }
            ask_user_item_args.set(lifted_item_args or None)

        stale_schema_error = _stale_schema_error(
            name,
            arguments,
            available_tools,
            scope_server_name if is_proxied else None,
        )
        if stale_schema_error is not None:
            return await _refuse(stale_schema_error)

        # Resolve the same prefix/first-wins owner used by dispatch once.
        # Keep its copied credentials in memory through any synchronous wait.
        if is_proxied:
            try:
                snapshot, grant = await _prepare_grant_dispatch(
                    user_context.account_id,
                    name,
                    introspect=(
                        getattr(user_context, "credential_type", "legacy")
                        != "restricted_runtime"
                    ),
                    caller=user_context,
                    check_justification=enforce_config and not justification,
                )
            except _JustificationError as error:
                return await _refuse(str(error))
            except SignInRequiredError as error:
                result = await _refuse(str(error), error.identity)
                result.structured_content = error.details
                return result
            except Exception:
                grant_binding = grant_introspector._unavailable()
                await _record_grant_denial(
                    user_context.account_id,
                    name,
                    GrantResult(grant_binding, "introspection_unavailable"),
                    user_context=user_context,
                    user_id=user_context.user_id,
                    correlation_id=correlation_id,
                )
                return await _refuse("Access denied: introspection_unavailable")
            if snapshot is None:
                return await _refuse(
                    "Access denied: no active MCP server provides this tool"
                )
            if denial := await self._tool_set_refusal(user_context, name, snapshot):
                return _tool_error_result(denial)
            if _code_child and (
                str(snapshot.client_config["server_id"]) != _code_child[0].server_id
                or snapshot.upstream_name != _code_child[0].upstream
            ):
                return await _refuse("Code Mode route changed")
            if _code_child and _code_child[0].effect == "write":
                guard = current_write.get()
                if (
                    guard is None
                    or guard.entry is not _code_child[0]
                    or not guard.matches_route(snapshot)
                ):
                    return await _refuse("Code Mode write binding changed")
            _grant_dispatch_var.set(snapshot)
            if grant is not None:
                grant_binding = grant.binding
                _grant_binding_var.set(grant_binding)
                if grant.deny_reason:
                    await _record_grant_denial(
                        user_context.account_id,
                        name,
                        grant,
                        user_context=user_context,
                        snapshot=snapshot,
                        user_id=user_context.user_id,
                        correlation_id=correlation_id,
                    )
                    return await _refuse(f"Access denied: {grant.deny_reason}")

        snapshot = _grant_dispatch_var.get(None)
        scope_server_name = snapshot.server_name if snapshot else BUILTIN_SERVER_NAME
        if (
            getattr(user_context, "credential_type", "legacy") == "restricted_runtime"
            and snapshot is not None
        ):
            denial = await self._grant_dispatch_denial(snapshot, user_context)
            grant_binding = _grant_binding_var.get(None)
        else:
            # Polling checks the stored resource under the approval lock.
            denial = await self._restricted_runtime_denial(
                user_context,
                snapshot,
                invocation=is_proxied or name != "get_approval_status",
            )
        if denial:
            return await _refuse(denial)

        # ── Sensitive data rules on tool arguments (#1122) ───────────────
        # Runs before the access rules so their conditions can read the
        # detector bindings (pii.found, pii.types_found, pii.paths) next to
        # args. No rule in scope means no detector runs. A replayed call
        # (post-approval) was scanned on its first pass and is not rescanned.
        scope_agent_id = getattr(user_context, "managed_agent_id", None)
        sensitive_config = None
        sensitive_detectors = None
        sensitive_bindings: Optional[dict] = None
        args_outcome = None
        matched_rule_description: Optional[str] = None
        upstream_arguments: Optional[dict] = None
        try:
            sensitive_config, sensitive_detectors = await asyncio.wait_for(
                asyncio.get_event_loop().run_in_executor(
                    None, _load_sensitive_data_policy, user_context.account_id
                ),
                timeout=30,
            )
        except Exception as e:
            # SECURITY: fail closed. A rule the operator wrote must not be
            # skipped because the policy could not be read.
            logger.error(
                f"Sensitive data policy load failed for '{name}': {type(e).__name__}. Blocking tool call (fail closed)."
            )
            return await _refuse(
                f"Access denied: sensitive data policy for '{name}' could not "
                "be loaded. Please retry."
            )
        # The block the load above primed, held for this call so the writers
        # in the finally block never depend on the cache TTL (long calls).
        storage_config = apply_storage_redaction_config(user_context.account_id)
        # ask_user's human-item parameters were lifted out of ``arguments``
        # above, but they are stored and shown to people, so the rules see
        # them: the same call the /agents/items route evaluates.
        policy_arguments = (
            {**arguments, **lifted_item_args} if lifted_item_args else arguments
        )
        condition_arguments = None
        restoration = None
        if placeholders.contains(policy_arguments):
            listed_tool = (user_context.mcp_proxied_tools or {}).get(name)
            schema = getattr(listed_tool, "input_schema", None)
            try:
                checked, restoration = await asyncio.to_thread(
                    _check_placeholders,
                    policy_arguments,
                    user_context,
                    sensitive_config,
                    snapshot,
                    schema,
                )
            except placeholders.PlaceholderError as error:
                return await _refuse(str(error))
            if restoration and snapshot:
                if (
                    not listed_tool
                    or str(listed_tool.server.id)
                    != str(snapshot.client_config["server_id"])
                    or listed_tool.name != snapshot.upstream_name
                ):
                    return await _refuse(
                        "Placeholder destination changed. Repeat the lookup."
                    )
                condition_arguments = checked
                snapshot = replace(
                    snapshot, restoration=restoration, restore_schema=schema
                )
                _grant_dispatch_var.set(snapshot)

        if sensitive_config is not None and not _bypass_approval_var.get(False):
            args_outcome = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: _evaluate_sensitive_tool_target(
                    config=sensitive_config,
                    detector_config=sensitive_detectors,
                    target="tool.args",
                    payload=condition_arguments or policy_arguments,
                    **({"presence_types": restoration.types} if restoration else {}),
                    tool_name=name,
                    server_name=scope_server_name,
                    managed_agent_id=scope_agent_id,
                    runtime_session_id=user_context.runtime_session_id,
                    account_id=user_context.account_id,
                    user_id=user_context.user_id,
                    correlation_id=correlation_id,
                ),
            )
            if args_outcome.action == "deny":
                return await _refuse(
                    _sensitive_denial_text(args_outcome, where="tool arguments")
                )
            if args_outcome.scan is not None:
                sensitive_bindings = args_outcome.bindings()
            if restoration and args_outcome.scan and args_outcome.scan.timed_out:
                return await _refuse("Placeholder checks timed out.")
            upstream_types = args_outcome.upstream_redaction_types(sensitive_config)
            if upstream_types:
                # redact_upstream: the server receives redacted arguments.
                # ``arguments`` keeps the original for the in-memory approval
                # wait; every stored copy goes through apply_storage_redaction.
                from preloop.services.sensitive_data.redact import redact_structure

                upstream_arguments = redact_structure(
                    policy_arguments,
                    (
                        sensitive_detectors or sensitive_tool_policy.DetectorConfig()
                    ).with_types(upstream_types),
                )[0]
                if restoration and snapshot and upstream_arguments != policy_arguments:
                    # Mixed recipient lists can contain literals that live policy
                    # redacts. Bind the exact payload the wrapper will review.
                    restoration = replace(
                        restoration,
                        digest=placeholders.review_digest(upstream_arguments),
                    )
                    snapshot = replace(snapshot, restoration=restoration)
                    _grant_dispatch_var.set(snapshot)
                if lifted_item_args:
                    from preloop.services.human_items import ask_user_item_args

                    ask_user_item_args.set(
                        {
                            key: upstream_arguments.pop(key)
                            for key in lifted_item_args
                            if key in upstream_arguments
                        }
                    )

        outcomes: list[ApprovalOutcome | PendingApproval] = []
        builtin_approval = None
        # ── Evaluate access rules (ToolAccessRule) ──────────────────────
        # This is the central enforcement point for all tool calls.
        # evaluate_policy_async() checks rules in priority order and returns:
        #   "deny"             -> block the call, return denial reason
        #   "require_approval" -> let the per-tool require_approval() handle it
        #   "allow"            -> proceed to execution
        try:
            from preloop.models.db.session import get_async_db_session
            from preloop.services.policy_evaluator import evaluate_policy_async

            subject_context = {
                **({"upstream_identity": snapshot.identity} if snapshot else {}),
                "api_key_id": user_context.api_key_id,
                "flow_id": getattr(user_context, "flow_id", None),
                "managed_agent_id": getattr(user_context, "managed_agent_id", None),
                "runtime_session_id": user_context.runtime_session_id,
                "runtime_principal_type": user_context.runtime_principal_type,
                "runtime_principal_id": user_context.runtime_principal_id,
                "runtime_principal_name": user_context.runtime_principal_name,
            }
            set_details = {}
            set_action = "allow"
            if user_context.tool_surface is not None:
                set_action, set_name, set_rule = await asyncio.to_thread(
                    user_context.tool_surface.decision,
                    uuid.UUID(snapshot.client_config["server_id"])
                    if snapshot
                    else None,
                    snapshot.upstream_name if snapshot else name,
                    condition_arguments
                    or (
                        upstream_arguments
                        if upstream_arguments is not None
                        else arguments
                    ),
                )
                set_details = {
                    "tool_set": set_name,
                    "tool_set_rule": set_rule,
                    "tool_set_decision": set_action,
                }
                if set_action == "deny":
                    return await _refuse(f"Access denied by {set_name}: {set_rule}")
            async with get_async_db_session() as db:
                _policy_decision = await evaluate_policy_async(
                    db=db,
                    tool_name=name,
                    tool_args=policy_arguments,
                    condition_arguments=condition_arguments,
                    defer_note_scope=not is_proxied,
                    account_id=uuid.UUID(user_context.account_id),
                    user_id=uuid.UUID(user_context.user_id)
                    if user_context.user_id
                    else None,
                    server_name=scope_server_name,
                    execution_id=getattr(user_context, "flow_execution_id", None),
                    tool_source="mcp" if is_proxied else "builtin",
                    mcp_server_id=snapshot.client_config["server_id"]
                    if snapshot
                    else None,
                    upstream_name=snapshot.upstream_name if snapshot else None,
                    extra_bindings=(
                        {**(sensitive_bindings or {}), "grant": grant_binding}
                        if grant_binding is not None
                        else sensitive_bindings
                    ),
                    subject_context=subject_context,
                    correlation_id=correlation_id,
                    extra_details={
                        **set_details,
                        "runtime_session_id": user_context.runtime_session_id,
                        "runtime_principal_type": user_context.runtime_principal_type,
                        "runtime_principal_id": user_context.runtime_principal_id,
                        "runtime_principal_name": user_context.runtime_principal_name,
                        "api_key_id": user_context.api_key_id,
                        "api_key_name": user_context.api_key_name,
                        **(
                            {"grant": grant_binding}
                            if grant_binding is not None
                            else {}
                        ),
                    },
                )
                # This evaluation owns a short-lived transaction, including its audit.
                if outbox_enabled():
                    await db.commit()

            action, approval_workflow_id, reason = _policy_decision
            if snapshot and getattr(_policy_decision, "read_only", False) is True:
                snapshot = replace(
                    snapshot, read_only_arguments=deepcopy(policy_arguments)
                )
                _grant_dispatch_var.set(snapshot)
            owner_action = await run_db_off_loop(
                lambda: _shared_tool_ceiling(
                    user_context.account_id,
                    name,
                    condition_arguments or arguments,
                    getattr(user_context, "managed_agent_id", None),
                    is_proxied=is_proxied,
                )
            )
            # Do not retain a plaintext view through an approval wait.
            if restoration:
                condition_arguments = None
                del checked
            if owner_action == "deny":
                return await _refuse("Tool call denied by the resource owner's policy")
            set_requires_approval = (
                set_action == "require_approval" and action == "allow"
            )
            sensitive_requires_approval = bool(
                args_outcome and args_outcome.action == "require_approval"
            )
            if set_requires_approval and not sensitive_requires_approval:
                action = "require_approval"
                pinned = (
                    user_context.tool_surface.write_workflows.get(
                        (
                            uuid.UUID(snapshot.client_config["server_id"]),
                            snapshot.upstream_name,
                        )
                    )
                    if snapshot and user_context.tool_surface
                    else None
                )
                approval_workflow_id = pinned or await run_db_off_loop(
                    lambda: _resolve_approval_workflow_id(user_context.account_id, None)
                )
                reason = f"{set_name} requires approval for {set_rule}"
            if (
                owner_action == "require_approval"
                and action == "allow"
                and not sensitive_requires_approval
            ):
                # The owner asks for an approval by the consumer's people. A
                # consumer rule that already asks keeps the route it chose.
                action = "require_approval"
                approval_workflow_id = await run_db_off_loop(
                    lambda: _resolve_approval_workflow_id(user_context.account_id, None)
                )
                reason = "Resource owner requires consumer approval"
            matched_rule_description = reason

            logger.info(
                "Policy evaluation for %s: action=%s workflow_id=%s",
                name,
                action,
                approval_workflow_id,
            )

            if action == "deny":
                denial_msg = reason or "Tool call denied by access rule"
                return await _refuse(f"Access denied: {denial_msg}")

            answered = await self._answer_from_chain(
                user_context,
                name=name,
                server_name=scope_server_name,
                proxied=is_proxied,
                arguments=arguments,
                correlation_id=correlation_id,
                refuse=_refuse,
            )
            if answered is not None:
                return answered

            if action == "require_approval":
                # Carry the matched rule through to require_approval() so it
                # lands on the approval row. getattr because tests (and any
                # future caller) may patch the evaluator with a plain tuple;
                # a missing snapshot must read as "not recorded", never raise
                # on the enforcement path.
                _rule_context_var.set(
                    {
                        "source": "tool_set",
                        "decision": action,
                        "rule_name": reason,
                        **set_details,
                    }
                    if set_requires_approval
                    else getattr(_policy_decision, "rule_context", None)
                )
                if approval_workflow_id:
                    # Store the workflow_id so require_approval() in the tool
                    # wrapper picks it up instead of relying on the legacy
                    # config-level policy.
                    _rule_workflow_id_var.set(str(approval_workflow_id))
                else:
                    # SECURITY: a rule asked for approval but no workflow could
                    # be resolved (no rule/config workflow and no account-level
                    # default). Fail closed instead of silently allowing the
                    # tool through, otherwise an explicit ``require_approval``
                    # rule would behave like ``allow``.
                    _rule_workflow_id_var.set(None)
                    _rule_context_var.set(None)
                    logger.error(
                        f"Tool '{name}' matched require_approval rule but no "
                        "approval workflow is configured (rule, tool config, "
                        "and account default are all unset). Blocking the call."
                    )
                    return await _refuse(
                        f"Tool '{name}' requires approval but no "
                        "approval route is configured for this "
                        "account. Configure an approval route "
                        "(or mark one as default) and retry."
                    )
            elif args_outcome is not None and args_outcome.action == "require_approval":
                # Access rules allowed the call but a sensitive-data rule
                # wants a human. Same plumbing as an access rule: the tool's
                # own require_approval() picks the workflow and the rule
                # context up from the context vars.
                workflow_id = await asyncio.get_event_loop().run_in_executor(
                    None,
                    _resolve_approval_workflow_id,
                    user_context.account_id,
                    args_outcome.approval_workflow,
                )
                if not workflow_id:
                    _rule_workflow_id_var.set(None)
                    _rule_context_var.set(None)
                    logger.error(
                        f"Tool '{name}' matched sensitive data rule "
                        f"'{args_outcome.rule_id}' (require_approval) but no "
                        "approval workflow is configured. Blocking the call."
                    )
                    return await _refuse(
                        f"Tool '{name}' requires approval but no "
                        "approval route is configured for this "
                        "account. Configure an approval route "
                        "(or mark one as default) and retry."
                    )
                _rule_workflow_id_var.set(str(workflow_id))
                _rule_context_var.set(
                    {**(args_outcome.rule_context() or {}), "target": "tool.args"}
                )
            else:
                _rule_workflow_id_var.set(None)
                _rule_context_var.set(None)

            if set_details and _rule_workflow_id_var.get(None):
                _rule_context_var.set(
                    {
                        **(_rule_context_var.get(None) or {}),
                        **set_details,
                        "tool_set_caller": user_context.set_approval_caller(),
                    }
                )

            if restoration:
                _rule_context_var.set(restoration.review(_rule_context_var.get(None)))

            # Planning cannot file requests or notify a workflow. Never skip
            # an outer approval rule to run the dry run.
            if (name == CODE_MODE or _code_child) and _rule_workflow_id_var.get(None):
                return await _refuse("Dry run requires independent approval.")

            # Gate even builtins without their own wrapper (e.g. approval polling).
            # This runs before FastMCP opens the wrapper's progress context.
            # A tool that only asks a person is its own request: it carries the
            # rule context set above and is sent on the route it resolves, as
            # it is without a tool set. A gate here would ask the person twice.
            if (
                set_details
                and _rule_workflow_id_var.get(None)
                and snapshot is None
                and name not in ASKING_TOOLS
                # Its wrapper adds the locked review base to the same route.
                and name != WRITE_NOTE
            ):
                from preloop.services.approval_helper import (
                    consume_last_approval_meta,
                    require_approval,
                )

                token = mcp_approval_outcomes.set(outcomes)
                try:
                    approved, message = await require_approval(
                        tool_name=name,
                        tool_source="builtin",
                        account_id=user_context.account_id,
                        arguments=arguments,
                        ctx=Context(fastmcp=self),
                        workflow_id=_rule_workflow_id_var.get(None),
                        correlation_id=correlation_id,
                        justification=justification,
                        rule_context=_rule_context_var.get(None),
                        original_call_only=True,
                    )
                    decision = consume_last_approval_meta()
                finally:
                    mcp_approval_outcomes.reset(token)
                    _rule_workflow_id_var.set(None)
                    _rule_context_var.set(None)
                if not approved:
                    refusal = await _refuse(message or "Tool set approval declined")
                    return _with_approval_outcomes(refusal, outcomes)
                if decision and decision["status"] == "approved":
                    builtin_approval = BuiltinApproval(
                        user_context.account_id,
                        name,
                        correlation_id,
                        decision["request_id"],
                    )

        except Exception as e:
            logger.error(
                f"Error evaluating access rules for '{name}': {type(e).__name__}"
            )
            # SECURITY: fail CLOSED. If the central policy evaluation itself
            # raises (DB outage, malformed principal id, etc.) we must not fall
            # through to execution — otherwise any explicit ``deny`` /
            # ``require_approval`` rule (including subject-governance
            # tool-disabled denials) could be bypassed simply by inducing an
            # infrastructure error. Block the call and surface a ret600able
            # error to the agent.
            _rule_workflow_id_var.set(None)
            _rule_context_var.set(None)
            return await _refuse(
                f"Access denied: policy evaluation for '{name}' "
                "failed and the request was blocked as a safety "
                "measure. Please retry; if this persists, contact "
                "your Preloop administrator."
            )

        # ── Translate and execute ───────────────────────────────────────
        # Translate tool name for proxied tools
        # Client calls "calculate_fibonacci", we translate to "account_123_calculate_fibonacci"
        client_tool_name = name
        translation_token = None
        dispatch_arguments = (
            upstream_arguments if upstream_arguments is not None else arguments
        )
        if is_proxied:
            safe_account_id = user_context.account_id.replace("-", "_")
            internal_name = f"account_{safe_account_id}_{name}"
            logger.info(f"Translating proxied tool name: {name} -> {internal_name}")
            try:
                self._ensure_proxied_wrapper(
                    user_context.account_id,
                    (user_context.mcp_proxied_tools or {}).get(name),
                )
            except Exception as e:
                logger.error(
                    "Could not prepare proxied tool %r: %s", name, type(e).__name__
                )
                return await _refuse(f"Access denied: Tool '{name}' is not available")
            # Modify target name for the FastMCP router
            name = internal_name
            dispatch_arguments = self._remap_wrapper_arguments(
                internal_name, dispatch_arguments
            )
            translation_token = _is_proxy_translation_var.set(True)
        else:
            # Builtin tool - call with original name
            logger.info(f"Calling builtin tool: {name}")

        # A person can correct this call while it is held. Say who made it, so
        # that a corrected one can be judged and sent as this caller's call.
        held = (
            approval_edit.HeldCall(
                tool_name=client_tool_name,
                tool_source="mcp" if is_proxied else "builtin",
                arguments=dict(arguments),
                declared=_declared_arguments(available_tools, client_tool_name),
                binding={
                    "via": approval_edit.VIA_MCP,
                    "tool_source": "mcp" if is_proxied else "builtin",
                    "server_id": str(snapshot.client_config["server_id"])
                    if snapshot
                    else None,
                    "server_name": scope_server_name,
                    "upstream_name": snapshot.upstream_name if snapshot else None,
                    "user_id": user_context.user_id,
                    "subject": subject_context,
                    **({"grant": grant_binding} if grant_binding is not None else {}),
                },
            )
            if _code_child is None
            and getattr(caller, "code_mode", False) is not True
            and user_context.tool_surface is None
            and upstream_arguments is None
            and restoration is None
            and not lifted_item_args
            and approval_edit.changed_run.get() is None
            and not _bypass_approval_var.get(False)
            else None
        )
        held_token = approval_edit.held_call.set(held)

        # Call parent
        import time

        start_time = time.monotonic()
        exec_status = "executed"
        exec_error: Optional[str] = None
        result: Any = None
        approval_token = mcp_approval_outcomes.set(outcomes)
        try:
            builtin_token = _builtin_approval_var.set(builtin_approval)
            raised: ToolError | None = None
            try:
                result = await super().call_tool(
                    name,
                    dispatch_arguments,
                    version=version,
                    run_middleware=run_middleware,
                )
            except ToolError as tool_error:
                if sensitive_config is None:
                    raise
                # The agent reads the message, so the result rules apply to it.
                raised, result = tool_error, _tool_error_result(str(tool_error))
            finally:
                _builtin_approval_var.reset(builtin_token)
            if held is not None and held.approved_request_id:
                # Nothing ran. The corrected call follows below, with the
                # checks, the audit row and the activity row of its own.
                if raised is not None:
                    raise raised
            elif sensitive_config is not None:
                # A failed rewrite must not leave the original in finally.
                unchecked, result = result, _tool_error_result("Result withheld.")
                result = await self._enforce_sensitive_result_policy(
                    user_context,
                    config=sensitive_config,
                    detector_config=sensitive_detectors,
                    snapshot=snapshot,
                    client_tool_name=client_tool_name,
                    server_name=scope_server_name,
                    managed_agent_id=scope_agent_id,
                    result=unchecked,
                    correlation_id=correlation_id,
                )
                if result is not unchecked:
                    # The audit reason was read from the result before the rules.
                    _tool_error_detail_var.set(None)
                elif raised is not None:
                    raise raised
            # Intermediate results need mandatory policy evaluation above, but
            # never speculative classification for a later model request.
            if _code_child is None and not (held and held.approved_request_id):
                await _preclassify_tool_result(user_context.account_id, result)
        except asyncio.CancelledError:
            exec_status = "cancelled"
            exec_error = "Caller cancelled the tool call"
            raise
        except Exception as e:
            exec_status = "failed"
            exec_error = str(e)
            raise
        finally:
            mcp_approval_outcomes.reset(approval_token)
            approval_edit.held_call.reset(held_token)
            replaced = bool(held and held.approved_request_id)
            if translation_token is not None:
                _is_proxy_translation_var.reset(translation_token)
            elapsed_ms = int((time.monotonic() - start_time) * 1000)
            wrapper_outcome = _tool_outcome_var.get(None)
            proxied_raw_result = _proxied_raw_result_var.get(None)
            error_detail = _tool_error_detail_var.get(None)
            audit_status, audit_error_code, audit_error_reason = (
                _audit_tool_call_outcome(
                    exec_status=exec_status,
                    exec_error=exec_error,
                    wrapper_outcome=wrapper_outcome,
                    result=result,
                    error_detail=error_detail,
                )
            )

            _grant_dispatch_var.set(None)
            _grant_binding_var.set(None)

            # Clean up context vars after execution
            _rule_workflow_id_var.set(None)
            _rule_context_var.set(None)
            _correlation_id_var.set(None)
            _tool_outcome_var.set(None)
            _proxied_raw_result_var.set(None)
            _tool_error_detail_var.set(None)

            audit_fields: Optional[dict[str, Any]] = None
            # ── Audit: log tool execution ───────────────────────────────
            try:
                from preloop.plugins.base import get_plugin_manager

                plugin_manager = get_plugin_manager()
                if outbox_enabled():
                    from preloop.services.audit import get_audit_service

                    audit_service = get_audit_service()
                else:
                    audit_service = plugin_manager.get_service("audit_service")
                if audit_service and not replaced:
                    audit_scope = StorageScope(
                        target="tool.args",
                        tool_name=client_tool_name,
                        server_name=scope_server_name,
                        managed_agent_id=scope_agent_id,
                    )
                    audit_fields = dict(
                        account_id=uuid.UUID(user_context.account_id),
                        user_id=uuid.UUID(user_context.user_id)
                        if user_context.user_id
                        else None,
                        # The name the client called, not the internal
                        # ``account_<id>_`` router name: the audit trail,
                        # the Activity feed and the policy sub-events all
                        # show the tool the agent asked for.
                        tool_name=client_tool_name,
                        # Credential scrub first, then the account's redact
                        # rules: the chain hashes the redacted row (#1123).
                        # Under reference-only the record also gets the
                        # result's fingerprint and $result kept fields; the
                        # result itself is not stored (#1368).
                        tool_args={"arguments_withheld": True}
                        if _code_child
                        else attach_result_to_reference(
                            user_context.account_id,
                            apply_storage_redaction(
                                user_context.account_id,
                                redact_dict(arguments),
                                scope=audit_scope,
                                config=storage_config,
                            ),
                            result=result,
                            scope=audit_scope,
                            config=storage_config,
                        ),
                        result=audit_status,
                        duration_ms=elapsed_ms,
                        policy_decision=None,
                        # The access rule the evaluator matched for this
                        # call, as on its policy_* row (same correlation_id).
                        rule_matched=(
                            f"{set_name}: {set_rule} ({set_action})"
                            + (
                                f" · {matched_rule_description}"
                                if matched_rule_description
                                else ""
                            )
                            if set_details
                            else matched_rule_description
                        ),
                        correlation_id=correlation_id,
                        runtime_session_id=user_context.runtime_session_id,
                        runtime_principal_type=user_context.runtime_principal_type,
                        runtime_principal_id=user_context.runtime_principal_id,
                        runtime_principal_name=user_context.runtime_principal_name,
                        api_key_id=user_context.api_key_id,
                        api_key_name=user_context.api_key_name,
                        **_audit_grant_kwargs(audit_service, grant_binding),
                        **_audit_error_kwargs(
                            audit_service,
                            None if _code_child else audit_error_code,
                            None if _code_child else audit_error_reason,
                            snapshot.identity if snapshot else None,
                            tool_source="mcp" if is_proxied else "builtin",
                            server_name=scope_server_name,
                        ),
                    )
                    if not outbox_enabled():
                        audit_service.log_tool_call_async(
                            db_factory=lambda: next(get_db()), **audit_fields
                        )
            except Exception as audit_err:
                logger.debug(
                    "Failed to audit tool execution: %s", type(audit_err).__name__
                )

            # ── Runtime session activity persistence ──────────────────────
            # One usage row per governed call, carrying the outcome
            # (succeeded/refused/failed) and a bounded argument summary, so the
            # execution timeline can tell a refusal from a success. A wrapper
            # denial returns ToolResult(is_error=True) with a stamped outcome.
            # An un-stamped error result means the handler ran and failed
            # (FastMCP turning a raise into is_error); that is failed, not
            # refused. Refused is only the stamped and _refuse paths.
            if user_context is not None and not replaced:
                result_error_text = _tool_result_error_text(result)
                if exec_status == "cancelled":
                    activity_status = "cancelled"
                    activity_summary = exec_error
                elif wrapper_outcome == AUDIT_TOOL_CALL_PENDING_APPROVAL:
                    activity_status = AUDIT_TOOL_CALL_PENDING_APPROVAL
                    activity_summary = "Waiting for approval"
                elif exec_status == "failed":
                    activity_status = TOOL_CALL_STATUS_FAILED
                    activity_summary = exec_error
                elif wrapper_outcome in (
                    TOOL_CALL_STATUS_REFUSED,
                    TOOL_CALL_STATUS_FAILED,
                ):
                    activity_status = wrapper_outcome
                    activity_summary = result_error_text or exec_error
                elif result_error_text is not None:
                    activity_status = TOOL_CALL_STATUS_FAILED
                    activity_summary = result_error_text
                else:
                    activity_status = TOOL_CALL_STATUS_SUCCEEDED
                    activity_summary = None
                try:
                    with anyio.CancelScope(shield=exec_status == "cancelled"):
                        await asyncio.to_thread(
                            self._persist_tool_call_activity,
                            user_context,
                            tool_name=name,
                            client_tool_name=client_tool_name,
                            server_name=scope_server_name,
                            status=activity_status,
                            summary=None if _code_child else activity_summary,
                            arguments=None if _code_child else arguments,
                            correlation_id=correlation_id,
                            elapsed_ms=elapsed_ms,
                            storage_config=storage_config,
                            audit_fields=audit_fields,
                        )
                except Exception as activity_err:
                    logger.debug(
                        "Failed to persist runtime session activity: %s",
                        type(activity_err).__name__,
                    )

                # ── Browser step derived from a Playwright MCP call ──────
                # Observation only: the step records the call the firewall
                # forwarded. A failure here is logged and never changes the
                # result the agent receives.
                if is_proxied and _code_child is None:
                    try:
                        self._persist_playwright_browser_step(
                            user_context,
                            client_tool_name=client_tool_name,
                            arguments=arguments,
                            status=activity_status,
                            correlation_id=correlation_id,
                            raw_result=proxied_raw_result,
                        )
                    except Exception:
                        logger.error(
                            "Failed to derive browser step from tool '%s'",
                            client_tool_name,
                        )

            try:
                from preloop.services.otel_export import emit_tool_call

                if not replaced:
                    emit_tool_call(
                        tool_name=client_tool_name,
                        runtime_session_id=await otlp_tool_session_id(user_context),
                        account_id=user_context.account_id,
                        status=exec_status,
                        duration_ms=elapsed_ms,
                        server_name=scope_server_name,
                    )
            except Exception:
                logger.debug("OTLP tool export failed", exc_info=True)

        if held is not None and held.approved_request_id:
            result = await self._answer_with_changed_call(held.approved_request_id)
        return _with_approval_outcomes(
            result, outcomes, output_schema=getattr(listed_tool, "output_schema", None)
        )

    async def _answer_from_chain(
        self,
        user_context: UserContext,
        *,
        name: str,
        server_name: Optional[str],
        proxied: bool,
        arguments: dict[str, Any],
        correlation_id: Optional[str],
        refuse: Callable[[str], Awaitable[ToolResult]],
    ) -> Optional[ToolResult]:
        """Answer a call that an earlier run of this approval chain made.

        Called after the access rules, so a denied tool stays denied. Only a
        run that continues a parked one is compared; every other call returns
        None and takes the ordinary path.

        Args:
            user_context: The caller.
            name: Tool the client called.
            server_name: Server that offers the tool, when known.
            proxied: Whether the tool belongs to an external MCP server.
            arguments: The call's arguments.
            correlation_id: Correlation id of this call.
            refuse: Records a call that was not sent and returns its error.

        Returns:
            The result to return instead of running the call, or None.
        """
        execution_id = getattr(user_context, "flow_execution_id", None)
        if not execution_id or name == "get_approval_status":
            return None
        if approval_edit.changed_run.get() is not None:
            # This is the approved call itself, on its way.
            return None
        from preloop.services import chain_replay

        def read() -> Optional[chain_replay.EarlierWork]:
            db = next(get_db())
            try:
                return chain_replay.load(
                    db, account_id=user_context.account_id, execution_id=execution_id
                )
            finally:
                db.close()

        try:
            work = await run_db_off_loop(read)
        except Exception as exc:
            # The call then takes the ordinary path, where its approval rule
            # still applies.
            logger.error("Could not read the approval chain: %s", type(exc).__name__)
            return None
        if work is None:
            return None
        decision = chain_replay.decide(
            work,
            tool_name=name,
            server_name=server_name,
            proxied=proxied,
            arguments=arguments,
            digest=_hash_arguments(arguments),
        )
        if decision is None:
            return None
        logger.info("Tool %s answered from the approval chain: %s", name, decision.kind)
        if decision.kind == "refuse":
            return await refuse(decision.message)
        stored = decision.result
        if decision.kind == "run":
            response = await self._run_approved_call(str(decision.request_id))
            if response.get("tool_execution_error"):
                return await refuse(
                    f"The approved {name} call ran and failed: "
                    f"{response['tool_execution_error']}"
                )
            if response.get("status") == "executing":
                return await refuse(
                    f"The approved {name} call is running. Call get_approval_status "
                    f"with request_id {decision.request_id} for its result."
                )
            if "tool_result" not in response:
                return None
            stored = response["tool_result"]
            approved = next(
                call
                for call in work.approvals
                if call.request_id == decision.request_id
            )
            # A corrected call was sent as a new call, with rows of its own.
            if not approved.changed:
                try:
                    audit_fields = await asyncio.to_thread(
                        self._audit_refused_tool_call,
                        user_context,
                        client_tool_name=name,
                        arguments=approved.arguments,
                        reason=decision.message,
                        correlation_id=correlation_id,
                        audit_result=AUDIT_TOOL_CALL_EXECUTED,
                        error_code=None,
                        server_name=server_name,
                    )
                    await asyncio.to_thread(
                        self._persist_tool_call_activity,
                        user_context,
                        tool_name=name,
                        client_tool_name=name,
                        server_name=server_name,
                        status=TOOL_CALL_STATUS_SUCCEEDED,
                        summary=None,
                        audit_fields=audit_fields,
                        arguments=approved.arguments,
                        correlation_id=correlation_id,
                    )
                except Exception as exc:
                    # The call ran. A missing timeline row must not report it as
                    # denied, or the agent would try again.
                    logger.error(
                        "Could not record the approved call: %s", type(exc).__name__
                    )
        else:
            await refuse(decision.message)
        text = f"{decision.message}\n\nResult: {json.dumps(stored, default=str)}"
        tool = None if proxied else await self.get_tool(name)
        return ToolResult(
            content=[TextContent(type="text", text=text)],
            structured_content=(
                {"result": text} if getattr(tool, "output_schema", None) else None
            ),
        )

    async def _answer_with_changed_call(self, request_id: str) -> ToolResult:
        """Run the corrected version of a held call and return its result.

        Args:
            request_id: The approved request with the corrected arguments.

        Returns:
            The result of the corrected call, after a sentence that says what
            a person changed.
        """
        response = await self._run_approved_call(request_id)
        note = str(response.get("argument_changes_note") or "")
        stored = response.get("tool_result")
        if isinstance(stored, dict) and isinstance(stored.get("content"), list):
            # Read as blocks first: ToolResult writes plain dicts out as JSON text.
            blocks = _CONTENT_BLOCKS.validate_python(stored["content"])
            return ToolResult(
                content=[
                    *([TextContent(type="text", text=note)] if note else []),
                    *blocks,
                ],
                structured_content=stored.get("structured_content"),
                meta=stored.get("meta"),
                is_error=bool(stored.get("is_error")),
            )
        if stored is not None:
            text = json.dumps(stored, default=str)
            return ToolResult(
                content=[TextContent(type="text", text=f"{note}\n{text}")]
            )
        reason = (
            response.get("tool_execution_error")
            or response.get("message")
            or response.get("error")
        )
        if response.get("status") == "executing":
            reason = (
                "The changed call is running. Call get_approval_status with "
                f"request_id {request_id} for its result."
            )
        return _tool_error_result(
            f"{note}\n{reason or 'The changed call did not run.'}".strip()
        )

    async def run_changed_call(self, request_id: uuid.UUID) -> ToolResult:
        """Send a corrected call as a new call by the present caller.

        The caller of the status tool has claimed the request, so this happens
        once. Nothing is skipped: the emergency stop, the credential, the tool
        list, sensitive data and access rules all see the corrected arguments.
        The approval only answers the gate of its own route, and only for the
        server and the upstream identity it was given for.

        Args:
            request_id: The approved and claimed request.

        Returns:
            The result, or an error result when a check refuses the call.
        """
        from preloop.models.crud.approval_request import get_approval_request_async
        from preloop.models.db.session import get_async_db_session

        async with get_async_db_session() as db:
            request = await get_approval_request_async(db, request_id=request_id)
            if request is None:
                return _tool_error_result("Access denied: the approval is gone")
            refusal = await approval_edit.run_refusal(db, request)
            binding = dict(request.edit_binding or {})
            name = str(request.tool_name)
            arguments = {
                key: value
                for key, value in approval_edit.current_arguments(request).items()
                if value is not None
            }
            identity = (request.rule_context or {}).get("upstream_identity")
            reasoning = request.agent_reasoning
        caller = self._get_current_user_context()
        if refusal is None and binding.get("via") != approval_edit.VIA_MCP:
            refusal = "Access denied: the agent runs this call itself"
        if refusal is None and getattr(caller, "code_mode", False) is True:
            refusal = "Access denied: Code Mode cannot run a changed call"
        if refusal is not None:
            await asyncio.to_thread(
                self._record_attributed_refusal,
                name,
                arguments,
                refusal,
                server_name=binding.get("server_name"),
            )
            return _tool_error_result(refusal)
        source = str(binding.get("tool_source"))

        async def send() -> ToolResult:
            for var in (
                _approved_answer_var,
                _approved_comment_var,
                _approved_id_var,
                _builtin_approval_var,
                _rule_workflow_id_var,
                _rule_context_var,
                _grant_dispatch_var,
                _grant_binding_var,
                approval_edit.held_call,
                mcp_approval_outcomes,
            ):
                var.set(None)
            _bypass_approval_var.set(False)
            _is_proxy_translation_var.set(False)
            _approved_identity.set(identity)
            _approved_mcp_route.set(
                (str(binding["server_id"]), binding.get("upstream_name"))
                if source == "mcp"
                else None
            )
            approval_edit.changed_run.set(
                approval_edit.ChangedRun(request_id, name, source, dict(arguments))
            )
            call = {
                **arguments,
                **({"justification": reasoning} if reasoning else {}),
            }
            if getattr(caller, "discovery_mode", False) is True:
                return await self.call_tool(
                    "call_tool", {"name": name, "arguments": call}
                )
            return await self.call_tool(name, call)

        # A task has a context of its own, so none of the above leaks back.
        return await asyncio.create_task(send())

    async def _run_approved_call(self, request_id: str) -> dict[str, Any]:
        """Run an approved call through the one path that runs it only once.

        ``get_approval_status`` checks that the caller continues the parked
        run, claims the request and stores the result.

        Args:
            request_id: The approval request.

        Returns:
            Its decoded response, empty when it could not be read.
        """
        result = await super().call_tool(
            "get_approval_status", {"request_id": request_id}
        )
        for block in result.content or []:
            try:
                decoded = json.loads(getattr(block, "text", ""))
            except ValueError:
                continue
            if isinstance(decoded, dict):
                return decoded
        return {}

    async def _enforce_sensitive_result_policy(
        self,
        user_context: UserContext,
        *,
        config: Any,
        detector_config: Any,
        client_tool_name: str,
        server_name: str,
        managed_agent_id: Optional[str],
        result: Any,
        correlation_id: Optional[str],
        snapshot: GrantDispatchSnapshot | None = None,
    ) -> Any:
        """Apply ``tool.result`` sensitive-data rules to an executed result.

        deny replaces the result with a refusal; require_approval holds the
        result on the approval workflow and releases it only when approved;
        notify records a notice and returns the result unchanged. An error a
        tool returns is a result like any other. Only Preloop's own refusals
        skip the rules, because no tool ran. Private results also redact error
        echoes without issuing new handles.
        """
        if result is None:
            return result
        live_rules = [
            rule
            for rule in sensitive_tool_policy.applicable_rules(
                config,
                "tool.result",
                tool_name=client_tool_name,
                server_name=server_name,
                managed_agent_id=managed_agent_id,
            )
            if rule.redact_upstream and rule.scans_types()
        ]
        restore = snapshot.restoration if snapshot else None
        private = bool(restore or any(rule.restore_to for rule in live_rules))

        async def release() -> Any:
            if not private:
                return result
            return await asyncio.to_thread(
                placeholders.rewrite_result,
                result,
                caller=user_context,
                config=config,
                rules=live_rules,
                detectors=detector_config or sensitive_tool_policy.DetectorConfig(),
                server=server_name,
                tool=client_tool_name,
                extra_types=restore.types if restore else (),
            )

        if private:
            _proxied_raw_result_var.set(None)
            _tool_error_detail_var.set(None)
        if getattr(result, "is_error", False) and _tool_outcome_var.get(None) in (
            TOOL_CALL_STATUS_REFUSED,
            AUDIT_TOOL_CALL_PENDING_APPROVAL,
        ):
            return await release()
        outcome = await asyncio.get_event_loop().run_in_executor(
            None,
            lambda: _evaluate_sensitive_tool_target(
                config=config,
                detector_config=detector_config,
                target="tool.result",
                payload=result,
                tool_name=client_tool_name,
                server_name=server_name,
                managed_agent_id=managed_agent_id,
                runtime_session_id=user_context.runtime_session_id,
                account_id=user_context.account_id,
                user_id=user_context.user_id,
                correlation_id=correlation_id,
            ),
        )
        if outcome.action in ("allow", "notify", "redact"):
            category = outcome.segment_redaction_category()
            if category is not None:
                # A classifier redact rule flagged the result: the agent
                # receives the call's result with its text replaced.
                return _segment_redacted_result(result, category)
            if private:
                return await release()
            upstream_types = outcome.upstream_redaction_types(config)
            if upstream_types:
                # redact_upstream on tool.result: the agent sees redacted text.
                return sensitive_tool_policy.redact_tool_result(
                    result,
                    (
                        detector_config or sensitive_tool_policy.DetectorConfig()
                    ).with_types(upstream_types),
                )
            return result
        if outcome.action == "deny":
            return _wrapper_tool_error(
                _sensitive_denial_text(outcome, where="the tool result"),
                status=TOOL_CALL_STATUS_REFUSED,
            )
        # A previous approval was for dispatch, never for a new result hold.
        if private and _bypass_approval_var.get(False):
            return _wrapper_tool_error(
                "Result withheld: separate approval required.", status="refused"
            )
        # require_approval: hold the result until a human decides.
        workflow_id = await asyncio.get_event_loop().run_in_executor(
            None,
            _resolve_approval_workflow_id,
            user_context.account_id,
            outcome.approval_workflow,
        )
        if not workflow_id:
            logger.error(
                f"Tool '{client_tool_name}' result matched sensitive data rule "
                f"'{outcome.rule_id}' (require_approval) but no approval "
                "workflow is configured. Withholding the result."
            )
            return _wrapper_tool_error(
                f"Result withheld: tool '{client_tool_name}' requires approval "
                "but no approval route is configured for this account.",
                status=TOOL_CALL_STATUS_REFUSED,
            )
        from preloop.services.approval_helper import require_approval

        summary = outcome.detector_summary()
        rule_context = {**(outcome.rule_context() or {}), "target": "tool.result"}
        if private:
            rule_context["approver_view"] = "redacted"
        result_text = sensitive_tool_policy.result_text(result)
        approved, error = await require_approval(
            tool_name=client_tool_name,
            tool_source="mcp" if snapshot else "builtin",
            account_id=user_context.account_id,
            mcp_server_id=snapshot.client_config["server_id"] if snapshot else None,
            upstream_name=snapshot.upstream_name if snapshot else None,
            arguments={
                "target": "tool.result",
                "rule_id": outcome.rule_id,
                "detector_summary": summary,
                "text_sha256": summary
                and (outcome.summary or outcome.scan).text_sha256,
            },
            workflow_id=str(workflow_id),
            correlation_id=correlation_id,
            rule_context=rule_context,
            **(
                {
                    "held_content": {
                        "segments": [
                            {
                                "role": "tool",
                                "text": result_text,
                                "spans": rule_context.get("held_spans", {}).get(
                                    "result", []
                                ),
                                "flagged": bool(summary.get("classifier.flagged")),
                            }
                        ]
                    }
                }
                if rule_context.get("approver_view") != "redacted"
                else {}
            ),
        )
        if approved:
            runtime = getattr(outcome, "classifier_runtime", None)
            classified = getattr(outcome.summary, "classifier", None)
            if runtime is not None and classified is not None:
                # An approved segment does not ask again in this session.
                await asyncio.get_event_loop().run_in_executor(
                    None, runtime.record_approval, outcome.rule_id, classified
                )
            return await release()
        return _wrapper_tool_error(
            error or "Result withheld: approval was not granted.",
            status=TOOL_CALL_STATUS_REFUSED,
        )

    async def _call_upstream_with_approval(
        self,
        client: Any,
        snapshot: GrantDispatchSnapshot,
        user_context: UserContext,
        arguments: dict[str, Any],
        *,
        ctx: Any,
        correlation_id: Optional[str],
    ) -> Any:
        """Hold an opted-in scope refusal and retry this server exactly once."""
        from preloop.services.approval_helper import (
            require_approval,
            consume_last_approval_meta,
        )
        from preloop.services.external_approval import (
            handoff_reference,
            outcome_error,
            scope_refusal,
            scope_refusal_detail,
            scope_replay,
        )

        replay = scope_replay.get()
        write = current_write.get()
        if write and (replay or not write.matches(snapshot, arguments)):
            mcp_code_gateway.refuse_script()
            return _wrapper_tool_error("Code Mode write changed", status="refused")
        if replay and (
            replay.get("server_id") != snapshot.client_config["server_id"]
            or replay.get("upstream_name") != snapshot.upstream_name
        ):
            return _wrapper_tool_error(
                outcome_error("retry refused", replay.get("external_reference")),
                status="refused",
            )
        if replay:
            grant = await _evaluate_snapshot_grant(snapshot, force=True)
            if grant is not None:
                binding = _grant_binding_var.get(None)
                if binding is not None:
                    binding.clear()
                    binding.update(deepcopy(grant.binding))
                else:
                    _grant_binding_var.set(deepcopy(grant.binding))
                if grant.deny_reason:
                    await _record_grant_denial(
                        snapshot.account_id,
                        snapshot.tool_name,
                        grant,
                        user_id=user_context.user_id,
                        user_context=user_context,
                        snapshot=snapshot,
                        correlation_id=correlation_id,
                    )
                    return _wrapper_tool_error(
                        outcome_error(
                            "approved but grant refused",
                            replay.get("external_reference"),
                        ),
                        status="refused",
                    )
            client = await get_mcp_client_pool().get_client(**snapshot.client_config)
        from preloop.services.db_executor import run_db_async
        from preloop.services.mcp_client_pool import MCPConnectionChangedError

        async def verify_dispatch(current: GrantDispatchSnapshot) -> bool:
            return await run_db_async(
                lambda db: check_dispatch(db, current, user_context, touch=True)
            )

        async def verify_write() -> bool:
            # Run after session setup, directly before the SDK sends tools/call.
            assert write is not None
            if snapshot.grant_revision and not await verify_dispatch(snapshot):
                return False
            if not write.matches(snapshot, arguments):
                return False
            write.dispatched = True
            return True

        async def verify_private() -> bool:
            # Check every transport attempt, including read retries, after setup.
            current, _ = await asyncio.to_thread(
                _load_sensitive_data_policy, snapshot.account_id
            )
            try:
                _, binding = await asyncio.to_thread(
                    _check_placeholders,
                    arguments,
                    user_context,
                    current,
                    snapshot,
                    snapshot.restore_schema,
                )
            except placeholders.PlaceholderError:
                return False
            if binding != snapshot.restoration:
                return False
            if write:
                return await verify_write()
            return not snapshot.grant_revision or await verify_dispatch(snapshot)

        outbound = arguments
        if snapshot.restoration:
            try:
                current, _ = await asyncio.to_thread(
                    _load_sensitive_data_policy, snapshot.account_id
                )
                outbound, outbound_binding = await asyncio.to_thread(
                    _check_placeholders,
                    arguments,
                    user_context,
                    current,
                    snapshot,
                    snapshot.restore_schema,
                )
                if outbound_binding != snapshot.restoration:
                    raise placeholders.PlaceholderError(
                        "Placeholder arguments changed."
                    )
            except placeholders.PlaceholderError as error:
                return _wrapper_tool_error(str(error), status="refused")
        try:
            options: dict[str, Any] = {}
            if write:
                options.update(reviewed_write=True, before_dispatch=verify_write)
            else:
                if snapshot.read_only_arguments == arguments:
                    options["read_only"] = True
                if snapshot.grant_revision:
                    options["before_dispatch"] = lambda: verify_dispatch(snapshot)
            if snapshot.restoration:
                options["before_dispatch"] = verify_private
            result = await client.call_tool(
                snapshot.upstream_name,
                outbound,
                correlation_id=correlation_id,
                **options,
            )
        except MCPConnectionChangedError as exc:
            if write:
                mcp_code_gateway.refuse_script()
            if snapshot.restoration:
                return _wrapper_tool_error(
                    "Placeholder expired or dispatch permission changed.",
                    status="refused",
                )
            return _wrapper_tool_error(str(exc), status="refused")
        except Exception as exc:
            if snapshot.restoration:
                return _wrapper_tool_error("Private delivery failed.", status="failed")
            if write:
                raise
            if replay:
                return _wrapper_tool_error(
                    outcome_error(
                        "approved but retry failed", replay.get("external_reference")
                    ),
                    status="failed",
                )
            if not scope_refusal(exc):
                raise
            refusal = exc
        else:
            if snapshot.restoration:
                # Never turn an upstream echo into a scope retry or approval.
                if getattr(result, "is_error", False):
                    return _wrapper_tool_error(
                        "Private delivery failed.", status="failed"
                    )
                return result
            if replay:
                if getattr(result, "is_error", False):
                    return _wrapper_tool_error(
                        outcome_error(
                            "approved but retry refused",
                            replay.get("external_reference"),
                        ),
                        status="failed",
                    )
                return result
            if write or not scope_refusal(result):
                return result
            refusal = result

        auth = snapshot.client_config.get("auth_config")
        workflow_id = auth.get("approval_workflow") if isinstance(auth, dict) else None
        if (
            not isinstance(auth, dict)
            or auth.get("on_insufficient_scope") != "request_approval"
            or not workflow_id
        ):
            if isinstance(refusal, Exception):
                raise refusal
            return refusal

        refusal_detail = scope_refusal_detail(refusal)
        assert refusal_detail is not None
        # Record the refused attempt before approval_created, using the same
        # redaction and durable-outbox handling as every governed refusal.
        fields = await asyncio.to_thread(
            self._audit_refused_tool_call,
            user_context,
            client_tool_name=snapshot.tool_name,
            arguments=arguments,
            reason=refusal_detail.reason,
            correlation_id=correlation_id,
            audit_result="upstream_error",
            error_code="insufficient_scope",
            upstream_identity=snapshot.identity,
            server_name=snapshot.server_name,
        )
        await asyncio.to_thread(
            self._persist_tool_call_activity,
            user_context,
            tool_name=snapshot.tool_name,
            client_tool_name=snapshot.tool_name,
            server_name=snapshot.server_name,
            status="failed",
            summary="Upstream refused the call: insufficient_scope",
            arguments=arguments,
            correlation_id=correlation_id,
            audit_fields=fields,
        )
        reference_token = handoff_reference.set(None)
        try:
            approved, error = await require_approval(
                tool_name=snapshot.tool_name,
                tool_source="mcp",
                account_id=snapshot.account_id,
                arguments=arguments,
                ctx=ctx,
                workflow_id=str(workflow_id),
                correlation_id=correlation_id,
                server_name=snapshot.server_name,
                mcp_server_id=snapshot.client_config["server_id"],
                upstream_name=snapshot.upstream_name,
                rule_context={
                    "source": "upstream_scope_refusal",
                    "server_id": snapshot.client_config["server_id"],
                    "upstream_name": snapshot.upstream_name,
                },
            )
            reference = handoff_reference.get()
            if not approved:
                if _is_pending_approval_payload(error):
                    return _wrapper_tool_error(error, status="refused")
                meta = consume_last_approval_meta() or {}
                status = meta.get("status", "not approved")
                return _wrapper_tool_error(
                    outcome_error(status, reference), status="refused"
                )

            # Resolve current credentials but never retarget an approved call
            # to a different server or upstream tool after a catalogue edit.
            fresh, _ = await _prepare_grant_dispatch(
                snapshot.account_id,
                snapshot.tool_name,
                introspect=False,
                caller=user_context,
            )
            if (
                fresh is None
                or fresh.client_config["server_id"]
                != snapshot.client_config["server_id"]
                or fresh.identity != snapshot.identity
                or fresh.upstream_name != snapshot.upstream_name
            ):
                return _wrapper_tool_error(
                    outcome_error("retry refused", reference), status="refused"
                )
            grant = await _evaluate_snapshot_grant(fresh, force=True)
            if grant is not None:
                binding = _grant_binding_var.get(None)
                if binding is not None:
                    binding.clear()
                    binding.update(deepcopy(grant.binding))
                else:
                    _grant_binding_var.set(deepcopy(grant.binding))
                if grant.deny_reason:
                    await _record_grant_denial(
                        fresh.account_id,
                        fresh.tool_name,
                        grant,
                        user_id=user_context.user_id,
                        user_context=user_context,
                        snapshot=fresh,
                        correlation_id=correlation_id,
                    )
                    return _wrapper_tool_error(
                        outcome_error("approved but grant refused", reference),
                        status="refused",
                    )
            denial = await self._restricted_runtime_denial(user_context, fresh)
            denial = denial or await self._halt_dispatch_denial(snapshot.account_id)
            if denial:
                return _wrapper_tool_error(
                    outcome_error("retry refused", reference), status="refused"
                )
            retry_client = await get_mcp_client_pool().get_client(**fresh.client_config)
            denial = await self._halt_dispatch_denial(snapshot.account_id)
            denial = denial or await self._grant_dispatch_denial(fresh, user_context)
            if denial:
                return _wrapper_tool_error(
                    outcome_error("retry refused", reference), status="refused"
                )
            try:
                retried = await retry_client.call_tool(
                    fresh.upstream_name,
                    arguments,
                    correlation_id=correlation_id,
                    **(
                        {"read_only": True}
                        if snapshot.read_only_arguments == arguments
                        else {}
                    ),
                    **(
                        {"before_dispatch": lambda: verify_dispatch(fresh)}
                        if fresh.grant_revision
                        else {}
                    ),
                )
            except Exception as retry_error:
                return _wrapper_tool_error(
                    outcome_error(
                        "approved but retry refused"
                        if scope_refusal(retry_error)
                        else "approved but retry failed",
                        reference,
                    ),
                    status="failed",
                )
            if getattr(retried, "is_error", False):
                return _wrapper_tool_error(
                    outcome_error("approved but retry refused", reference),
                    status="failed",
                )
            return retried
        except Exception:
            logger.error("External approval retry could not complete")
            return _wrapper_tool_error(
                outcome_error("retry unavailable", handoff_reference.get()),
                status="failed",
            )
        finally:
            handoff_reference.reset(reference_token)

    async def _observe_mcp_dispatch(
        self, snapshot: GrantDispatchSnapshot, user_context: UserContext
    ) -> None:
        """Publish a safe identity-only extension event off the event loop."""
        from preloop.services.mcp_observation import publish_dispatch_observation

        if snapshot.failing:
            await asyncio.to_thread(
                _record_mcp_server_contact,
                snapshot.client_config["server_id"],
                unreachable=None,
            )
        await asyncio.to_thread(
            publish_dispatch_observation,
            account_id=snapshot.account_id,
            server_id=snapshot.client_config["server_id"],
            registry_revision=snapshot.registry_revision,
            runtime_session_id=getattr(user_context, "runtime_session_id", None),
        )

    def _persist_tool_call_activity(
        self,
        user_context: UserContext,
        *,
        tool_name: str,
        client_tool_name: str,
        status: str,
        summary: Optional[str],
        arguments: Optional[dict[str, Any]],
        correlation_id: Optional[str],
        server_name: str | None = BUILTIN_SERVER_NAME,
        elapsed_ms: Optional[int] = None,
        storage_config: Any = None,
        audit_fields: Optional[dict[str, Any]] = None,
    ) -> None:
        """Write one governed tool-call outcome and fan it out to live streams.

        This is the single place a usage row is created for a governed call,
        whether it succeeded, was refused before execution, or failed in
        transport. The ``arguments`` payload is reduced to a bounded summary
        (key names and sizes) so the row can flag an oversized or malformed
        call without retaining customer data.
        """
        from preloop.services.audit import get_audit_service

        # Also cover secondary refusal paths inside the proxy wrapper.
        if mcp_code_gateway.read_only_call.get() is not None:
            arguments = None
            summary = None

        # Only a successful dispatch should end one-time credential setup.
        if (
            status == TOOL_CALL_STATUS_SUCCEEDED
            and getattr(user_context, "runtime_principal_type", None) == "managed_agent"
            and user_context.managed_agent_id
            and user_context.api_key_id
            and user_context.user_id is None
        ):
            from preloop.services.mcp_client_usage import record_agent_tool_use

            record_agent_tool_use(user_context.api_key_id)

        if outbox_enabled() and audit_fields is None:
            raise ValueError("Durable tool outcomes require audit fields")
        durable_fields = audit_fields if outbox_enabled() else None
        agent_id = getattr(user_context, "managed_agent_id", None)
        if getattr(user_context, "runtime_principal_type", None) == "managed_agent":
            agent_id = user_context.runtime_principal_id
        completed = bool(
            agent_id and status in {TOOL_CALL_STATUS_SUCCEEDED, TOOL_CALL_STATUS_FAILED}
        )

        def record_request(db: Session) -> None:
            """Count once at completion, whether or not a runtime session exists."""
            if completed:
                from preloop.models.crud import crud_managed_agent

                crud_managed_agent.record_mcp_call(
                    db,
                    account_id=user_context.account_id,
                    agent_id=str(agent_id),
                    api_key_id=user_context.api_key_id,
                    succeeded=status == TOOL_CALL_STATUS_SUCCEEDED,
                    elapsed_ms=elapsed_ms,
                )

        if not getattr(user_context, "runtime_session_id", None):
            if durable_fields is not None or completed:
                from preloop.models.db.session import get_session_factory

                with get_session_factory()() as db:
                    record_request(db)
                    if durable_fields is not None:
                        get_audit_service().enqueue_in_transaction(
                            db, "log_tool_call", **durable_fields
                        )
                    db.commit()
            return

        from preloop.models.crud import crud_runtime_session_activity
        from preloop.services.account_realtime import (
            ACCOUNT_TOPIC_AUDIT,
            ACCOUNT_TOPIC_GATEWAY_ACTIVITY,
            ACCOUNT_TOPIC_MANAGED_AGENTS,
            ACCOUNT_TOPIC_RUNTIME_SESSIONS,
            build_account_event,
            emit_account_event,
        )

        # Error and result text can carry values; apply the account's redact
        # rules before the row is written (#1123).
        scope_agent_id = getattr(user_context, "managed_agent_id", None)
        bounded_summary = None
        if server_name is not None:
            bounded_summary = _bounded_summary(
                apply_storage_redaction(
                    user_context.account_id,
                    summary,
                    scope=StorageScope(
                        tool_name=client_tool_name,
                        server_name=server_name,
                        managed_agent_id=scope_agent_id,
                    ),
                    config=storage_config,
                )
            )
        arguments_summary = _summarize_arguments(arguments)
        # An unsalted hash of the arguments can be confirmed offline from a
        # guessed value, so a call under a reference-only rule keeps none.
        reference_only = server_name is None or _reference_only_in_scope(
            user_context.account_id,
            tool_name=client_tool_name,
            server_name=server_name,
            managed_agent_id=scope_agent_id,
            config=storage_config,
        )
        arguments_hash = (
            None if reference_only or arguments is None else _hash_arguments(arguments)
        )
        from datetime import datetime, timedelta, timezone

        ended_at = datetime.now(timezone.utc)
        metadata: dict[str, Any] = {
            "correlation_id": correlation_id,
            # Key names and sizes only: the usage timeline must never
            # carry the argument payload. arguments_hash lets loop
            # detection tell same-shape calls apart.
            "arguments_summary": arguments_summary,
            "arguments_hash": arguments_hash,
        }
        if client_tool_name == "add_comment":
            from preloop.services.fleet_code_activity import pull_request_target

            # A boolean, not the target: lets the Fleet Map count PR comments.
            if pull_request_target(arguments):
                metadata["code_target"] = "pull_request"
        from preloop.services.fleet_work_refs import classify_tool_call

        # Verb, object reference and repository only, never the arguments.
        work_ref = (
            classify_tool_call(server_name, client_tool_name, arguments)
            if server_name is not None
            else None
        )
        if work_ref is not None:
            metadata["work_ref"] = work_ref
        if elapsed_ms is not None:
            # Parsed "detected" markers are stamped at call start; this row
            # is stamped at call end. started_at lets the timeline match
            # them across the whole call, not a fixed 5s window.
            started_at = ended_at - timedelta(milliseconds=max(int(elapsed_ms), 0))
            metadata["started_at"] = started_at.isoformat()
        # Persist the client-visible name so the execution timeline can match
        # recorded rows to parsed markers (proxied tools use an internal
        # account_<id>_<tool> name only for FastMCP dispatch).
        persisted_tool_name = client_tool_name
        db = next(get_db())
        try:
            record_request(db)
            activity = crud_runtime_session_activity.log_tool_call(
                db,
                account_id=user_context.account_id,
                runtime_session_id=user_context.runtime_session_id,
                flow_execution_id=user_context.flow_execution_id,
                api_key_id=user_context.api_key_id,
                server_name=server_name,
                tool_name=persisted_tool_name,
                status=status,
                summary=bounded_summary,
                metadata=metadata,
                timestamp=ended_at,
                commit=durable_fields is None,
            )
            if durable_fields is not None:
                get_audit_service().enqueue_in_transaction(
                    db, "log_tool_call", **durable_fields
                )
                db.commit()
                db.refresh(activity)
            activity_timestamp = (
                activity.timestamp.isoformat() if activity.timestamp else None
            )
            if status == TOOL_CALL_STATUS_SUCCEEDED:
                from preloop.services.outcome_matching import match_tool_call

                # Account-defined outcomes. Arguments are compared here and
                # never stored; a failure leaves the row and result as is.
                match_tool_call(
                    db,
                    user_context=user_context,
                    activity=activity,
                    arguments=arguments,
                    reference_only=reference_only,
                    storage_config=storage_config,
                )
            managed_agent = None
            if (
                user_context.runtime_principal_type
                and user_context.runtime_principal_id
            ):
                from preloop.models.crud import crud_managed_agent

                managed_agent = crud_managed_agent.get_by_source(
                    db,
                    account_id=user_context.account_id,
                    session_source_type=user_context.runtime_principal_type,
                    session_source_id=user_context.runtime_principal_id,
                )
            emit_account_event(
                build_account_event(
                    account_id=user_context.account_id,
                    topic=ACCOUNT_TOPIC_RUNTIME_SESSIONS,
                    event_type="runtime_session_updated",
                    payload={
                        "runtime_session_id": str(user_context.runtime_session_id),
                        "session_source_type": user_context.runtime_principal_type,
                        "session_source_id": user_context.runtime_principal_id,
                        "session_reference": user_context.runtime_principal_name,
                        "runtime_principal_type": user_context.runtime_principal_type,
                        "runtime_principal_id": user_context.runtime_principal_id,
                        "runtime_principal_name": user_context.runtime_principal_name,
                        "last_activity_at": activity_timestamp,
                        "tool_name": persisted_tool_name,
                        "server_name": server_name,
                        "status": status,
                    },
                    runtime_session_id=user_context.runtime_session_id,
                    execution_id=user_context.flow_execution_id,
                )
            )
            emit_account_event(
                build_account_event(
                    account_id=user_context.account_id,
                    topic=ACCOUNT_TOPIC_GATEWAY_ACTIVITY,
                    event_type="mcp_call",
                    payload={
                        "runtime_session_id": str(user_context.runtime_session_id),
                        "runtime_principal_type": user_context.runtime_principal_type,
                        "runtime_principal_id": user_context.runtime_principal_id,
                        "runtime_principal_name": user_context.runtime_principal_name,
                        "managed_agent_id": str(managed_agent.id)
                        if managed_agent is not None
                        else user_context.managed_agent_id,
                        "api_key_id": user_context.api_key_id,
                        "api_key_name": user_context.api_key_name,
                        "server_name": server_name,
                        "tool_name": persisted_tool_name,
                        "status": status,
                        "summary": bounded_summary,
                        "correlation_id": correlation_id,
                        "timestamp": activity_timestamp,
                    },
                    runtime_session_id=user_context.runtime_session_id,
                    execution_id=user_context.flow_execution_id,
                )
            )
            emit_account_event(
                build_account_event(
                    account_id=user_context.account_id,
                    topic=ACCOUNT_TOPIC_AUDIT,
                    event_type="audit_event",
                    payload={
                        "action": "tool_call",
                        "runtime_session_id": str(user_context.runtime_session_id),
                        "runtime_principal_type": user_context.runtime_principal_type,
                        "runtime_principal_id": user_context.runtime_principal_id,
                        "runtime_principal_name": user_context.runtime_principal_name,
                        "tool_name": persisted_tool_name,
                        "server_name": server_name,
                        "status": status,
                        "correlation_id": correlation_id,
                    },
                    runtime_session_id=user_context.runtime_session_id,
                    execution_id=user_context.flow_execution_id,
                )
            )
            if status == TOOL_CALL_STATUS_SUCCEEDED:
                from preloop.services.fleet_code_activity import (
                    emit_code_tool_event,
                )

                emit_code_tool_event(
                    account_id=user_context.account_id,
                    tool_name=persisted_tool_name,
                    metadata=metadata,
                    managed_agent_id=str(managed_agent.id)
                    if managed_agent is not None
                    else getattr(user_context, "managed_agent_id", None),
                    flow_id=getattr(user_context, "flow_id", None),
                    execution_id=user_context.flow_execution_id,
                    runtime_session_id=user_context.runtime_session_id,
                    timestamp=activity_timestamp,
                )
            if managed_agent is not None:
                emit_account_event(
                    build_account_event(
                        account_id=user_context.account_id,
                        topic=ACCOUNT_TOPIC_MANAGED_AGENTS,
                        event_type="managed_agent_updated",
                        payload={
                            "agent_id": str(managed_agent.id),
                            "runtime_session_id": str(user_context.runtime_session_id),
                            "display_name": user_context.runtime_principal_name,
                            "session_source_type": user_context.runtime_principal_type,
                            "session_source_id": user_context.runtime_principal_id,
                            "last_seen_at": activity_timestamp,
                            "tool_name": persisted_tool_name,
                            "server_name": server_name,
                            "status": status,
                        },
                        runtime_session_id=user_context.runtime_session_id,
                        execution_id=user_context.flow_execution_id,
                    )
                )
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _persist_playwright_browser_step(
        self,
        user_context: UserContext,
        *,
        client_tool_name: str,
        arguments: Optional[dict[str, Any]],
        status: str,
        correlation_id: Optional[str],
        raw_result: Any,
    ) -> None:
        """Write one ``browser_step`` for a proxied Playwright MCP tool call.

        Runs after the ``tool_call`` row for the same call. The step reuses
        the call's correlation id as ``source_step_id``, so the two rows join
        and a repeated derivation is a no-op. For ``browser_take_screenshot``
        the first image in the upstream result becomes the step's screenshot
        artifact, validated and bounded the same way as an image posted to
        the browser-steps API. Nothing here changes what the agent receives.

        Skipped when the call has no runtime session, when
        ``mcp_playwright_derive_browser_steps`` is off, when the tool is not a
        mapped Playwright tool, or when the call was refused before it
        reached the browser.

        Args:
            user_context: Caller identity; supplies account and session.
            client_tool_name: Tool name as the agent called it.
            arguments: Client-facing arguments of the call.
            status: ``tool_call`` activity status of the call.
            correlation_id: Correlation id shared with the ``tool_call`` row.
            raw_result: Raw MCP content list from upstream, or ``None``.
        """
        from preloop.config import settings
        from preloop.services.playwright_steps import is_playwright_tool

        if not getattr(user_context, "runtime_session_id", None):
            return
        if not settings.mcp_playwright_derive_browser_steps:
            return
        if not is_playwright_tool(client_tool_name) or not correlation_id:
            return

        from preloop.models.crud import crud_runtime_session_activity
        from preloop.schemas.browser_step import ERROR_STORAGE_BUDGET_EXHAUSTED
        from preloop.services.browser_steps import (
            attach_screenshot,
            enforce_session_screenshot_bound,
            screenshot_bytes_error,
        )
        from preloop.services.playwright_steps import derive_step, extract_screenshot
        from preloop.services.session_search_index import index_browser_step

        account_id = uuid.UUID(str(user_context.account_id))
        runtime_session_id = uuid.UUID(str(user_context.runtime_session_id))

        db = next(get_db())
        try:
            step_index = crud_runtime_session_activity.next_browser_step_index(
                db, runtime_session_id=runtime_session_id
            )
            step = derive_step(
                tool_name=client_tool_name,
                arguments=arguments,
                status=status,
                correlation_id=correlation_id,
                step_index=step_index,
            )
            if step is None:
                return
            row, created = crud_runtime_session_activity.log_browser_step(
                db,
                account_id=account_id,
                runtime_session_id=runtime_session_id,
                api_key_id=user_context.api_key_id,
                step=step,
                commit=False,
            )
            if not created:
                return

            image: Optional[bytes] = None
            content_type: Optional[str] = None
            if step.action == "screenshot":
                extracted = extract_screenshot(raw_result)
                if extracted is not None:
                    media_type, data = extracted
                    error = screenshot_bytes_error(media_type, data)
                    if error is not None:
                        logger.info(
                            "Skipping Playwright screenshot: step_id=%s", correlation_id
                        )
                    else:
                        image, content_type = data, media_type
            if image is not None and content_type is not None:
                # A full account budget drops the image and keeps the step.
                try:
                    with db.begin_nested():
                        attach_screenshot(
                            db,
                            account_id=account_id,
                            runtime_session_id=runtime_session_id,
                            activity=row,
                            content_type=content_type,
                            data=image,
                            source=step.source,
                            source_ref=step.source_step_id,
                        )
                except ValueError as exc:
                    if str(exc) != ERROR_STORAGE_BUDGET_EXHAUSTED:
                        raise
                    logger.info(
                        "Playwright screenshot for step %s not stored: %s",
                        correlation_id,
                        ERROR_STORAGE_BUDGET_EXHAUSTED,
                    )
                else:
                    enforce_session_screenshot_bound(
                        db,
                        account_id=account_id,
                        runtime_session_id=runtime_session_id,
                    )

            index_browser_step(db, activity=row, commit=False)
            try:
                db.commit()
            except Exception:
                db.rollback()
                raise
        finally:
            db.close()

    def _client_visible_registered_name(
        self, name: str, account_id: Optional[str]
    ) -> str:
        """Strip an ``account_<id>_`` prefix so the usage row matches the client."""
        if not account_id:
            return name
        prefix = f"account_{account_id.replace('-', '_')}_"
        if name.startswith(prefix) and len(name) > len(prefix):
            return name[len(prefix) :]
        return name

    @staticmethod
    def _catalogue_server_name(
        caller: UserContext, name: str, *, proxied_only: bool = False
    ) -> str | None:
        """Return the caller's known server scope for an early refusal."""
        servers = getattr(caller, "mcp_proxy_server_names", None)
        if servers is not None:
            if name in servers:
                return servers[name]
            if not proxied_only and any(
                tool.name == name for tool in (caller.mcp_tools_cache or ())
            ):
                return BUILTIN_SERVER_NAME
        return None

    def _audit_refused_tool_call(
        self,
        user_context: UserContext,
        *,
        client_tool_name: str,
        arguments: Optional[dict[str, Any]],
        reason: str,
        correlation_id: Optional[str],
        grant: Optional[dict[str, Any]] = None,
        upstream_identity: dict[str, str] | None = None,
        audit_result: str = AUDIT_TOOL_CALL_DECLINED,
        error_code: str | None = "refused",
        server_name: str | None = None,
    ) -> Optional[dict[str, Any]]:
        """Write the audit ``tool_call`` row for a call that was not dispatched.

        Status is ``declined`` with a short reason and the call's
        ``correlation_id``, for every caller type. Arguments go through the
        same credential scrub, redact rules and reference-only record as an
        executed call. When the sensitive data block cannot be read (one of
        the refusal causes) only the argument key names are stored, never
        the values. Best effort: an audit failure never changes the refusal.
        """
        try:
            from preloop.plugins.base import get_plugin_manager
            from preloop.services.sensitive_data import storage as storage_module

            if outbox_enabled():
                from preloop.services.audit import get_audit_service

                audit_service = get_audit_service()
            else:
                audit_service = get_plugin_manager().get_service("audit_service")
            if not audit_service:
                return
            account_id = user_context.account_id
            scope_agent_id = getattr(user_context, "managed_agent_id", None)
            if mcp_code_gateway.read_only_call.get() is not None:
                arguments = None
                reason = "Code Mode operation refused"
            # Without a known route we cannot tell which server's policy applies.
            tool_args: Any = {
                "arguments_withheld": True,
                "arg_keys": sorted(str(k) for k in (arguments or {})),
            }
            tool_source = None
            if server_name is not None:
                proxies = getattr(user_context, "mcp_proxy_server_names", None) or {}
                builtin = (
                    server_name == BUILTIN_SERVER_NAME
                    and client_tool_name not in proxies
                )
                tool_source = "builtin" if builtin else "mcp"
                try:
                    if storage_module.has_cached_config(account_id):
                        config = storage_module.cached_config(account_id)
                    else:
                        # A strict read keeps values out of the audit if policy fails to load.
                        config = storage_module._load_config(account_id)
                        storage_module.prime_cache(account_id, config)
                    tool_args = apply_storage_redaction(
                        account_id,
                        redact_dict(arguments or {}),
                        scope=StorageScope(
                            target="tool.args",
                            tool_name=client_tool_name,
                            server_name=server_name,
                            managed_agent_id=scope_agent_id,
                        ),
                        config=config,
                    )
                except Exception:
                    logger.warning(
                        "Sensitive data policy unavailable; refused call audited "
                        "with argument names only"
                    )
            audit_fields = dict(
                account_id=uuid.UUID(str(account_id)),
                user_id=uuid.UUID(str(user_context.user_id))
                if user_context.user_id
                else None,
                tool_name=client_tool_name,
                tool_args=tool_args,
                result=audit_result,
                duration_ms=0,
                policy_decision=None,
                # The guard that refused the call (kill switch, availability,
                # justification, ...). Audit services without error_reason
                # support (#1280) still show why the call was declined.
                rule_matched=_short_reason(reason),
                correlation_id=correlation_id,
                runtime_session_id=user_context.runtime_session_id,
                runtime_principal_type=user_context.runtime_principal_type,
                runtime_principal_id=user_context.runtime_principal_id,
                runtime_principal_name=user_context.runtime_principal_name,
                api_key_id=user_context.api_key_id,
                api_key_name=user_context.api_key_name,
                **_audit_grant_kwargs(audit_service, grant),
                **_audit_error_kwargs(
                    audit_service,
                    error_code,
                    _short_reason(reason) if error_code else None,
                    upstream_identity,
                    tool_source=tool_source,
                    server_name=server_name,
                ),
            )
            if not outbox_enabled():
                audit_service.log_tool_call_async(
                    db_factory=lambda: next(get_db()), **audit_fields
                )
            return audit_fields
        except Exception as audit_err:
            logger.debug(
                "Failed to audit refused tool call: %s", type(audit_err).__name__
            )

    def _record_attributed_refusal(
        self,
        name: str,
        arguments: Optional[dict[str, Any]],
        text: str,
        *,
        account_id: Optional[str] = None,
        upstream_identity: dict[str, str] | None = None,
        server_name: str | None = None,
    ) -> None:
        """Persist a refused row when this request already has a session.

        Denials that return before the governed ``call_tool`` path still
        belong on the timeline. A replay with no HTTP context has no
        session to attribute, and stays silent.
        """
        user_context = self._get_current_user_context()
        if user_context is None:
            return
        owner = account_id or getattr(user_context, "account_id", None)
        client_tool_name = self._client_visible_registered_name(name, owner)
        if server_name is None:
            server_name = self._catalogue_server_name(
                user_context, client_tool_name, proxied_only=name != client_tool_name
            )
        correlation_id = _correlation_id_var.get(None) or str(uuid.uuid4())
        audit_fields = self._audit_refused_tool_call(
            user_context,
            client_tool_name=client_tool_name,
            arguments=arguments,
            reason=text,
            upstream_identity=upstream_identity,
            correlation_id=correlation_id,
            server_name=server_name,
        )
        try:
            self._persist_tool_call_activity(
                user_context,
                tool_name=name,
                client_tool_name=client_tool_name,
                server_name=server_name,
                status=TOOL_CALL_STATUS_REFUSED,
                audit_fields=audit_fields,
                summary=text,
                arguments=arguments,
                correlation_id=correlation_id,
            )
        except Exception as exc:  # pragma: no cover - best effort only
            logger.debug("Failed to persist refused tool call '%s': %s", name, exc)

    async def _tool_set_refusal(
        self,
        caller: UserContext,
        name: str,
        snapshot: GrantDispatchSnapshot | None = None,
        *,
        consider_builtin: bool = False,
        arguments: dict[str, Any] | None = None,
    ) -> str | None:
        """Check the current owner before policy and the concrete upstream before dispatch."""
        surface = getattr(caller, "tool_surface", None)
        if surface is None:
            return None
        if (
            consider_builtin
            and surface.allows(None, name)
            and any(tool["name"] == name for tool in BUILTIN_TOOLS)
        ):
            return None
        if (
            snapshot is not None
            and arguments is None
            and surface.allows(
                uuid.UUID(snapshot.client_config["server_id"]), snapshot.upstream_name
            )
        ):
            return None

        def check() -> bool:
            from preloop.services.tool_set_access import record_denial
            from preloop.models.db.session import get_session_factory

            with get_session_factory()() as db:
                server_id, upstream = None, name
                if snapshot is not None:
                    server_id = uuid.UUID(snapshot.client_config["server_id"])
                    upstream = snapshot.upstream_name
                elif surface.enabled:
                    server = _resolve_proxied_tool_server(
                        db, caller.account_id, name, caller
                    )
                    if server:
                        server_id = server.id
                        upstream = _upstream_tool_name(server.tool_prefix, name)
                decision, set_name, rule = surface.decision(
                    server_id, upstream, arguments
                )
                if decision != "deny" and (
                    server_id or any(tool["name"] == name for tool in BUILTIN_TOOLS)
                ):
                    return True
                record_denial(db, caller, name, set_name, rule)
                return False

        if await asyncio.to_thread(check):
            return None
        return "Access denied: tool outside the selected tool set (tool_set_denied)"

    async def _restricted_runtime_denial(
        self,
        user_context: UserContext,
        snapshot: GrantDispatchSnapshot | None = None,
        *,
        invocation: bool = True,
    ) -> Optional[str]:
        """Authorize fresh policy/session state; a missing exact resource denies."""
        if getattr(user_context, "credential_type", "legacy") != "restricted_runtime":
            return None
        if invocation and snapshot is None:
            return "Access denied: restricted runtime requires an exact MCP resource"
        api_key_id = user_context.api_key_id
        if not api_key_id:
            return "Access denied: restricted runtime credential identity unavailable"

        def check() -> None:
            from preloop.models.crud import crud_restricted_runtime

            db = next(get_db())
            try:
                if (
                    snapshot is not None
                    and snapshot.account_id != user_context.account_id
                ):
                    raise ValueError("resource account mismatch")
                crud_restricted_runtime.authorize(
                    db,
                    account_id=uuid.UUID(user_context.account_id),
                    api_key_id=uuid.UUID(api_key_id),
                    scope="mcp:write" if invocation else "mcp:read",
                    server_id=uuid.UUID(snapshot.client_config["server_id"])
                    if snapshot
                    else None,
                    upstream_tool=snapshot.upstream_name if snapshot else None,
                )
            finally:
                db.close()

        try:
            await asyncio.wait_for(asyncio.to_thread(check), timeout=5)
        except Exception:
            return "Access denied: restricted runtime authority unavailable or revoked"
        return None

    async def _grant_dispatch_denial(
        self,
        snapshot: GrantDispatchSnapshot,
        user_context: UserContext,
        *,
        force: bool = False,
    ) -> Optional[str]:
        """Recheck after human/connection waits, without resolving another owner."""
        if snapshot.grant_revision:

            def check_identity() -> bool:
                db = next(get_db())
                try:
                    return check_dispatch(db, snapshot, user_context)
                finally:
                    db.close()

            if not await asyncio.to_thread(check_identity):
                return (
                    "Access denied: upstream connection changed. Reconnect and retry."
                )
        denial = await self._restricted_runtime_denial(user_context, snapshot)
        if denial:
            return denial
        try:
            grant = await _evaluate_snapshot_grant(
                snapshot, **({"force": True} if force else {})
            )
        except Exception:
            grant = GrantResult(
                grant_introspector._unavailable(), "introspection_unavailable"
            )
        if grant is None:
            return None
        # The central invocation holds this safe dictionary for final audit.
        # Copy before mutating: a mocked/cache result may reuse the same object.
        binding = _grant_binding_var.get(None)
        fresh_binding = deepcopy(grant.binding)
        if binding is not None:
            binding.clear()
            binding.update(fresh_binding)
        else:
            _grant_binding_var.set(fresh_binding)
        if grant.deny_reason:
            await _record_grant_denial(
                snapshot.account_id,
                snapshot.tool_name,
                grant,
                user_context=user_context,
                snapshot=snapshot,
                user_id=user_context.user_id,
                correlation_id=_correlation_id_var.get(None),
            )
            return f"Access denied: {grant.deny_reason}"
        return None

    async def _halt_dispatch_denial(self, account_id: str) -> Optional[str]:
        """Check fresh halt state after waits and fail closed before dispatch."""

        def check() -> bool:
            db = next(get_db())
            try:
                return "tools" in kill_switch_service.crud_account_halt.active_scopes(
                    db, account_id=account_id
                )
            finally:
                db.close()

        try:
            halted = await asyncio.wait_for(asyncio.to_thread(check), timeout=5)
        except Exception:
            logger.error("Unable to verify halt state before tool dispatch")
            return "Access denied: unable to verify account halt state"
        return kill_switch_service.TOOL_DENIAL_MESSAGE if halted else None

    def _replay_schema_error(
        self, internal_name: str, arguments: Dict[str, Any]
    ) -> Optional[str]:
        """Explain approved arguments that no longer fit the tool's schema.

        An approval stores the call's arguments. If the upstream tool was
        rescanned with a different schema before the approval was resolved,
        the rebuilt wrapper would reject them with a bare validation error.

        Args:
            internal_name: Registered wrapper name.
            arguments: Arguments persisted with the approval.

        Returns:
            An error message, or None when the arguments still fit or the
            tool is not a proxied tool with a recorded schema.
        """
        fields = self._proxied_schema_fields.get(internal_name)
        if fields is None:
            return None
        declared, required = fields
        given = set(arguments) - {"justification"}
        unknown = sorted(given - declared)
        missing = sorted(required - given)
        if not unknown and not missing:
            return None
        problems = []
        if unknown:
            problems.append(f"no longer declares {', '.join(unknown)}")
        if missing:
            problems.append(f"now requires {', '.join(missing)}")
        return _schema_changed_after_approval(internal_name, problems)

    async def _approval_replay_denial(
        self,
        account_id: str,
        name: str,
        arguments: dict,
    ) -> Optional[str]:
        """Recheck MCP policy and bind an async grant to its original route."""
        client_name = self._client_visible_registered_name(name, account_id)
        try:
            from preloop.models.db.session import get_async_db_session
            from preloop.models.crud.approval_request import get_approval_request_async
            from preloop.models.crud.tool_configuration import (
                get_tool_config_by_id_async,
            )
            from preloop.services.policy_evaluator import evaluate_policy_async

            async with get_async_db_session() as db:
                if name == client_name:
                    from preloop.services.tool_set_access import (
                        builtin_enabled_for_replay,
                    )

                    caller = self._get_current_user_context()
                    enabled = await db.run_sync(
                        lambda sync_db: builtin_enabled_for_replay(
                            sync_db,
                            account_id,
                            client_name,
                            caller,
                            scoped=getattr(caller, "tool_surface", None) is not None,
                        )
                    )
                    if not enabled:
                        return "Access denied: approved builtin is disabled"
                    # Reading an answer has no side effect. A deferred action
                    # must still satisfy the current account and subject rules.
                    request_id = _approved_id_var.get(None)
                    if client_name in ASKING_TOOLS:
                        return None
                    if not request_id:
                        return "Access denied: approval replay has no grant"
                    request = await get_approval_request_async(
                        db, request_id=request_id
                    )
                    if (
                        request is None
                        or request.status != "approved"
                        or str(request.account_id) != account_id
                        or request.tool_name != client_name
                    ):
                        return "Access denied: approval replay grant is invalid"
                    from preloop.models.crud.approval_request import same_approval_rule

                    decision = await evaluate_policy_async(
                        db,
                        account_id=uuid.UUID(account_id),
                        tool_name=client_name,
                        tool_args=arguments,
                        tool_source="builtin",
                        record=False,
                        user_id=uuid.UUID(caller.user_id) if caller.user_id else None,
                        execution_id=getattr(caller, "flow_execution_id", None),
                        defer_note_scope=True,
                        subject_context={
                            key: getattr(caller, key, None)
                            for key in (
                                "api_key_id",
                                "flow_id",
                                "managed_agent_id",
                                "runtime_session_id",
                                "runtime_principal_type",
                                "runtime_principal_id",
                                "runtime_principal_name",
                            )
                        },
                    )
                    if (
                        decision.action == "deny"
                        or decision.source == "rule_evaluation_error"
                    ):
                        return "Access denied: current policy blocks approval replay"
                    if (
                        decision.action == "require_approval"
                        and decision.approval_workflow_id
                        and str(decision.approval_workflow_id)
                        != str(request.approval_workflow_id)
                    ):
                        return "Access denied: approval route changed"
                    if not same_approval_rule(
                        request.rule_context, decision.rule_context
                    ):
                        return "Access denied: approval rule changed"
                    return None
                request_id = _approved_id_var.get(None)
                if request_id is None:
                    return "Access denied: approval replay has no grant"
                request = await get_approval_request_async(db, request_id=request_id)
                if (
                    request is None
                    or str(request.account_id) != account_id
                    or request.status != "approved"
                    or request.tool_name != client_name
                ):
                    return "Access denied: approval replay grant is invalid"
                config = await get_tool_config_by_id_async(
                    db,
                    id=request.tool_configuration_id,
                    account_id=account_id,
                )
                server_id = self._proxied_tool_servers.get(client_name)
                if config is None or server_id is None:
                    return "Access denied: approved MCP route changed"
                if config.mcp_server_id is None and config.tool_source == "mcp":
                    from preloop.models.crud import crud_mcp_tool

                    legacy_server_id = await db.run_sync(
                        lambda session: crud_mcp_tool.unambiguous_legacy_route(
                            session, account_id=account_id, exposed_name=client_name
                        )
                    )
                    if str(legacy_server_id) != server_id:
                        return "Access denied: approved MCP route changed (ambiguous legacy grant)"
                elif (
                    str(config.mcp_server_id) != server_id
                    or config.tool_name != client_name
                ):
                    return "Access denied: approved MCP route changed"
                from preloop.models.crud import crud_flow_execution

                execution_id = getattr(request, "execution_id", None)
                execution = (
                    await db.run_sync(
                        lambda session: crud_flow_execution.get(
                            session, id=execution_id, account_id=account_id
                        )
                    )
                    if execution_id
                    else None
                )
                if execution_id and execution is None:
                    return "Access denied: approval execution is unavailable"
                subject_context = {
                    **oauth_subject(self._get_current_user_context()),
                    "api_key_id": str(request.api_key_id)
                    if getattr(request, "api_key_id", None)
                    else None,
                    "managed_agent_id": str(request.managed_agent_id)
                    if getattr(request, "managed_agent_id", None)
                    else None,
                    "runtime_session_id": str(request.runtime_session_id)
                    if getattr(request, "runtime_session_id", None)
                    else None,
                    "flow_id": str(execution.flow_id)
                    if execution is not None
                    else None,
                    "tool_source": "mcp",
                }
                approved_identity = (getattr(request, "rule_context", None) or {}).get(
                    "upstream_identity"
                )
                snapshot = _grant_dispatch_var.get()
                if self._restricted_protocol() and (
                    snapshot is None
                    or (request.rule_context or {}).get("poll_resource")
                    != {
                        "server_id": str(snapshot.client_config["server_id"]),
                        "tool": snapshot.upstream_name,
                    }
                ):
                    return "Access denied: approved runtime resource changed"
                if snapshot and not matches_approval(
                    snapshot.identity, approved_identity
                ):
                    if machine := snapshot.client_config.get("runner_target"):
                        return (
                            f"Runner {machine.name} went offline. The tool did not run."
                        )
                    return "Access denied: approved upstream identity changed"
                private_checks: dict[str, Any] = {}
                if snapshot and snapshot.restoration:
                    caller = self._get_current_user_context()
                    review = request.rule_context or {}
                    if (
                        not caller
                        or review.get("restorations")
                        != list(snapshot.restoration.destinations)
                        or review.get("restoration_binding")
                        != snapshot.restoration.digest.hex()
                    ):
                        return "Access denied: placeholder destination was not reviewed"
                    current, detectors = await asyncio.to_thread(
                        _load_sensitive_data_policy, account_id
                    )
                    checked, binding = await asyncio.to_thread(
                        _check_placeholders,
                        arguments,
                        caller,
                        current,
                        snapshot,
                        snapshot.restore_schema,
                    )
                    if binding != snapshot.restoration:
                        return "Access denied: placeholder binding changed"
                    outcome = await asyncio.to_thread(
                        _evaluate_sensitive_tool_target,
                        config=current,
                        detector_config=detectors,
                        target="tool.args",
                        payload=checked,
                        presence_types=snapshot.restoration.types,
                        tool_name=client_name,
                        server_name=snapshot.server_name,
                        managed_agent_id=caller.managed_agent_id,
                        runtime_session_id=caller.runtime_session_id,
                        account_id=account_id,
                        user_id=caller.user_id,
                        record=False,
                    )
                    if outcome.action == "deny" or (
                        outcome.scan and outcome.scan.timed_out
                    ):
                        return "Access denied: sensitive data policy blocks replay"
                    if outcome.action == "require_approval":
                        workflow = await asyncio.to_thread(
                            _resolve_approval_workflow_id,
                            account_id,
                            outcome.approval_workflow,
                        )
                        if not workflow or str(workflow) != str(
                            request.approval_workflow_id
                        ):
                            return (
                                "Access denied: sensitive data approval route changed"
                            )
                    if caller.tool_surface:
                        action, _, _ = await asyncio.to_thread(
                            caller.tool_surface.decision,
                            uuid.UUID(server_id),
                            snapshot.upstream_name,
                            checked,
                        )
                        if action == "deny":
                            return "Access denied: tool set blocks replay"
                    owner = await asyncio.to_thread(
                        _shared_tool_ceiling,
                        account_id,
                        client_name,
                        checked,
                        caller.managed_agent_id,
                        is_proxied=True,
                    )
                    if owner != "allow":
                        return "Access denied: resource owner requires a new call"
                    private_checks = {
                        "condition_arguments": checked,
                        "extra_bindings": {
                            **outcome.bindings(),
                            "grant": _grant_binding_var.get() or {},
                        },
                        "server_name": snapshot.server_name,
                        "upstream_name": snapshot.upstream_name,
                        "user_id": uuid.UUID(caller.user_id)
                        if caller.user_id
                        else None,
                    }
                decision = await evaluate_policy_async(
                    db,
                    tool_name=client_name,
                    tool_args=arguments,
                    account_id=uuid.UUID(account_id),
                    tool_source="mcp",
                    mcp_server_id=uuid.UUID(server_id),
                    subject_context=subject_context,
                    execution_id=execution_id,
                    record=False,
                    **private_checks,
                )
                if outbox_enabled():
                    await db.commit()
                if (
                    decision.action == "deny"
                    or decision.source == "rule_evaluation_error"
                ):
                    return "Access denied: current policy blocks approval replay"
                if (
                    decision.action == "require_approval"
                    and decision.source == "registry"
                ):
                    registry_request_id = (decision.rule_context or {}).get(
                        "registry_approval_request_id"
                    )
                    if str(registry_request_id) != str(request.id):
                        return "Access denied: current registry approval is pending"
                if decision.action == "require_approval" and str(
                    decision.approval_workflow_id
                ) != str(request.approval_workflow_id):
                    return "Access denied: approval route changed"
                from preloop.models.crud.approval_request import same_approval_rule

                if not same_approval_rule(
                    getattr(request, "rule_context", None),
                    getattr(decision, "rule_context", None),
                ):
                    return "Access denied: approval rule changed"
                _approved_identity.set(approved_identity)
                _approved_mcp_route.set((server_id, config.upstream_name))
        except Exception:
            logger.error("Unable to recheck policy for approval replay")
            return "Access denied: approval replay policy check failed"
        return None

    async def call_registered_tool_without_policy(
        self,
        name: str,
        arguments: dict | None = None,
        *,
        account_id: str,
    ):
        """Execute an already-registered tool without re-running policy checks.

        Async approval polling calls this only after the original tool call has
        been approved and claimed for idempotent re-execution. A halt denial
        is recorded as refused when the polling request still has a session.
        """
        user_context = self._get_current_user_context()
        client_name = self._client_visible_registered_name(name, account_id)
        builtin = client_name == name
        server_name = BUILTIN_SERVER_NAME if builtin else None
        if user_context:
            if denial := await self._tool_set_refusal(
                user_context, client_name, consider_builtin=builtin
            ):
                return _tool_error_result(denial)
        if getattr(user_context, "tool_surface", None) is not None:
            token = _invocation_catalogue.set(client_name)
            try:
                visible = await self.list_tools(run_middleware=False)
            finally:
                _invocation_catalogue.reset(token)
            proxy_names = user_context.mcp_proxy_server_names or {}
            if builtin == (client_name in proxy_names) or not any(
                t.name == client_name for t in visible
            ):
                denial = "Access denied: approved tool is no longer available"
                await asyncio.to_thread(
                    self._record_attributed_refusal,
                    name,
                    arguments,
                    denial,
                    server_name=server_name,
                )
                return _tool_error_result(denial)
        restricted = self._restricted_protocol()
        if restricted and (builtin or not _approved_id_var.get(None)):
            return _tool_error_result(
                "Access denied: restricted runtime approval replay unsupported"
            )
        _grant_dispatch_var.set(None)
        _grant_binding_var.set(None)
        # The durable approval owns this dispatch, even without HTTP context.
        denial = await self._halt_dispatch_denial(account_id)
        if denial:
            await asyncio.to_thread(
                self._record_attributed_refusal,
                name,
                arguments,
                denial,
                account_id=account_id,
                server_name=server_name,
            )
            return _tool_error_result(denial)
        _approved_mcp_route.set(None)
        _approved_identity.set(None)
        schema = None
        if not builtin:
            schema = await self._ensure_replay_wrapper(account_id, client_name)
        if not builtin and client_name in self._proxied_tool_servers:
            try:
                replay_snapshot, replay_grant = await _prepare_grant_dispatch(
                    account_id,
                    client_name,
                    caller=user_context,
                    introspect=not restricted,
                )
                if restricted:
                    denial = await self._restricted_runtime_denial(
                        user_context, replay_snapshot
                    )
                    if denial:
                        return _tool_error_result(denial)
            except SignInRequiredError as error:
                await asyncio.to_thread(
                    self._record_attributed_refusal,
                    name,
                    arguments,
                    str(error),
                    upstream_identity=error.identity,
                )
                result = _tool_error_result(str(error))
                result.structured_content = error.details
                return result
            except Exception:
                return _tool_error_result(
                    "Access denied: unable to verify approved upstream connection"
                )
            if replay_grant is not None:
                _grant_binding_var.set(deepcopy(replay_grant.binding))
                if replay_grant.deny_reason:
                    await _record_grant_denial(
                        account_id,
                        client_name,
                        replay_grant,
                        user_context=user_context,
                        user_id=getattr(user_context, "user_id", None),
                        snapshot=replay_snapshot,
                        correlation_id=_correlation_id_var.get(None),
                    )
                    return _tool_error_result(
                        f"Access denied: {replay_grant.deny_reason}"
                    )
            _grant_dispatch_var.set(replay_snapshot)
            if replay_snapshot:
                server_name = replay_snapshot.server_name
        try:
            policy, detectors = await asyncio.to_thread(
                _load_sensitive_data_policy, account_id
            )
            route = _grant_dispatch_var.get(None)
            _, restoration = await asyncio.to_thread(
                _check_placeholders,
                arguments or {},
                user_context,
                policy,
                route,
                schema,
            )
            if restoration and route:
                route = replace(route, restoration=restoration, restore_schema=schema)
                _grant_dispatch_var.set(route)
        except placeholders.PlaceholderError as error:
            return _tool_error_result(str(error))
        except Exception:
            return _tool_error_result("Access denied: replay policy unavailable")
        denial = await self._approval_replay_denial(account_id, name, arguments or {})
        if denial:
            return _tool_error_result(denial)
        replay_error = self._replay_schema_error(name, arguments or {})
        if replay_error is not None:
            _approved_mcp_route.set(None)
            await asyncio.to_thread(
                self._record_attributed_refusal,
                name,
                arguments,
                replay_error,
                account_id=account_id,
                server_name=server_name,
            )
            return _tool_error_result(replay_error)
        translation_token = None
        if name in self._registered_proxied_tools:
            translation_token = _is_proxy_translation_var.set(True)
        try:
            result = await super().call_tool(
                name, self._remap_wrapper_arguments(name, arguments or {})
            )
            if policy and (
                restoration or any(r.restore_to for r in policy.enabled_rules())
            ):
                if user_context is None:
                    return _tool_error_result("Result withheld: session unavailable")
                return await self._enforce_sensitive_result_policy(
                    user_context,
                    config=policy,
                    detector_config=detectors,
                    client_tool_name=client_name,
                    server_name=server_name or "",
                    managed_agent_id=user_context.managed_agent_id,
                    result=result,
                    correlation_id=_correlation_id_var.get(None),
                    snapshot=route,
                )
            return result
        except FastMCPValidationError as exc:
            # Argument validation fails before the wrapper body runs, so the
            # upstream was not called. For a proxied tool this means the
            # schema changed after approval in a way the name check above
            # cannot see (for example an argument's type).
            if name not in self._proxied_schema_fields:
                raise
            replay_error = _schema_changed_after_approval(
                name, [f"rejects the approved arguments ({_short_reason(exc)})"]
            )
            await asyncio.to_thread(
                self._record_attributed_refusal,
                name,
                arguments,
                replay_error,
                account_id=account_id,
                server_name=server_name,
            )
            return _tool_error_result(replay_error)
        finally:
            _approved_mcp_route.set(None)
            if translation_token is not None:
                _is_proxy_translation_var.reset(translation_token)


async def otlp_tool_session_id(user_context: Any) -> Optional[str]:
    """Runtime session an exported ``execute_tool`` span belongs to (#2593).

    A runtime session token names its session. A durable onboarded credential
    names only the managed agent, so the call is attributed to the agent's
    current open session, the one the permission hook attributes the same
    call to. That keeps the tool span on the session's
    ``gen_ai.conversation.id`` next to its chat spans. The lookup runs only
    when OTLP export is enabled.

    Args:
        user_context: The caller's MCP user context.

    Returns:
        The session id as a string, or ``None`` when no session is known.
    """
    explicit = getattr(user_context, "runtime_session_id", None)
    if explicit:
        return str(explicit)
    from preloop.services.otel_export import is_enabled

    if not is_enabled():
        return None
    agent_id = getattr(user_context, "managed_agent_id", None)
    if not agent_id and (
        getattr(user_context, "runtime_principal_type", None) == "managed_agent"
    ):
        agent_id = getattr(user_context, "runtime_principal_id", None)
    if not agent_id:
        return None
    from preloop.services.agent_current_session import current_agent_session_id

    session_id = await asyncio.to_thread(
        current_agent_session_id, user_context.account_id, agent_id
    )
    return str(session_id) if session_id is not None else None


def flow_tool_names(tools: Any) -> list[str]:
    """Read both current and legacy names from an execution's tool list."""
    names = []
    for tool in tools:
        if isinstance(tool, str):
            names.append(tool)
        elif isinstance(tool, dict):
            name = tool.get("tool_name") or tool.get("name")
            if name:
                names.append(name)
    return names


def flow_allowed_tool_names(
    allowed_flow_tools: Any, context: UserContext | None = None
) -> set[str]:
    """A flow allow-list expanded with backward-compatible aliases (#1044).

    Shared by ``list_tools`` (what a flow may call) and the approval replay in
    ``get_approval_status`` (what a flow's approved call may run), so both
    agree on ``search`` / ``search_issues``.
    """
    allowed = {str(name) for name in (allowed_flow_tools or [])}
    if getattr(context, "builtin_agent", False) is True:
        return allowed.intersection(BRIDGE_SCHEMAS)
    if (
        context
        and getattr(context, "runtime_principal_type", None) == "flow_execution"
        and getattr(context, "flow_id", None)
        and context.runtime_principal_id == context.flow_execution_id
        and "review:runtime" not in (context.api_key_scopes or ())
    ):
        from preloop.services.mcp_config_service import SELF_HISTORY_TOOLS

        allowed.update(SELF_HISTORY_TOOLS)
    for alias_src, alias_dst in TOOL_NAME_ALIASES.items():
        if alias_src in allowed:
            allowed.add(alias_dst)
    return allowed


def create_dynamic_mcp_server() -> DynamicFastMCP:
    """Create a DynamicFastMCP server instance.

    Returns:
        Configured DynamicFastMCP instance
    """
    mcp = DynamicFastMCP("preloop-mcp")
    logger.info("Created DynamicFastMCP server")
    return mcp


def create_user_context_from_scope(scope: dict) -> Optional[UserContext]:
    """Extract user context from ASGI scope.

    This is called by middleware to build UserContext from the authenticated
    user information stored in the ASGI scope.

    Args:
        scope: ASGI scope dict with user authentication info

    Returns:
        UserContext if user is authenticated, None otherwise
    """
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

    auth_user = scope.get("user")

    if not isinstance(auth_user, AuthenticatedUser):
        logger.warning("No authenticated user in scope")
        return None

    user = getattr(auth_user.access_token, "user", None)

    if not user:
        logger.warning("No user cached in access token")
        return None

    # Extract API key if available (for flow execution context)
    api_key = getattr(auth_user.access_token, "api_key", None)

    # Check tracker status
    db = next(get_db())
    try:
        # Get user's account for tracker check
        # Handle detached instance by catching the error and querying directly
        from sqlalchemy.orm.exc import DetachedInstanceError
        from preloop.models.crud import crud_account

        try:
            account = user.account if hasattr(user, "account") else None
        except DetachedInstanceError:
            account = None

        if not account:
            # Fallback: query account if relationship not loaded or detached
            account = crud_account.get(db, id=user.account_id)

        user_has_tracker = has_tracker(account, db) if account else False
        user_tracker_types = get_tracker_types(account, db) if account else []

        # Extract flow execution context from API key if present
        flow_execution_id = None
        runtime_session_id = None
        allowed_flow_tools = None
        runtime_principal_type = None
        runtime_principal_id = None
        runtime_principal_name = None
        managed_agent_id = None
        flow_id = None
        api_key_id = str(api_key.id) if api_key else None
        api_key_name = api_key.name if api_key else None
        if api_key and api_key.context_data:
            flow_execution_id = api_key.context_data.get("flow_execution_id")
            if flow_execution_id and api_key.context_data.get("flow_id"):
                flow_id = str(api_key.context_data.get("flow_id"))
            runtime_session_id = api_key.context_data.get("runtime_session_id")
            managed_agent_id = api_key.context_data.get("managed_agent_id")
            runtime_principal = api_key.context_data.get("runtime_principal") or {}
            runtime_principal_type = runtime_principal.get("type")
            runtime_principal_id = runtime_principal.get("id")
            runtime_principal_name = runtime_principal.get("name")
            # Combine allowed_mcp_tools with tool names from allowed_mcp_servers
            allowed_mcp_tools = api_key.context_data.get("allowed_mcp_tools")
            if allowed_mcp_tools is not None:
                allowed_flow_tools = flow_tool_names(allowed_mcp_tools)

                logger.info(
                    f"Flow execution context: execution_id={flow_execution_id}, "
                    f"allowed_tools={allowed_flow_tools}"
                )

        if api_key and (api_key.context_data or {}).get("read_only_review") is True:
            # Server-side ceiling, including direct calls and legacy aliases.
            allowed_flow_tools = []

        from preloop.models.crud.managed_agent_auth import ManagedAgentPrincipal

        oauth_caller = getattr(auth_user.access_token, "oauth_caller_name", None)
        if isinstance(user, ManagedAgentPrincipal):
            runtime_principal_type = "managed_agent"
            runtime_principal_id = str(user.principal_id)
            runtime_principal_name = user.username
        elif api_key is None and isinstance(oauth_caller, str) and oauth_caller:
            runtime_principal_type = "mcp_oauth"
            runtime_principal_id = getattr(
                auth_user.access_token, "oauth_client_id", None
            )
            runtime_principal_name = oauth_caller

        user_context = UserContext(
            oauth_client_id=getattr(auth_user.access_token, "oauth_client_id", None),
            requester_session_digest=getattr(
                auth_user.access_token, "session_digest", None
            ),
            user_id=str(user.id) if user.id is not None else None,
            account_id=str(user.account_id),
            username=user.username,
            has_tracker=user_has_tracker,
            enabled_default_tools=[],  # Empty = all tools
            enabled_proxied_tools=[],
            tracker_types=user_tracker_types,
            flow_execution_id=flow_execution_id,
            runtime_session_id=runtime_session_id,
            allowed_flow_tools=allowed_flow_tools,
            codex_tools=(
                "lean"
                if flow_execution_id
                and api_key
                and (api_key.context_data or {}).get("codex_tools") == "lean"
                else "default"
            ),
            runtime_principal_type=runtime_principal_type,
            runtime_principal_id=runtime_principal_id,
            runtime_principal_name=runtime_principal_name,
            api_key_id=api_key_id,
            api_key_name=api_key_name,
            api_key_scopes=(
                ("review:runtime",)
                if api_key
                and (api_key.context_data or {}).get("read_only_review") is True
                else tuple(api_key.scopes)
                if api_key
                else None
            ),
            managed_agent_id=(
                str(managed_agent_id) if managed_agent_id is not None else None
            ),
            flow_id=flow_id,
            credential_type=getattr(api_key, "credential_type", "legacy")
            if api_key
            else "legacy",
        )

        from preloop.models.crud import tool_sets

        if api_key is not None:
            from preloop.models.crud.server_access import key_member

            user_context.private_member_id = key_member(db, user_context)
        user_context.prefix_builtin_tools = (
            getattr(account, "prefix_builtin_tools", False) is True
        )
        user_context.connection_note = getattr(account, "mcp_connection_note", None)
        user_context.github_reviewer = bool(
            flow_execution_id
            and api_key
            and (api_key.context_data or {}).get("github_reviewer") is True
        )
        user_context.oauth_token_id = getattr(
            auth_user.access_token, "oauth_token_id", None
        )
        user_context.tool_set_slug = scope.get("preloop.tool_set_slug")
        user_context.code_mode = scope.get("preloop.code_mode") is True
        user_context.discovery_mode = scope.get("preloop.discovery_mode") is True
        bound_id = getattr(api_key, "tool_set_id", None)
        if api_key is None and isinstance(user_context.oauth_client_id, str):
            bound_id = tool_sets.client_binding(
                db, user.account_id, user.id, user_context.oauth_client_id
            )
        try:
            user_context.tool_surface = tool_sets.resolve(
                db,
                user.account_id,
                bound_id,
                scope.get("preloop.tool_set_slug"),
                user_id=user.id,
                agent_id=user_context.managed_agent_id,
            )
        except LookupError:
            user_context.tool_surface = tool_sets.ToolSurface(False, False, frozenset())
            user_context.tool_set_unavailable = True

        user_context.builtin_agent = bool(
            api_key and (api_key.context_data or {}).get("builtin_agent") is True
        )
        return user_context
    finally:
        db.close()


# Cross-module ContextVars (imported by initialize_mcp / approval_helper).
# Referenced here so maintainability scanners do not treat them as unused
# module globals — same pattern as Alembic ``_ALEMBIC_IDENTIFIERS``. Kept
# out of ``__all__`` so ``import *`` stays a public-API surface only.
_CONTEXT_VAR_EXPORTS = (
    _rule_workflow_id_var,
    _rule_context_var,
    _correlation_id_var,
    _justification_var,
    _bypass_approval_var,
    _approved_comment_var,
    _approved_answer_var,
    _approved_defaulted_at_var,
    _approved_id_var,
    _builtin_approval_var,
    _is_proxy_translation_var,
    _proxied_raw_result_var,
)
assert _CONTEXT_VAR_EXPORTS, "contextvar exports must be defined"
