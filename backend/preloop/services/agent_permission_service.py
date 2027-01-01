"""Permission checks for onboarded agents' native tool calls.

This is the shared backend seam behind ``POST /api/v1/agents/permission-check``.
Onboarded agents (Claude Code and Codex via PreToolUse and
PermissionRequest, OpenClaw/Hermes via their runtime plugins) call the
endpoint before running a native/built-in tool. We reuse the existing
:class:`ApprovalService` pipeline (create + notify mobile/watch + decide) and
return a simple allow/deny the adapter maps back into the agent's hook format.

Policy: a client ``deny`` is honoured before native access rules so a
Preloop allow cannot widen the host agent's policy. Matching rules then
run before the hook's ``client_decision`` ``allow`` is honoured. Only when
no rule matches does the client's own allow stand. Recognized native reads
also proceed without approval; other ``ask`` or absent decisions escalate
to a human (unless a require_approval rule already decided).
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from time import monotonic
from typing import Any, Dict, Literal, Optional, Tuple, overload

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from preloop.services.approval_polling import polling_message, seconds_until
from preloop.utils.approval_origin import (
    AGENT_TOOL_SOURCE,
    SESSION_GRANT_MARKER,
    TOOL_ORIGIN_MARKER,
)
from preloop.utils.reserved_arguments import argument_name_error
from preloop.models import models
from preloop.models.crud.approval_workflow import (
    reusable_workflow_async,
    subject_workflow_async,
    timeout_decision_chosen_async,
)
from preloop.models.db.session import end_read_transaction, get_async_db_session
from preloop.schemas.subject_governance import (
    CLAUDE_CODE_PROMPTS_ASK,
    CLAUDE_CODE_PROMPTS_AUTO,
    CLAUDE_CODE_PROMPTS_RULES,
    CLAUDE_CODE_PROMPTS_TERMINAL,
    NATIVE_TOOL_APPROVALS_ENFORCE,
    NATIVE_TOOL_APPROVALS_OFF,
)
from preloop.services.approval_readiness import (
    NATIVE_DELIVERY_WARNING,
    native_delivery_warning,
)
from preloop.services.approval_window import (
    AI_REVIEW_MAY_APPROVE,
    ASKED_LOCALLY_BY,
    ASKED_LOCALLY_ON_EXPIRY,
    is_timeout_protected_tool,
)
from preloop.services.approval_workflow_service import (
    AGENT_TOOL_APPROVALS_WORKFLOW_NAME,
    new_native_approval_workflow,
)
from preloop.services import session_grant
from preloop.services.external_approval import agent_visible_comment
from preloop.services.subject_governance import (
    SUBJECT_TYPE_FLOWS,
    SUBJECT_TYPE_MANAGED_AGENTS,
    claude_code_prompts_value,
    get_subject_governance,
)

logger = logging.getLogger(__name__)

#: Tool source for calls decided for a Copilot Studio agent by an external
#: runtime provider. Scoped rules and tool configurations use this value.
COPILOT_STUDIO_TOOL_SOURCE = "copilot_studio"

# Founder decision 2026-09-05: evaluate native access rules before honouring
# the agent's client_decision allow. A matching rule wins over allow. A
# client deny is still honoured first and is never widened.
NATIVE_RULES_OVERRIDE_CLIENT_DECISION = True

BLOCKED_TOOL_REASON = "Tool blocked in Preloop"


# Exact native names only: never classify shell commands or MCP tool suffixes.
READ_ONLY_NATIVE_TOOLS = {
    "cursor": frozenset(
        {
            "Read",
            "Grep",
            "Glob",
            "LS",
            "read_file",
            "list_dir",
            "ripgrep",
            "glob_file_search",
            "codebase_search",
        }
    ),
    "claude_code": frozenset({"Read", "Grep", "Glob", "LS"}),
    "codex_cli": frozenset({"read_file", "list_dir", "grep_files"}),
    "copilot_cli": frozenset(
        {"view", "grep", "glob", "ls", "read_file", "list_directory"}
    ),
}


def is_read_only_native_tool(
    source: str | None,
    tool_name: str,
    hook_event_name: str | None = None,
    tool_origin: str | None = None,
) -> bool:
    """Recognize native reads without treating arbitrary shell or MCP calls as safe."""
    return (
        tool_origin != "mcp"
        and hook_event_name != "beforeMCPExecution"
        and tool_name in READ_ONLY_NATIVE_TOOLS.get(source or "", ())
    )


def is_claude_code_prompt(source: str | None, hook_event_name: str | None) -> bool:
    """Whether Claude Code itself is about to ask a person about this call.

    Its PermissionRequest hook runs after ``PreToolUse`` was satisfied, for
    checks a hook allow does not answer (for example dangerous removals in
    bypass mode). An allow rule, a remembered approval or switched-off
    approvals already settled the first question and must not settle this one.

    Args:
        source: Originating agent adapter.
        hook_event_name: Harness event that carried the call.

    Returns:
        True for Claude Code's own permission prompt.
    """
    return source == "claude_code" and hook_event_name == "PermissionRequest"


def host_can_ask(
    source: str | None, hook_event_name: str | None, evaluation_phase: str
) -> bool:
    """Whether this hook event can put a call to the agent's own prompt.

    A hook answer that the agent ignores would run the tool unasked, so only
    events whose agent documents a prompt count: Claude Code's ``PreToolUse``
    and Cursor's shell and MCP hooks take ``ask``, and Codex goes on to its own
    approval when ``PermissionRequest`` returns no decision.

    Args:
        source: Originating agent adapter.
        hook_event_name: Harness event that carried the call.
        evaluation_phase: Phase the hook asked for.

    Returns:
        True when an unanswered approval may go back to this agent.
    """
    if source == "codex_cli":
        return evaluation_phase == "permission_request"
    if source == "claude_code":
        return hook_event_name == "PreToolUse"
    return source == "cursor" and hook_event_name in (
        "beforeShellExecution",
        "beforeMCPExecution",
    )


def _managed_agent_governance_field(managed_agent_id: uuid.UUID, field: str):
    """SQL expression extracting a managed-agent governance field as text."""
    return _subject_governance_field(
        SUBJECT_TYPE_MANAGED_AGENTS, managed_agent_id, field
    )


def _subject_governance_field(subject_type: str, subject_id: Any, field: str):
    """SQL expression extracting one subject's governance field as text.

    Uses ``json_extract_path_text(meta_data, ...)`` with one text argument
    per path segment. Do NOT use ``meta_data.op("#>>")(<python string>)``
    here: the path binds as VARCHAR while ``#>>`` requires ``text[]``, which
    raises ``operator does not exist: json #>> character varying`` at
    runtime (mock-based tests never execute the SQL, so only a real
    database catches it). Coerces to ``uuid.UUID`` first so the segment is
    always a well-formed UUID string.
    """
    subject_uuid = (
        subject_id if isinstance(subject_id, uuid.UUID) else uuid.UUID(str(subject_id))
    )
    return func.json_extract_path_text(
        models.Account.meta_data,
        "subject_governance",
        subject_type,
        str(subject_uuid),
        field,
    )


def _managed_agent_approval_workflow_pin(managed_agent_id: uuid.UUID):
    """SQL expression extracting a managed-agent workflow pin as text."""
    return _managed_agent_governance_field(managed_agent_id, "approval_workflow_id")


def _account_defaults_governance_field(field: str):
    """SQL expression extracting an account-defaults governance field as text.

    Same ``json_extract_path_text`` shape as the per-agent extractor (see
    that docstring for why ``#>>`` must not be used here).
    """
    return func.json_extract_path_text(
        models.Account.meta_data,
        "subject_governance",
        "account_defaults",
        field,
    )


def _subject_chain(
    managed_agent_id: Optional[uuid.UUID], flow_id: Optional[uuid.UUID]
) -> list[tuple[str, Any]]:
    """Per-subject governance scopes for a native call, most specific first.

    A flow execution's override wins over the managed agent it may run as
    (employee flows), matching ``subject_scope_chain`` for MCP traffic.
    """
    chain: list[tuple[str, Any]] = []
    if flow_id is not None:
        chain.append((SUBJECT_TYPE_FLOWS, flow_id))
    if managed_agent_id is not None:
        chain.append((SUBJECT_TYPE_MANAGED_AGENTS, managed_agent_id))
    return chain


async def native_tool_approvals_disabled(
    db: Any,
    account_id: str,
    managed_agent_id: Optional[uuid.UUID],
    flow_id: Optional[uuid.UUID] = None,
) -> bool:
    """Return True when native tool approvals are switched off for this caller.

    Resolution chain, first explicit value wins:

    1. Per-flow ``subject_governance.flows.<flow_id>.native_tool_approvals``
       when the caller is a flow execution.
    2. Per-agent ``subject_governance.managed_agents.<agent_id>.
       native_tool_approvals`` ("enforce" or "off").
    3. Account-wide ``subject_governance.account_defaults.
       native_tool_approvals``.
    4. Enforce (fail safe) when none is set.

    An explicit per-subject "enforce" therefore shields the caller from an
    account default of "off": overrides are bidirectional, not just
    "off wins".
    """
    for value in await _governance_values(
        db, account_id, managed_agent_id, flow_id, "native_tool_approvals"
    ):
        setting = str(value or "").strip().lower()
        if setting in (NATIVE_TOOL_APPROVALS_ENFORCE, NATIVE_TOOL_APPROVALS_OFF):
            return setting == NATIVE_TOOL_APPROVALS_OFF
    return False


async def claude_code_prompts_mode(
    db: Any,
    account_id: str,
    managed_agent_id: Optional[uuid.UUID],
    flow_id: Optional[uuid.UUID] = None,
) -> str:
    """Return how Claude Code's own prompts are answered for this caller.

    ``claude_code_prompts`` resolves like ``native_tool_approvals``: the most
    specific subject first, then the account default. Unset means ask, because
    the hook that sends these prompts exists only where somebody installed it.

    Args:
        db: Async database session.
        account_id: Account of the caller.
        managed_agent_id: Agent that asks, when known.
        flow_id: Flow the agent runs in, when it does.

    Returns:
        "ask", "rules", "auto" or "terminal".
    """
    for value in await _governance_values(
        db, account_id, managed_agent_id, flow_id, "claude_code_prompts"
    ):
        if setting := claude_code_prompts_value(value):
            return setting
    return CLAUDE_CODE_PROMPTS_ASK


async def _governance_values(
    db: Any,
    account_id: str,
    managed_agent_id: Optional[uuid.UUID],
    flow_id: Optional[uuid.UUID],
    field: str,
) -> list[Any]:
    """Read one governance field for the caller, the account default last."""
    result = await db.execute(
        select(
            *[
                _subject_governance_field(subject_type, subject_id, field)
                for subject_type, subject_id in _subject_chain(
                    managed_agent_id, flow_id
                )
            ],
            _account_defaults_governance_field(field),
        )
        .select_from(models.Account)
        .where(models.Account.id == account_id)
        .limit(1)
    )
    return list(result.first() or ())


async def _fetch_agent_tool_approvals_workflow(
    db: Any, account_id: str
) -> models.ApprovalWorkflow | None:
    """Return the auto-created agent-tool workflow for an account, if present."""
    return await reusable_workflow_async(
        db, account_id, name=AGENT_TOOL_APPROVALS_WORKFLOW_NAME
    )


async def _resolve_agent_configured_workflow(
    db: Any, account_id: str, managed_agent_id: uuid.UUID
) -> models.ApprovalWorkflow | None:
    """Return the workflow pinned for a managed agent, if any."""
    return await _resolve_subject_configured_workflow(
        db, account_id, SUBJECT_TYPE_MANAGED_AGENTS, managed_agent_id
    )


async def _resolve_subject_configured_workflow(
    db: Any, account_id: str, subject_type: str, subject_id: Any
) -> models.ApprovalWorkflow | None:
    """Return the workflow pinned for one subject via subject governance.

    Operators can pin an approval workflow per managed agent (agent detail
    view) or per flow (flow Governance card); the choice is stored in the
    account's subject-governance config under the subject's id. Returns None when unset or when the
    configured workflow no longer exists in the account.

    Loads the account and matching workflow in one round-trip: the pin lives
    in nested JSON, so the join compares ``approval_workflow.id`` as text to
    the JSON path (avoids Postgres cast failures on invalid pins). Python
    still validates the pin so we can warn on malformed UUIDs.
    """
    # Extract the pin as unquoted text so the join compares plain UUID
    # strings (JSON -> / CAST can leave quoted JSON scalar text).
    pinned_workflow_id = _subject_governance_field(
        subject_type, subject_id, "approval_workflow_id"
    )

    row = await subject_workflow_async(db, account_id, pinned_workflow_id)
    if row is None:
        return None
    account, workflow = row
    config = get_subject_governance(
        account.meta_data or {},
        subject_type=subject_type,
        subject_id=str(subject_id),
    )
    workflow_id = (config or {}).get("approval_workflow_id")
    if not workflow_id:
        return None
    try:
        uuid.UUID(str(workflow_id))
    except ValueError:
        logger.warning(
            "Ignoring invalid approval_workflow_id %r configured for %s %s",
            workflow_id,
            subject_type,
            subject_id,
        )
        return None
    return workflow


#: Hook sources whose adapter honours ``native_hook_released`` by handing
#: the call back to the host agent's own permission prompt.
HOST_PROMPT_SOURCES = frozenset({"claude_code", "codex_cli"})

#: Shown to the agent when no workflow exists and the host prompt decides.
NO_WORKFLOW_RELEASE_REASON = (
    "No approval route is configured in Preloop, so the agent's own "
    "permission prompt decides this call. Configure a route in Preloop "
    "Console > Approvals to route these requests to Preloop."
)


#: Shown when the operator leaves Claude Code's own prompts in the terminal.
CLAUDE_CODE_PROMPTS_RELEASE_REASON = (
    "Claude Code's own prompts are left in the terminal by a setting in "
    "Preloop, so Claude Code's permission prompt decides this call."
)

#: Shown when the setting would answer but the installed CLI ignores that.
CLAUDE_CODE_PROMPTS_OLD_CLI_REASON = (
    "A setting in Preloop answers this prompt, but the Preloop CLI on this "
    "machine is too old to pass the answer on. Claude Code asks in the "
    "terminal. Run `preloop update` to change that."
)

#: Recorded on a prompt that the setting approved without asking anyone.
CLAUDE_CODE_PROMPTS_AUTO_TEXT = (
    "Claude Code's own prompts are set to be approved automatically. "
    "No person looked at this call."
)

#: What an approver reads when a rule asks, whatever the setting says.
CLAUDE_CODE_PROMPT_RULE_EXPLANATION = (
    "Claude Code itself asked for confirmation, and a rule requires approval "
    "for this call."
)

#: What an approver reads about a prompt, by the setting that applied.
CLAUDE_CODE_PROMPT_EXPLANATIONS = {
    CLAUDE_CODE_PROMPTS_ASK: (
        "Claude Code itself asked for confirmation. This agent's setting asks "
        "a person, so an allow rule or an earlier approval does not answer this."
    ),
    CLAUDE_CODE_PROMPTS_RULES: (
        "Claude Code itself asked for confirmation. This agent's setting "
        "follows your rules, and no allow rule a person wrote matches this call."
    ),
    CLAUDE_CODE_PROMPTS_AUTO: (
        "Claude Code itself asked for confirmation, and this agent's setting "
        "approves such prompts automatically."
    ),
}


@overload
async def resolve_workflow(
    db: Any,
    account_id: str,
    approver_user_id: Optional[uuid.UUID],
    managed_agent_id: Optional[uuid.UUID] = ...,
    flow_id: Optional[uuid.UUID] = ...,
    *,
    create: Literal[True] = ...,
) -> models.ApprovalWorkflow: ...


@overload
async def resolve_workflow(
    db: Any,
    account_id: str,
    approver_user_id: Optional[uuid.UUID],
    managed_agent_id: Optional[uuid.UUID] = ...,
    flow_id: Optional[uuid.UUID] = ...,
    *,
    create: bool,
) -> models.ApprovalWorkflow | None: ...


async def resolve_workflow(
    db: Any,
    account_id: str,
    approver_user_id: Optional[uuid.UUID],
    managed_agent_id: Optional[uuid.UUID] = None,
    flow_id: Optional[uuid.UUID] = None,
    *,
    create: bool = True,
) -> models.ApprovalWorkflow | None:
    """Resolve the approval workflow to use, creating a minimal one if needed.

    Prefers the workflow the operator configured for the managed agent
    (subject governance), then the account-defaults governance pin, then the
    account default workflow, then any existing workflow, then creates a
    dedicated "Agent Tool Approvals" standard workflow that notifies the
    calling user so the request can reach their devices.

    Args:
        db: Async database session.
        account_id: Account the request belongs to.
        approver_user_id: User to notify when a workflow is created.
        managed_agent_id: Managed agent whose pin is preferred.
        flow_id: Flow whose pin is preferred.
        create: Create the "Agent Tool Approvals" workflow when none exists.

    Returns:
        The workflow, or None when none exists and ``create`` is False.
    """
    for subject_type, subject_id in _subject_chain(managed_agent_id, flow_id):
        workflow = await _resolve_subject_configured_workflow(
            db, account_id, subject_type, subject_id
        )
        if workflow is not None:
            return workflow

    # Account-defaults governance pin (Tools page "Native tool approvals"
    # card). Same join-as-text shape as the per-agent pin so malformed JSON
    # never raises a cast error.
    workflow = await reusable_workflow_async(
        db, account_id, pin=_account_defaults_governance_field("approval_workflow_id")
    )
    if workflow is None:
        workflow = await reusable_workflow_async(db, account_id, default_only=True)
    if workflow is None:
        workflow = await reusable_workflow_async(db, account_id)
    if workflow is not None:
        return workflow

    workflow = await _fetch_agent_tool_approvals_workflow(db, account_id)
    if workflow is not None or not create:
        return workflow

    workflow = new_native_approval_workflow(account_id, approver_user_id)
    workflow.id = uuid.uuid4()
    db.add(workflow)
    try:
        await db.commit()
        await db.refresh(workflow)
    except IntegrityError:
        await db.rollback()
        existing = await _fetch_agent_tool_approvals_workflow(db, account_id)
        if existing is None:
            raise
        return existing

    logger.info("Created default Agent Tool Approvals workflow %s", workflow.id)
    return workflow


def hook_tool_origin(tool_name: str, tool_origin: Optional[str]) -> str:
    """Server-side origin of a hook-checked call: ``"mcp"`` or ``"native"``.

    Cursor's MCP hook sets ``tool_origin="mcp"``; Claude Code and Codex
    report an MCP tool only by its ``mcp__server__tool`` name.

    Args:
        tool_name: Tool name the hook reported.
        tool_origin: Hook-reported origin, when the adapter sends one.

    Returns:
        ``"mcp"`` for an MCP tool call, otherwise ``"native"``.
    """
    if tool_origin == "mcp" or parse_mcp_tool_name(tool_name):
        return "mcp"
    return "native"


def parse_mcp_tool_name(tool_name: str) -> Optional[Tuple[str, str]]:
    """Classify Claude Code MCP hooks, retaining the server's route label."""
    parts = tool_name.split("__", 2)
    if len(parts) == 3 and parts[0] == "mcp" and parts[1] and parts[2]:
        return parts[1], parts[2]
    return None


#: Reason on the timeline row of a call that Preloop's firewall decides.
FIREWALL_DECIDES_REASON = "Preloop's tool firewall decides this call"


def names_preloop_server(tool_name: str) -> bool:
    """Whether a hook reported the tool under Preloop's own server label."""
    from preloop.services.builtin_tool_optimizer import PRELOOP_MCP_SERVERS

    route = parse_mcp_tool_name(tool_name)
    return route is not None and route[0] in PRELOOP_MCP_SERVERS


def _served_by_firewall(db: Any, account_id: str, tool_name: str) -> bool:
    """Whether Preloop itself serves this tool to the account.

    A server label is chosen on the agent's machine, so the label alone proves
    nothing. The tool must also be one that Preloop offers under that name.

    Args:
        db: Synchronous database session.
        account_id: Account that owns the calling agent.
        tool_name: Tool name as the hook reported it.

    Returns:
        True when the call reaches Preloop's own tool firewall.
    """
    from preloop.models.crud import crud_mcp_server, crud_mcp_tool
    from preloop.tools.builtin_defs import BUILTIN_TOOL_ANNOTATIONS

    route = parse_mcp_tool_name(tool_name)
    if route is None or not names_preloop_server(tool_name):
        return False
    if route[1] in BUILTIN_TOOL_ANNOTATIONS:
        return True
    servers = crud_mcp_server.get_active_visible_by_account(db, account_id=account_id)
    from preloop.services.runner_mcp import private

    return route[1] in crud_mcp_tool.get_tool_names_by_server_ids(
        db, [server.id for server in servers if not private(server)]
    )


async def resolve_tool_config(
    db: Any, account_id: str, tool_name: str, workflow_id: uuid.UUID
) -> Any:
    """Get or create a ToolConfiguration row for this native tool."""
    from preloop.models.crud.tool_configuration import (
        get_or_create_tool_configuration_async,
        get_tool_config_by_name_and_source_async,
    )
    from preloop.models.schemas.tool_configuration import ToolConfigurationCreate

    config = await get_tool_config_by_name_and_source_async(
        db,
        account_id=account_id,
        tool_name=tool_name,
        tool_source="mcp" if parse_mcp_tool_name(tool_name) else AGENT_TOOL_SOURCE,
    )
    if config is not None:
        return config

    # Insert-if-absent: a concurrent first permission check for the same
    # tool adopts the winner's row without rolling back the session, so the
    # caller's already loaded objects (the workflow) stay usable.
    return await get_or_create_tool_configuration_async(
        db,
        obj_in=ToolConfigurationCreate(
            tool_name=tool_name,
            tool_source="mcp" if parse_mcp_tool_name(tool_name) else AGENT_TOOL_SOURCE,
            account_id=account_id,
            approval_workflow_id=None
            if parse_mcp_tool_name(tool_name)
            else workflow_id,
            is_enabled=True,
            custom_config={},
        ),
        account_id=account_id,
    )


def _native_decision_source(decision: Any) -> Optional[str]:
    """Return the decision's source, not the approval snapshot.

    Allow and deny rules leave ``rule_context`` as None. Prefer the
    ``source`` attribute; fall back to ``rule_context["source"]`` for
    require_approval snapshots and evaluation errors.
    """
    source = getattr(decision, "source", None)
    if isinstance(source, str) and source:
        return source
    ctx = getattr(decision, "rule_context", None)
    if isinstance(ctx, dict):
        raw = ctx.get("source")
        if isinstance(raw, str) and raw:
            return raw
    return None


def _honour_native_policy_decision(
    decision: Any, *, tool_source: str = AGENT_TOOL_SOURCE
) -> bool:
    """True when the evaluator outcome is a real match, not a default allow.

    A match is the decision's ``action`` plus ``source``. Deny (including
    a subject-level disable with no source) always matches. Allow matches
    when ``source`` names a rule, or when the description is not a
    no-match sentinel. Scoped rules match only when their stored source is
    absent or equals the call's tool source: ``agent`` for native tools,
    or ``mcp`` for ``mcp__server__tool`` hook calls.
    """
    from preloop.services.approval_rule_context import (
        SOURCE_RULE_EVALUATION_ERROR,
        SOURCE_SUBJECT_SCOPED_RULE,
        SOURCE_TOOL_ACCESS_RULE,
    )

    if not isinstance(decision, (tuple, list)) or not decision:
        return False
    action = decision[0]
    source = _native_decision_source(decision)
    stored_source = getattr(decision, "stored_source", None)
    if source in (SOURCE_SUBJECT_SCOPED_RULE, "scoped_rule") and stored_source not in (
        None,
        "",
        tool_source,
    ):
        return False
    if action == "deny":
        return True
    if action == "require_approval":
        # The evaluator's legacy "tool default workflow" path is not a
        # matching rule. Honouring it here would defeat
        # native_tool_approvals=off once resolve_tool_config pins a
        # workflow id on an otherwise empty agent-source config.
        return source in {
            SOURCE_TOOL_ACCESS_RULE,
            SOURCE_SUBJECT_SCOPED_RULE,
            SOURCE_RULE_EVALUATION_ERROR,
            "rule",
            "scoped_rule",
            "unknown_tools_default",
            "registry",
        }
    if action != "allow":
        # An unsupported action from a matching native rule is still a match.
        # The caller turns it into a normal policy denial, not a no-rule allow.
        return source in {
            SOURCE_TOOL_ACCESS_RULE,
            SOURCE_SUBJECT_SCOPED_RULE,
            SOURCE_RULE_EVALUATION_ERROR,
            "rule",
            "scoped_rule",
            "unknown_tools_default",
            "registry",
        }
    if source in {
        SOURCE_TOOL_ACCESS_RULE,
        SOURCE_SUBJECT_SCOPED_RULE,
        SOURCE_RULE_EVALUATION_ERROR,
        "rule",
        "scoped_rule",
        "registry",
    }:
        return True
    return getattr(decision, "matched", False) is True


class NativeRuleOutcome(tuple):
    """The ``apply_native_access_rules`` 4-tuple plus where an allow came from.

    Attributes:
        written_allow: True for an allow rule a person wrote and that matched
            this call. Read it with ``getattr``: tests return bare tuples.
    """

    written_allow: bool = False


#: Who or what other than a person may answer Claude Code's own prompt. The
#: hook passes on an allow only with one of these values.
PromptAnsweredBy = Literal["rule", "ai_review", "auto_approve"]


class PermissionDecision(tuple):
    """The ``request_agent_permission`` 4-tuple plus who answered a prompt.

    Attributes:
        prompt_answered_by: Set when the account's setting let a rule, an AI
            review or automatic approval answer Claude Code's own prompt. Read
            it with ``getattr``: tests return bare tuples.
    """

    prompt_answered_by: Optional[PromptAnsweredBy] = None


def _answered(
    by: PromptAnsweredBy, reason: str, request_id: Optional[str] = None
) -> PermissionDecision:
    """An allow for Claude Code's own prompt that no person gave."""
    outcome = PermissionDecision(("allow", reason, request_id, False))
    outcome.prompt_answered_by = by
    return outcome


def _is_written_allow(decision: Any) -> bool:
    """Whether a rule a person wrote allowed the call.

    Rules Preloop seeds and starter rules a catalog server offers are not a
    person's own words about this agent, unless somebody edited them.

    Args:
        decision: The evaluator's decision.

    Returns:
        True for a matching allow rule that is not a generated one.
    """
    from preloop.models.crud.agent_note_policy import is_seeded_allow
    from preloop.services.mcp_catalog import is_starter_allow

    if (
        decision[0] != "allow"
        or getattr(decision, "matched", False) is not True
        or getattr(decision, "source", None) not in ("rule", "scoped_rule")
    ):
        return False
    expression = decision.matched_expression
    return not (
        is_seeded_allow(expression, decision[2])
        or is_starter_allow(expression, decision[2])
    )


async def apply_native_access_rules(
    db: Any,
    *,
    config: Any,
    tool_name: str,
    tool_input: Optional[dict],
    account_id: str,
    user_id: Optional[uuid.UUID],
    managed_agent_id: Optional[uuid.UUID],
    runtime_session_id: Optional[uuid.UUID],
    api_key_id: Optional[uuid.UUID] = None,
    flow_id: Optional[uuid.UUID] = None,
    flow_execution_id: Optional[uuid.UUID] = None,
    record_unapplied_approval_as_allow: bool = False,
    tool_source: Optional[str] = None,
    extra_bindings: Optional[dict] = None,
    managed_agent_name: Optional[str] = None,
    call_id: Optional[str] = None,
    server_args: Optional[dict] = None,
    record: bool = True,
) -> Optional[Tuple[str, str, Optional[Any], Optional[dict]]]:
    """Evaluate blocked-tool and access rules for a native call.

    Returns ``(action, reason, approval_workflow_id, rule_context)`` when a
    matching rule or a blocked configuration decides the call. A match is
    read from the decision's ``action`` and ``source`` (allow and deny
    rules return ``rule_context=None``). Subject-level disables are
    honoured as deny. Scoped rules with a stored ``source`` other than the
    call's tool source (``agent``, or ``mcp`` for ``mcp__`` hook calls) are
    ignored. The result is a :class:`NativeRuleOutcome`, which says whether an
    allow comes from a rule a person wrote. An absent stored source matches either. Returns ``None`` when
    no rule matched so the caller keeps its own path. A legacy tool
    workflow is recorded as the allow that takes effect only when
    ``record_unapplied_approval_as_allow`` is set, because that caller
    will let the command run without creating an approval. The returned
    decision is still no match.

    ``tool_source`` overrides the source derived from the tool name, for
    callers that decide another runtime's calls (``copilot_studio``). For
    such a caller a deny from the account's unknown-tools default carries
    ``rule_context={"source": "unknown_tools_default"}`` so it can be told
    apart from a rule. ``extra_bindings`` adds condition roots next to
    ``args``; they are evaluated in memory and not stored. The agent,
    its session and its key are stored with the decision, so the audit log
    can name who asked: an enrolled agent's key has no person behind it.
    ``call_id`` is the id the session timeline keeps for the same call.
    ``server_args`` repeats the fields the server stamped into ``tool_input``,
    so a request raised while the rules run can tell them from the agent's.
    ``record=False`` asks what the rules would say, and stores nothing.
    """
    from preloop.services.policy_evaluator import evaluate_policy_async

    if config is not None and not bool(config.is_enabled):
        return ("deny", BLOCKED_TOOL_REASON, None, None)
    source_override = tool_source
    mcp_identity = None if source_override else parse_mcp_tool_name(tool_name)
    tool_source = source_override or ("mcp" if mcp_identity else AGENT_TOOL_SOURCE)
    decision = await evaluate_policy_async(
        db,
        tool_name,
        {
            key: value
            for key, value in (tool_input or {}).items()
            if key != "_preloop_origin"
        },
        account_id,
        **({} if record else {"record": False}),
        record_denials=False,
        record_unmatched_allow=record_unapplied_approval_as_allow
        and (mcp_identity is None or mcp_identity[0] != "preloop"),
        tool_configuration_id=config.id if config is not None else None,
        tool_source=tool_source,
        native_check_tool_source=(
            tool_source if record_unapplied_approval_as_allow else None
        ),
        server_label=mcp_identity[0] if mcp_identity else None,
        user_id=user_id,
        execution_id=flow_execution_id,
        subject_context={
            "api_key_id": str(api_key_id) if api_key_id else None,
            "managed_agent_id": str(managed_agent_id) if managed_agent_id else None,
            "flow_id": str(flow_id) if flow_id else None,
            "runtime_session_id": str(runtime_session_id)
            if runtime_session_id
            else None,
            "tool_source": tool_source,
        },
        extra_bindings=extra_bindings,
        extra_details={
            key: str(value)
            for key, value in {
                "managed_agent_id": managed_agent_id,
                "managed_agent_name": managed_agent_name,
                "runtime_session_id": runtime_session_id,
                "api_key_id": api_key_id,
                "flow_id": flow_id,
                "call_id": call_id,
            }.items()
            if value
        },
        **(
            {
                "server_args": {
                    key: value
                    for key, value in server_args.items()
                    if key != "_preloop_origin"
                }
            }
            if server_args
            else {}
        ),
    )
    if not _honour_native_policy_decision(decision, tool_source=tool_source):
        return None
    ctx = getattr(decision, "rule_context", None)
    if (
        source_override
        and ctx is None
        and _native_decision_source(decision) == "unknown_tools_default"
    ):
        ctx = {"source": "unknown_tools_default"}
    action, approval_workflow_id, rule_description = decision
    if action not in ("allow", "deny", "require_approval"):
        return (
            "deny",
            "Unsupported native access rule action",
            None,
            ctx if isinstance(ctx, dict) else None,
        )
    outcome = NativeRuleOutcome(
        (
            action,
            rule_description or f"{action} by access rule",
            approval_workflow_id,
            ctx if isinstance(ctx, dict) else None,
        )
    )
    outcome.written_allow = _is_written_allow(decision)
    return outcome


class PermissionConfigTimeoutError(RuntimeError):
    """The initial permission configuration read timed out before evaluation."""


# Leave 30 seconds in the 600-second host budget for transport and exit.
# Older hooks send no budget. Their disconnect or deadline report ends the wait.
LEGACY_HOOK_WAIT_SECONDS = 570
# The default ingress read timeout is 3615s. Longer-lived plugin hosts
# can use the hour, leaving 15s for the response. CLI hooks send at most 570s.
MAX_HOOK_WAIT_SECONDS = 3600


async def request_agent_permission(
    *,
    base_url: str,
    account_id: str,
    user_id: Optional[uuid.UUID],
    managed_agent_id: Optional[uuid.UUID],
    runtime_session_id: Optional[uuid.UUID],
    managed_agent_name: Optional[str],
    api_key_id: Optional[uuid.UUID] = None,
    source: Optional[str],
    tool_name: str,
    tool_input: Optional[dict],
    agent_reasoning: Optional[str],
    client_decision: Optional[str],
    evaluation_phase: str = "permission_request",
    hook_event_name: str | None = None,
    tool_origin: str | None = None,
    flow_id: Optional[uuid.UUID] = None,
    flow_policy_label: Optional[str] = None,
    approval_request_id: Optional[uuid.UUID] = None,
    hook_wait_seconds: int | None = None,
    disconnected: Callable[[], Awaitable[bool]] | None = None,
    flow_execution_id: Optional[uuid.UUID] = None,
    call_id: Optional[str] = None,
    accepts_prompt_answers: bool = False,
    runs_in_flow: bool = False,
    accepts_local_prompt: bool = False,
    server_args: Optional[dict] = None,
    edit_binding: Optional[dict] = None,
) -> Tuple[str, str, Optional[str], bool]:
    """Decide whether an agent's native tool call may proceed.

    A client ``deny`` is honoured before rules so a Preloop allow cannot
    widen the host agent's policy. Native access rules then run when
    :data:`NATIVE_RULES_OVERRIDE_CLIENT_DECISION` is true (founder decision
    2026-09-05). A matching rule wins over ``client_decision`` ``allow``.
    A blocked (``is_enabled=false``) configuration denies the call. When
    no rule matches, ``client_decision`` ``allow`` and recognized native reads
    proceed. Other calls create an approval. For an interactive agent the
    hook waits for a decision in the console even without a notification
    channel. A decline or timeout denies the call.

    Escalation can be disabled per agent: when the managed agent's
    subject-governance config sets ``native_tool_approvals`` to ``"off"``,
    escalated (ask) calls are approved immediately without asking a human.
    They are still **recorded**: an approval request row is created and
    resolved with ``auto_approved_reason='native_tool_approvals_off'`` and
    audited under the ``[BYPASS]`` prefix with no approver, so the audit trail
    shows what ran unsupervised. Only the notification and the human gate are
    skipped. Explicit client ``allow``/``deny`` decisions are unaffected by
    that switch.

    Args:
        base_url: Preloop base URL for approval links and notifications.
        account_id: Owning account id.
        user_id: User associated with the managed agent credential.
        managed_agent_id: Managed agent raising the request, if known.
        flow_id: Flow whose execution raised the request, if any. Its
            per-flow governance override wins over the agent and account.
        runtime_session_id: Active runtime session id, if known.
        managed_agent_name: Display name shown to approvers.
        api_key_id: Credential the agent authenticated with, recorded on the
            request so approval surfaces can name the key.
        call_id: Id shared with the call's row on the session timeline.
        source: Originating agent adapter (e.g. ``claude_code``).
        tool_name: Native tool name (e.g. ``Bash``).
        tool_input: Tool arguments persisted as approval ``tool_args``,
            together with the fields in ``server_args``.
        server_args: The fields in ``tool_input`` that the server stamped.
            Every other field came from the agent, and one with a reserved
            name is refused.
        agent_reasoning: Optional explanation shown to the approver.
        client_decision: Client policy outcome: ``allow``, ``deny``, or absent/
            ``ask`` to escalate to human approval.
        flow_policy_label: Name of the flow whose approval policy covers
            this call (#1671). When set and no rule requires approval, the
            call is recorded as an approval request auto-approved with
            ``auto_approved_reason='flow_approval_policy'`` instead of
            waiting for a human. Deny rules and require-approval rules still
            win.
        approval_request_id: Id the hook proposed for an approval this call
            creates, so the hook can report when it stops waiting.
        hook_wait_seconds: Native wait budget excluding HTTP headroom.
        disconnected: Whether the host has closed its HTTP request.
        flow_execution_id: Execution named by an execution-scoped flow
            credential. Such a run is unattended: a call that needs a human
            parks the execution instead of holding the hook (see
            :mod:`preloop.services.native_flow_park`), and the decision is
            returned as ``"park"``, which callers must send as a deny.
        hook_event_name: Harness event; Cursor MCP calls never get native read
            defaults. ``PermissionRequest`` from Claude Code is its own prompt
            (:func:`is_claude_code_prompt`): only a person or a deny answers
            it, unless the ``claude_code_prompts`` setting lets a rule, an AI
            review or automatic approval do so.
        accepts_prompt_answers: The hook understands an answer to such a prompt
            that no person gave. Without it, a call the setting would answer is
            left to the terminal and nothing is recorded as approved.
        runs_in_flow: The hook says the call belongs to a flow run, even when
            the run could not be verified. Its prompts are never answered
            without a person.
        accepts_local_prompt: The hook says a person sits at the agent and
            that it can put an unanswered call to the agent's own prompt. The
            verdict stays a denial with ``timed_out``; the request's rule
            context (``asked_locally_by``) tells the caller to hand it back.
            Ignored for flows, protected tools and any account that chose a
            timeout decision.
        edit_binding: How a corrected call can run, from the caller that
            returns its input to the hook. Without it nobody can correct it.
        tool_origin: Harness-observed MCP origin excludes native read defaults.
        evaluation_phase: ``pre_tool_use`` checks central native rules before
            the host permission decision, skipping no-rule automatic escalation.
            The default ``permission_request`` preserves remote host prompts.

    Returns:
        Tuple of ``(decision, reason, request_id, timed_out)`` where
        ``decision`` is ``"allow"``, ``"deny"``, (only with
        ``flow_execution_id``) ``"park"``, or ``"release"`` when a host
        that can prompt (:data:`HOST_PROMPT_SOURCES`) escalated a call no
        rule or flow governs and the account has no approval workflow, or
        Claude Code's own prompt was forwarded while approvals are off: the
        host's own permission prompt decides it. ``request_id`` is set when
        an approval row was created, and ``timed_out`` is True only when the
        deny is the expiry of an unanswered approval rather than a human (or
        policy) judgement. Both remain denials; adapters must not replace
        required central approval with a local prompt. An allow that answers
        Claude Code's own prompt without a person is a
        :class:`PermissionDecision` that says what answered.

    Raises:
        PermissionConfigTimeoutError: The initial tool configuration read timed out.
    """
    started = monotonic()
    budget = min(hook_wait_seconds or LEGACY_HOOK_WAIT_SECONDS, MAX_HOOK_WAIT_SECONDS)

    stamps = dict(server_args or {})
    agent_args = {k: v for k, v in (tool_input or {}).items() if k not in stamps}
    if refused := argument_name_error(agent_args):
        return ("deny", refused, None, False)
    decision = (client_decision or "").strip().lower()
    claude_code_prompt = is_claude_code_prompt(source, hook_event_name)
    # Claude already marks its ordinary reads allow. An ask for a read means
    # an explicit local Ask rule matched; preserve that operator decision.
    native_read_default = is_read_only_native_tool(
        source, tool_name, hook_event_name, tool_origin
    ) and not (source == "claude_code" and decision == "ask")
    # A client deny is never widened by a Preloop allow rule.
    if decision == "deny":
        return ("deny", "Denied by client policy", None, False)
    if not NATIVE_RULES_OVERRIDE_CLIENT_DECISION and decision == "allow":
        return ("allow", "", None, False)

    from preloop.api.loop_safety import run_db_off_loop
    from preloop.services import native_flow_park
    from preloop.services.approval_rule_context import (
        SOURCE_AGENT_PERMISSION_HOOK,
        build_rule_context,
    )
    from preloop.services.approval_service import ApprovalService

    if flow_execution_id is not None:
        # One park per execution: while it waits, nothing else runs and no
        # second approval is raised for a command the agent tried meanwhile.
        parked_reason = await run_db_off_loop(
            lambda: native_flow_park.pending_park_reason(flow_execution_id)
        )
        if parked_reason:
            return ("deny", parked_reason, None, False)
    from preloop.models.crud.approval_request import get_approval_request_async
    from preloop.models.crud.tool_configuration import (
        get_tool_config_by_name_and_source_async,
        get_tool_config_for_route_async,
    )

    async with get_async_db_session() as db:
        # asyncpg can raise a built-in TimeoutError during connection setup
        # or the first query. Keep approval waits and writes outside this catch.
        try:
            if parse_mcp_tool_name(tool_name):
                existing = await get_tool_config_for_route_async(
                    db,
                    account_id=account_id,
                    tool_name=tool_name,
                    tool_source="mcp",
                    mcp_server_id=None,
                )
            else:
                existing = await get_tool_config_by_name_and_source_async(
                    db,
                    account_id=account_id,
                    tool_name=tool_name,
                    tool_source=AGENT_TOOL_SOURCE,
                )
        except TimeoutError as exc:
            raise PermissionConfigTimeoutError from exc
        # A pre-tool check, and a host that already allowed the command,
        # let it run when no rule is honoured. A permission request that
        # still asks, and the permission prompt, create an approval, so
        # they keep the evaluated require-approval row.
        rule_outcome = await apply_native_access_rules(
            db,
            config=existing,
            tool_name=tool_name,
            tool_input=tool_input,
            account_id=account_id,
            user_id=user_id,
            managed_agent_id=managed_agent_id,
            runtime_session_id=runtime_session_id,
            flow_id=flow_id,
            flow_execution_id=flow_execution_id,
            api_key_id=api_key_id,
            managed_agent_name=managed_agent_name,
            call_id=call_id,
            server_args=stamps or None,
            record_unapplied_approval_as_allow=(
                evaluation_phase == "pre_tool_use"
                or decision == "allow"
                or native_read_default
            ),
        )
        from preloop.services.audit.async_writer import outbox_enabled

        if outbox_enabled():
            # Allow/deny paths return without creating an approval request.
            await db.commit()
        matched_require: Optional[Tuple[str, Optional[Any], Optional[dict]]] = None
        written_allow: Optional[str] = None
        if rule_outcome is not None:
            action, reason, rule_wf_id, rule_ctx = rule_outcome
            if action == "deny":
                return (action, reason, None, False)
            if action == "allow":
                if not claude_code_prompt:
                    return (action, reason, None, False)
                if getattr(rule_outcome, "written_allow", False):
                    written_allow = reason
            if action == "require_approval":
                matched_require = (reason, rule_wf_id, rule_ctx)

        if source == "claude_code" and tool_name == "ToolSearch":
            if matched_require is not None:
                return (
                    "deny",
                    "Policy requires approval for tool discovery",
                    None,
                    False,
                )
            return ("allow", "Tool discovery", None, False)

        # Pre-tool hooks run before the host decides whether it will prompt.
        # Clear only the central veto when no rule matched; the adapter must
        # leave native permission processing intact. Never infer client allow.
        if matched_require is None and evaluation_phase == "pre_tool_use":
            return ("allow", "No central native rule requires approval", None, False)

        if matched_require is None and native_read_default:
            return (
                "allow",
                "Read-only native tool; no rule requires approval",
                None,
                False,
            )

        if matched_require is not None and flow_execution_id is not None:
            # A run resumed after approval spends that approval once, for
            # exactly the command that was approved.
            await db.run_sync(end_read_transaction)
            granted = await run_db_off_loop(
                lambda: native_flow_park.consume_grant(
                    execution_id=flow_execution_id,
                    account_id=account_id,
                    tool_name=tool_name,
                    tool_input=tool_input,
                    rule_context=matched_require[2],
                    workflow_id=matched_require[1],
                )
            )
            if granted:
                return (
                    "allow",
                    f"Approved in Preloop (approval request {granted}); allowed once",
                    granted,
                    False,
                )

        if (
            matched_require is None
            and NATIVE_RULES_OVERRIDE_CLIENT_DECISION
            and decision == "allow"
        ):
            return ("allow", "", None, False)

        if (
            flow_execution_id is None
            and managed_agent_id is not None
            and runtime_session_id is not None
        ):
            # A person approved this exact call after its caller had gone.
            # Deny rules were applied above and the credential was checked
            # before this function; the emergency stop is checked here, so
            # all three win over the grant.
            granted = await _spend_late_grant(
                db,
                account_id=account_id,
                managed_agent_id=managed_agent_id,
                runtime_session_id=runtime_session_id,
                tool_name=tool_name,
                tool_input=tool_input,
                rule_context={
                    **((matched_require[2] if matched_require else None) or {}),
                    **(
                        {"approval_behavior": "every_call"}
                        if claude_code_prompt
                        else {}
                    ),
                },
                workflow_id=matched_require[1] if matched_require else None,
            )
            if granted:
                return (
                    "allow",
                    f"Approved in Preloop (approval request {granted}); allowed once",
                    granted,
                    False,
                )

        prompt_mode = CLAUDE_CODE_PROMPTS_ASK
        if claude_code_prompt and matched_require is None:
            prompt_mode = await claude_code_prompts_mode(
                db, account_id, managed_agent_id, flow_id=flow_id
            )
            if prompt_mode == CLAUDE_CODE_PROMPTS_TERMINAL:
                return ("release", CLAUDE_CODE_PROMPTS_RELEASE_REASON, None, False)
            if runs_in_flow or flow_id or flow_execution_id or flow_policy_label:
                prompt_mode = CLAUDE_CODE_PROMPTS_ASK
        if prompt_mode != CLAUDE_CODE_PROMPTS_ASK:
            from preloop.services.kill_switch import (
                TOOL_DENIAL_MESSAGE,
                tools_halted_async,
            )

            # Nothing is approved without a person during an emergency stop. An
            # unreadable halt state raises, which leaves the terminal prompt.
            if await tools_halted_async(db, account_id):
                return ("deny", TOOL_DENIAL_MESSAGE, None, False)
            by_rule = prompt_mode == CLAUDE_CODE_PROMPTS_RULES and written_allow
            if not accepts_prompt_answers and (
                by_rule or prompt_mode == CLAUDE_CODE_PROMPTS_AUTO
            ):
                # This hook would ignore the answer. Approving here would put
                # an approval on record that never took effect.
                return ("release", CLAUDE_CODE_PROMPTS_OLD_CLI_REASON, None, False)
            if by_rule:
                return _answered("rule", f"Allowed by your rule: {written_allow}")
        prompt_auto = prompt_mode == CLAUDE_CODE_PROMPTS_AUTO
        # An older hook drops an AI's answer, so a person is asked as before.
        prompt_ai = prompt_mode == CLAUDE_CODE_PROMPTS_RULES and accepts_prompt_answers
        # Switched-off approvals are about calls that would otherwise run.
        # Claude Code stops for its own prompt in any case.
        approvals_off = (
            not claude_code_prompt
            and (managed_agent_id is not None or flow_id is not None)
            and await native_tool_approvals_disabled(
                db, account_id, managed_agent_id, flow_id=flow_id
            )
        )
        if (
            approvals_off
            and matched_require is None
            and not flow_policy_label
            and names_preloop_server(tool_name)
            and await db.run_sync(
                lambda sync_db: _served_by_firewall(sync_db, account_id, tool_name)
            )
        ):
            # The firewall applies the tool's own rules and may ask a person. An
            # auto-approval recorded here would contradict that decision.
            return ("allow", FIREWALL_DECIDES_REASON, None, False)
        if approvals_off:
            logger.info(
                "Native tool approvals are disabled for managed agent %s / flow %s "
                "(account %s); recording an auto-approved request for tool %s",
                managed_agent_id,
                flow_id,
                account_id,
                tool_name,
            )

        # Without any workflow, a hook that can defer hands an ordinary
        # escalation back to the host prompt instead of creating a workflow
        # whose unanswered requests decline every call (fail closed only
        # where a rule or policy asked for central approval).
        may_release = (
            matched_require is None
            and not approvals_off
            and not prompt_auto
            and flow_id is None
            and flow_execution_id is None
            and not flow_policy_label
            and source in HOST_PROMPT_SOURCES
        )
        try:
            resolved = await resolve_workflow(
                db,
                account_id,
                user_id,
                managed_agent_id=managed_agent_id,
                flow_id=flow_id,
                create=not may_release,
            )
            if resolved is None:
                return ("release", NO_WORKFLOW_RELEASE_REASON, None, False)
            workflow = resolved
            if matched_require and matched_require[1] is not None:
                from preloop.models.crud.approval_workflow import (
                    get_approval_workflow_async,
                )

                rule_workflow = await get_approval_workflow_async(
                    db,
                    workflow_id=matched_require[1],
                    account_id=account_id,
                )
                if rule_workflow is None:
                    return (
                        "deny",
                        "Required approval route is unavailable",
                        None,
                        False,
                    )
                workflow = rule_workflow
            rule_context = (
                matched_require[2]
                if matched_require and matched_require[2] is not None
                else build_rule_context(
                    source=SOURCE_AGENT_PERMISSION_HOOK,
                    decision="require_approval",
                    rule_name=(
                        "Claude Code safety prompt"
                        if claude_code_prompt
                        else "Agent permission hook"
                    ),
                    explanation=(
                        CLAUDE_CODE_PROMPT_RULE_EXPLANATION
                        if claude_code_prompt and matched_require
                        else CLAUDE_CODE_PROMPT_EXPLANATIONS[prompt_mode]
                        if claude_code_prompt
                        else None
                    ),
                )
            )
            if matched_require or not (
                approvals_off or flow_policy_label or prompt_auto
            ):
                from preloop.services.member_asks import delivery

                workflow, routed = await delivery(
                    db, workflow, user_id, rule_context, managed_agent_id
                )
                rule_context = routed or rule_context
            park_window_seconds: Optional[int] = None
            # Server-set, never caller-set: get_approval_status reports the
            # decision of a hook-recorded request without running it and
            # names its origin (#2595). Claude Code reports MCP tools as
            # ``mcp__server__tool`` without a tool_origin.
            stamps[TOOL_ORIGIN_MARKER] = hook_tool_origin(tool_name, tool_origin)
            delivery_warning = None
            if flow_execution_id is None and (
                matched_require is not None
                or not (approvals_off or flow_policy_label or prompt_auto)
            ):
                workflow_id = workflow.id
                await db.run_sync(end_read_transaction)
                delivery_warning = await run_db_off_loop(
                    lambda: native_delivery_warning(
                        account_id, workflow_id, managed_agent_id
                    )
                )
                if delivery_warning:
                    stamps[NATIVE_DELIVERY_WARNING] = delivery_warning
            if (
                flow_execution_id is None
                and managed_agent_id is not None
                and runtime_session_id is not None
            ):
                # The fingerprint of the exact call, so that an approval that
                # comes after this hook has gone can allow it once.
                stamps[SESSION_GRANT_MARKER] = session_grant.grant_marker(
                    tool_name, tool_input
                )
            if flow_execution_id is not None:
                workflow_for_window = workflow
                await db.run_sync(end_read_transaction)
                window = await run_db_off_loop(
                    lambda: native_flow_park.resolve_window(
                        flow_execution_id, workflow_for_window
                    )
                )
                park_window_seconds = int(window.seconds)
                rule_context = {
                    **rule_context,
                    "answer_window_source": getattr(window, "source", "flow"),
                }
                stamps[native_flow_park.NATIVE_PARK_MARKER] = (
                    native_flow_park.park_marker(
                        flow_execution_id, tool_name, tool_input
                    )
                )

            service = ApprovalService(db, base_url)
            registry_request_id = (
                (matched_require[2] or {}).get("registry_approval_request_id")
                if matched_require
                else None
            )
            if registry_request_id:
                from preloop.models.crud.approval_request import (
                    get_approval_request_async,
                )

                approval = await get_approval_request_async(
                    db, request_id=registry_request_id
                )
                if approval is None or str(approval.account_id) != str(account_id):
                    return ("deny", "Registry approval is unavailable", None, False)
            else:
                # A rule can choose a private destination for this call only.
                # Any new tool configuration inherits the reusable baseline.
                config = existing or await resolve_tool_config(
                    db, account_id, tool_name, resolved.id
                )
                # A matching require_approval rule carries its own context.
                # Otherwise the agent's hook escalated and no rule decided.
                if claude_code_prompt:
                    # A remembered approval must not answer this question, and
                    # an expired one is asked by Claude Code itself.
                    rule_context = {
                        **rule_context,
                        "approval_behavior": "every_call",
                        ASKED_LOCALLY_ON_EXPIRY: True,
                        **({AI_REVIEW_MAY_APPROVE: True} if prompt_ai else {}),
                    }
                elif (
                    accepts_local_prompt
                    and host_can_ask(source, hook_event_name, evaluation_phase)
                    and not (
                        flow_id
                        or flow_execution_id
                        or flow_policy_label
                        or runs_in_flow
                        or approvals_off
                    )
                    and not is_timeout_protected_tool(tool_name)
                    and not await timeout_decision_chosen_async(db, account_id)
                ):
                    # Nobody decided that silence means no. If the approval
                    # expires, the person at the agent answers instead.
                    rule_context = {
                        **rule_context,
                        ASKED_LOCALLY_ON_EXPIRY: True,
                        ASKED_LOCALLY_BY: source,
                    }
                approval = await service.create_and_notify(
                    account_id=account_id,
                    tool_configuration_id=config.id,
                    approval_workflow=workflow,
                    tool_name=tool_name,
                    tool_args=agent_args,
                    server_args=stamps,
                    agent_reasoning=agent_reasoning,
                    execution_id=(
                        str(flow_execution_id)
                        if flow_execution_id is not None
                        else None
                    ),
                    timeout_seconds=park_window_seconds,
                    user_id=user_id,
                    managed_agent_id=managed_agent_id,
                    runtime_session_id=runtime_session_id,
                    managed_agent_name=managed_agent_name,
                    api_key_id=api_key_id,
                    request_id=approval_request_id,
                    standing_bypass_reason=(
                        models.AutoApprovedReason.CLAUDE_CODE_PROMPTS_AUTO
                        if prompt_auto
                        else models.AutoApprovedReason.NATIVE_TOOL_APPROVALS_OFF
                        if approvals_off and matched_require is None
                        else models.AutoApprovedReason.FLOW_APPROVAL_POLICY
                        if flow_policy_label and matched_require is None
                        else None
                    ),
                    standing_bypass_text=(
                        CLAUDE_CODE_PROMPTS_AUTO_TEXT
                        if prompt_auto
                        else f"Auto-approved by the approval rule of flow {flow_policy_label}"
                        if flow_policy_label
                        and matched_require is None
                        and not approvals_off
                        else None
                    ),
                    rule_context=rule_context,
                    **({"edit_binding": edit_binding} if edit_binding else {}),
                )

        except Exception:
            # The recording path must never become a new way to block an agent
            # whose operator explicitly switched approvals off. Losing the audit
            # row is bad; silently gating a tool call the operator said should
            # not be gated is worse, and would read as a regression. Enforced
            # agents still fail closed by propagating.
            if not approvals_off or matched_require is not None:
                raise
            logger.error(
                "Failed to record the auto-approved request for managed agent %s (account %s, tool %s); allowing per governance config",
                managed_agent_id,
                account_id,
                tool_name,
            )
            return (
                "allow",
                "Native tool approvals are disabled for this agent in Preloop",
                None,
                False,
            )

        request_id = str(approval.id)
        status = approval.status
        comment = agent_visible_comment(approval)
        automatic = getattr(approval, "auto_approved_reason", None)
        if status == "approved":
            if (
                prompt_auto
                and automatic == models.AutoApprovedReason.CLAUDE_CODE_PROMPTS_AUTO
            ):
                return _answered(
                    "auto_approve", CLAUDE_CODE_PROMPTS_AUTO_TEXT, request_id
                )
            if (
                prompt_ai
                and getattr(approval, "decided_by_ai", False) is True
                and automatic is None
            ):
                return _answered(
                    "ai_review", comment or "Approved by AI review", request_id
                )
        expires_at = getattr(approval, "expires_at", None)
        timeout_notice = (
            approval.timeout_approval_notice
            if getattr(approval, "timeout_decision", None) == "approve"
            else None
        )

    # AI-driven workflows resolve immediately inside create_and_notify.
    if status in ("approved", "declined", "cancelled", "expired"):
        return (
            "allow" if status == "approved" else "deny",
            comment or f"Approval {status}",
            request_id,
            status == "expired",
        )

    if flow_execution_id is not None:
        parked = await run_db_off_loop(
            lambda: native_flow_park.park(
                execution_id=flow_execution_id,
                approval_request_id=uuid.UUID(request_id),
                expires_at=expires_at,
                account_id=account_id,
                tool_name=tool_name,
            )
        )
        if parked:
            mode = await run_db_off_loop(
                lambda: native_flow_park.resume_mode(flow_execution_id)
            )
            return (
                "park",
                native_flow_park.parked_message(
                    request_id, expires_at, resume_mode=str(mode)
                )
                + (f" {timeout_notice}" if timeout_notice else ""),
                request_id,
                False,
            )
        # Not parked: the run is no longer live, or the request was decided
        # in the meantime. Never hold an unattended hook; read once and
        # report pending separately from a decision.
        async with get_async_db_session() as poll_db:
            req = await get_approval_request_async(
                poll_db, request_id=uuid.UUID(request_id)
            )
            status = req.status if req is not None else "missing"
            comment = agent_visible_comment(req) if req is not None else None
        if status == "approved":
            return ("allow", comment or "", request_id, False)
        if status == "pending":
            return (
                "pending",
                "This run could not pause. " + polling_message(request_id, retry=True),
                request_id,
                False,
            )
        return (
            "deny",
            comment
            or "Approval required, and this execution could not be paused for it",
            request_id,
            status == "expired",
        )

    # Poll with a FRESH session each iteration so the external decide() commit
    # is observed (a single long-lived session would serve a stale identity-map
    # copy and never see the decision).
    # Include setup and database time. A short host deadline never changes
    # expires_at, even if a legacy hook leaves without reporting its timeout.
    deadline = max(0.0, budget - (monotonic() - started))
    if isinstance(expires_at, datetime):
        deadline = min(deadline, max(0.0, seconds_until(expires_at)))
    wait_started = monotonic()
    elapsed = 0.0
    while True:
        elapsed = max(elapsed, monotonic() - wait_started)
        delay = min(2.0, max(0.0, deadline - elapsed))
        if delay > 0:
            await asyncio.sleep(delay)
        elapsed = max(elapsed + delay, monotonic() - wait_started)
        if disconnected and await disconnected():
            async with get_async_db_session() as poll_db:
                await ApprovalService(poll_db, base_url).expire_request(
                    uuid.UUID(request_id),
                    reason="hook_deadline",
                    detail="The hook disconnected",
                )
            break
        async with get_async_db_session() as poll_db:
            req = await get_approval_request_async(
                poll_db, request_id=uuid.UUID(request_id)
            )
            if req is None:
                return ("deny", "Approval request not found", request_id, False)
            timeout_due = (
                isinstance(req.expires_at, datetime)
                and seconds_until(req.expires_at) <= 0
            )
            context = getattr(req, "rule_context", None)
            if isinstance(context, dict) and context.get("wait_ended_at"):
                # The deadline endpoint already owns delivery. Do not spend
                # a late grant if the decision landed before this poll.
                break
            if req.status == "pending" and (timeout_due or elapsed >= deadline):
                service = ApprovalService(poll_db, base_url)
                locked = await service.get_approval_request_for_update(req.id)
                if locked is not None:
                    req = locked
                    if req.status == "pending":
                        if elapsed >= deadline:
                            req = (
                                await service.expire_request(
                                    req.id,
                                    reason="hook_deadline",
                                    detail="The hook stopped waiting",
                                )
                                or req
                            )
                        else:
                            req = await service.expire_if_overdue(req) or req
            status = req.status
            comment = agent_visible_comment(req)
            # Rolling back the poll transaction detaches and expires the row.
            session_call = status == "approved" and session_grant.is_session_call(req)
        if status == "approved":
            # This call is the approved call. Record that it took the
            # approval, so the same approval cannot allow a second run.
            if session_call and not await run_db_off_loop(
                lambda: session_grant.taken_by_waiting_call(
                    account_id=account_id, request_id=request_id
                )
            ):
                return (
                    "deny",
                    "This approval cannot be used again.",
                    request_id,
                    False,
                )
            return ("allow", comment or "", request_id, False)
        if status in ("declined", "cancelled"):
            return ("deny", comment or f"Approval {status}", request_id, False)
        if status == "expired":
            return ("deny", comment or "Approval expired", request_id, True)
        if elapsed >= deadline:
            break

    return (
        "pending",
        polling_message(request_id, retry=True),
        request_id,
        False,
    )


async def _spend_late_grant(
    db: Any,
    *,
    account_id: str,
    managed_agent_id: Any,
    runtime_session_id: Any,
    tool_name: str,
    tool_input: Optional[Dict[str, Any]],
    rule_context: dict[str, Any] | None = None,
    workflow_id: Any = None,
) -> Optional[str]:
    """Spend a late approval of exactly this call, unless tools are halted.

    Args:
        db: The hook's async session.
        account_id: Owning account.
        managed_agent_id: Agent that makes the call.
        runtime_session_id: Session that makes the call.
        tool_name: Native tool name.
        tool_input: Tool arguments as the hook sent them.

    Returns:
        The approval request id spent, or None. None also when the halt
        state cannot be read: a grant is never honoured on a guess.
    """
    from preloop.api.loop_safety import run_db_off_loop
    from preloop.services.kill_switch import tools_halted_async

    try:
        if await tools_halted_async(db, account_id):
            return None
    except Exception:  # noqa: BLE001 - fail closed, the call asks again
        logger.error("Halt state unreadable; a late grant was not considered")
        return None
    await db.run_sync(end_read_transaction)
    spent: Optional[str] = await run_db_off_loop(
        lambda: session_grant.spend(
            account_id=account_id,
            managed_agent_id=managed_agent_id,
            runtime_session_id=runtime_session_id,
            tool_name=tool_name,
            tool_input=tool_input,
            rule_context=rule_context,
            workflow_id=workflow_id,
        )
    )
    return spent


#: Reason given while an external call waits for its first approval.
EXTERNAL_APPROVAL_REQUESTED = "Approval requested. Ask again once it is approved."
#: Reason given while an identical request is still undecided.
EXTERNAL_APPROVAL_PENDING = "Approval is pending."


@dataclass(frozen=True)
class ExternalDecision:
    """Verdict for one tool call of an agent that runs outside Preloop.

    Attributes:
        action: ``allow``, ``deny``, ``deny_unknown_tool`` (the account's
            unknown-tools default denied it), ``approval_required`` (an
            approval request was created now) or ``approval_pending`` (an
            identical request is still undecided).
        reason: Text that may be shown to the agent's user.
        rule_context: Context of the rule that decided, when one did.
        approval_request_id: Request created, pending or spent, if any.
    """

    action: str
    reason: str
    rule_context: Optional[dict] = None
    approval_request_id: Optional[uuid.UUID] = None


def external_call_fingerprint(tool_name: str, tool_input: Optional[dict]) -> str:
    """Stable fingerprint of one external tool call.

    Every argument counts, so a retry with any changed or added value is a
    different call.

    Args:
        tool_name: Tool name as the runtime reported it.
        tool_input: Tool arguments.

    Returns:
        A sha256 hex digest.
    """
    import hashlib
    import json

    clean = {str(k): v for k, v in (tool_input or {}).items()}
    body = json.dumps(
        {"tool": tool_name, "input": clean}, sort_keys=True, default=str
    ).encode()
    return hashlib.sha256(body).hexdigest()


async def decide_external_tool_call(
    *,
    base_url: str,
    account_id: str,
    managed_agent_id: uuid.UUID,
    managed_agent_name: Optional[str],
    tool_name: str,
    tool_input: Optional[dict],
    tool_source: str,
    grant_max_age_seconds: int,
    extra_bindings: Optional[dict] = None,
) -> ExternalDecision:
    """Decide one tool call of an external runtime without ever waiting.

    The runtime (for example Copilot Studio threat detection) needs an
    answer within a second, so a call that needs a person is blocked and
    the identical retry is allowed once after approval:

    1. Access rules run as for native calls (:func:`apply_native_access_rules`
       with ``tool_source``). Allow and deny return at once; a deny from the
       account's unknown-tools default returns ``deny_unknown_tool``.
    2. On ``require_approval`` an approved, unspent request for the same
       agent, tool and fingerprint is consumed (single use, at most
       ``grant_max_age_seconds`` old) and the call is allowed.
    3. Otherwise an undecided identical request returns ``approval_pending``.
    4. Otherwise one request is created with ``create_and_notify`` and
       ``approval_required`` returned.

    Declined, cancelled and expired requests never allow a call.
    ``extra_bindings`` are condition inputs only; they are never written to
    the approval request.

    Args:
        base_url: Preloop base URL for approval links.
        account_id: Owning account.
        managed_agent_id: Agent making the call.
        managed_agent_name: Agent name shown to approvers.
        tool_name: Tool name as the runtime reported it.
        tool_input: Tool arguments.
        tool_source: Tool source for rules and configurations.
        grant_max_age_seconds: Oldest approval that may still be spent.
        extra_bindings: Additional condition roots.

    Returns:
        The decision.
    """
    from preloop.models.crud.approval_request import crud_approval_request
    from preloop.models.crud.tool_configuration import (
        get_or_create_tool_configuration_async,
        get_tool_config_by_name_and_source_async,
    )
    from preloop.models.schemas.tool_configuration import ToolConfigurationCreate
    from preloop.services.approval_service import ApprovalService

    if refused := argument_name_error(tool_input):
        return ExternalDecision("deny", refused)
    clean_input = dict(tool_input or {})
    async with get_async_db_session() as db:
        config = await get_tool_config_by_name_and_source_async(
            db, account_id=account_id, tool_name=tool_name, tool_source=tool_source
        )
        outcome = await apply_native_access_rules(
            db,
            config=config,
            tool_name=tool_name,
            tool_input=clean_input,
            account_id=account_id,
            user_id=None,
            managed_agent_id=managed_agent_id,
            runtime_session_id=None,
            managed_agent_name=managed_agent_name,
            tool_source=tool_source,
            extra_bindings=extra_bindings,
        )
        if outcome is None:
            await db.commit()
            return ExternalDecision("allow", "No rule requires approval")
        action, reason, rule_wf_id, rule_ctx = outcome
        if action == "allow":
            await db.commit()
            return ExternalDecision("allow", reason, rule_ctx)
        if action == "deny":
            await db.commit()
            unknown = (rule_ctx or {}).get("source") == "unknown_tools_default"
            return ExternalDecision(
                "deny_unknown_tool" if unknown else "deny", reason, rule_ctx
            )

        fingerprint = external_call_fingerprint(tool_name, clean_input)
        # Resolve (and possibly create, which commits) the workflow and the
        # tool configuration before taking the lock: a commit releases it.
        if config is None:
            config = await get_or_create_tool_configuration_async(
                db,
                obj_in=ToolConfigurationCreate(
                    tool_name=tool_name,
                    tool_source=tool_source,
                    account_id=account_id,
                    approval_workflow_id=None,
                    is_enabled=True,
                    custom_config={},
                ),
                account_id=account_id,
            )
        # Keep the id only: resolving the workflow may roll back on a race,
        # which expires loaded rows.
        config_id = config.id
        if rule_wf_id is not None:
            from preloop.models.crud.approval_workflow import (
                get_approval_workflow_async,
            )

            workflow = await get_approval_workflow_async(
                db, workflow_id=rule_wf_id, account_id=account_id
            )
            if workflow is None:
                await db.commit()
                return ExternalDecision(
                    "deny", "Required approval route is unavailable", rule_ctx
                )
        else:
            workflow = await resolve_workflow(
                db, account_id, None, managed_agent_id=managed_agent_id
            )
        await db.commit()

        # Serialise identical calls from here to the commit that records the
        # request, so two concurrent first calls create one request, not two.
        await db.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended(
                        f"external-grant:{account_id}:{managed_agent_id}:"
                        f"{tool_name}:{fingerprint}",
                        0,
                    )
                )
            )
        )
        existing = await db.run_sync(
            lambda s: crud_approval_request.find_external_grant(
                s,
                account_id=account_id,
                managed_agent_id=managed_agent_id,
                tool_name=tool_name,
                fingerprint=fingerprint,
                source=tool_source,
                max_age_seconds=grant_max_age_seconds,
            )
        )
        if existing is not None and existing.status == "approved":
            request_id = existing.id
            consumed = await db.run_sync(
                lambda s: crud_approval_request.consume_external_grant(
                    s,
                    request_id=request_id,
                    account_id=account_id,
                    fingerprint=fingerprint,
                    max_age_seconds=grant_max_age_seconds,
                    source=tool_source,
                    commit=False,
                )
            )
            if consumed:
                await db.commit()
                return ExternalDecision(
                    "allow",
                    f"Approved in Preloop (approval request {request_id}); "
                    "allowed once",
                    rule_ctx,
                    request_id,
                )
        elif existing is not None:
            await db.commit()
            return ExternalDecision(
                "approval_pending", EXTERNAL_APPROVAL_PENDING, rule_ctx, existing.id
            )

        from preloop.services.member_asks import delivery

        workflow, rule_ctx = await delivery(
            db, workflow, None, rule_ctx, managed_agent_id
        )
        approval = await ApprovalService(db, base_url).create_and_notify(
            account_id=account_id,
            tool_configuration_id=config_id,
            approval_workflow=workflow,
            tool_name=tool_name,
            tool_args=dict(clean_input),
            # Recorded for another runtime: Preloop decides it, never runs it.
            server_args={TOOL_ORIGIN_MARKER: "native"},
            managed_agent_id=managed_agent_id,
            managed_agent_name=managed_agent_name,
            rule_context=rule_ctx,
            external_grant={"fingerprint": fingerprint, "source": tool_source},
        )
        await db.commit()
        return ExternalDecision(
            "approval_required", EXTERNAL_APPROVAL_REQUESTED, rule_ctx, approval.id
        )
