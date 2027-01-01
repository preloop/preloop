"""Helpers for caller-scoped governance."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import TYPE_CHECKING, Any, Callable, Optional, get_args

from preloop.schemas.subject_governance import (
    ClaudeCodePrompts,
    NATIVE_TOOL_APPROVALS_ENFORCE,
    NATIVE_TOOL_APPROVALS_OFF,
)
from preloop.tools.builtin_defs import TOOL_NAME_ALIASES

if TYPE_CHECKING:
    from preloop.services.model_allowlist import ModelScopePolicy

SUBJECT_GOVERNANCE_KEY = "subject_governance"
SUBJECT_TYPE_MANAGED_AGENTS = "managed_agents"
SUBJECT_TYPE_MEMBERS = "members"
SUBJECT_TYPE_MCP_CLIENTS = "mcp_clients"
SUBJECT_TYPE_API_KEYS = "api_keys"
# Per-flow overrides: govern the traffic of every execution of one flow.
SUBJECT_TYPE_FLOWS = "flows"
# Developers behind a trusted upstream gateway key (``gateway_subject`` rows).
SUBJECT_TYPE_GATEWAY_SUBJECTS = "gateway_subjects"
SUBJECT_TYPES = (
    SUBJECT_TYPE_MEMBERS,
    SUBJECT_TYPE_MCP_CLIENTS,
    SUBJECT_TYPE_MANAGED_AGENTS,
    SUBJECT_TYPE_API_KEYS,
    SUBJECT_TYPE_FLOWS,
    SUBJECT_TYPE_GATEWAY_SUBJECTS,
)

# Account-wide governance defaults that per-subject configs inherit from.
# Lives beside the per-subject buckets inside the same store so one JSON
# read serves both resolution steps.
ACCOUNT_DEFAULTS_KEY = "account_defaults"


def empty_subject_governance_store() -> dict[str, Any]:
    return {
        SUBJECT_TYPE_MANAGED_AGENTS: {},
        SUBJECT_TYPE_MEMBERS: {},
        SUBJECT_TYPE_MCP_CLIENTS: {},
        SUBJECT_TYPE_API_KEYS: {},
        SUBJECT_TYPE_GATEWAY_SUBJECTS: {},
        SUBJECT_TYPE_FLOWS: {},
        ACCOUNT_DEFAULTS_KEY: {},
    }


def normalize_subject_governance_store(
    meta_data: Optional[dict[str, Any]],
) -> dict[str, Any]:
    meta_data = meta_data or {}
    store = meta_data.get(SUBJECT_GOVERNANCE_KEY)
    if not isinstance(store, dict):
        return empty_subject_governance_store()
    normalized = empty_subject_governance_store()
    for subject_type in SUBJECT_TYPES:
        value = store.get(subject_type)
        normalized[subject_type] = value if isinstance(value, dict) else {}
    # account_defaults must survive every normalize/rewrite cycle: a
    # per-agent governance save round-trips the whole store through this
    # function, and dropping the key here would silently erase the account
    # default on the next unrelated write.
    defaults = store.get(ACCOUNT_DEFAULTS_KEY)
    normalized[ACCOUNT_DEFAULTS_KEY] = defaults if isinstance(defaults, dict) else {}
    return normalized


def get_subject_governance(
    meta_data: Optional[dict[str, Any]], *, subject_type: str, subject_id: str
) -> dict[str, Any]:
    store = normalize_subject_governance_store(meta_data)
    subject_bucket = store.get(subject_type)
    if not isinstance(subject_bucket, dict):
        return {}
    config = subject_bucket.get(str(subject_id))
    return deepcopy(config) if isinstance(config, dict) else {}


def governance_revision(config: Optional[dict[str, Any]]) -> str:
    """Name one stored config, so a change based on an older one is noticed.

    An absent config and one that sets nothing govern alike and share a name.
    """
    stored = sanitize_subject_governance_config(config or {})
    return hashlib.sha256(
        json.dumps(stored, sort_keys=True, default=str).encode()
    ).hexdigest()[:32]


# Fields added after clients started to save whole configs.
_KEPT_WHEN_OMITTED = ("claude_code_prompts", "denied_models", "follow_new_releases")


def keep_omitted_fields(
    meta_data: Optional[dict[str, Any]],
    *,
    subject_type: str,
    subject_id: str,
    config: dict[str, Any],
    sent: set[str],
) -> dict[str, Any]:
    """Return the config to store for a governance update.

    These updates replace the whole config. A client that predates a field
    cannot send it and must not reset it.

    Args:
        meta_data: Metadata of the account that owns the subject.
        subject_type: Governance bucket of the subject.
        subject_id: Subject within the bucket.
        config: Update as received, with defaults filled in.
        sent: Names of the fields the client sent.

    Returns:
        The full config, with stored values the client did not mention.
    """
    stored = get_subject_governance(
        meta_data, subject_type=subject_type, subject_id=subject_id
    )
    omitted = {f: stored.get(f) for f in _KEPT_WHEN_OMITTED if f not in sent}
    return {**config, **omitted}


def set_subject_governance(
    meta_data: Optional[dict[str, Any]],
    *,
    subject_type: str,
    subject_id: str,
    config: Optional[dict[str, Any]],
) -> dict[str, Any]:
    normalized_meta = deepcopy(meta_data or {})
    store = normalize_subject_governance_store(normalized_meta)
    subject_bucket = store.setdefault(subject_type, {})
    # Whole-config updates (including rule proposals and resets) have no
    # authority to change the owner's separate approval decision.
    keep_own_asks = (
        subject_type == SUBJECT_TYPE_MEMBERS
        and isinstance(saved := subject_bucket.get(str(subject_id)), dict)
        and saved.get("decide_own_asks") is True
    )
    if config:
        subject_bucket[str(subject_id)] = sanitize_subject_governance_config(config)
    else:
        subject_bucket.pop(str(subject_id), None)
    if keep_own_asks:
        subject_bucket.setdefault(str(subject_id), {})["decide_own_asks"] = True
    normalized_meta[SUBJECT_GOVERNANCE_KEY] = store
    return normalized_meta


def get_account_governance_defaults(
    meta_data: Optional[dict[str, Any]],
) -> dict[str, Any]:
    """Return the account-wide governance defaults bucket."""
    store = normalize_subject_governance_store(meta_data)
    defaults = store.get(ACCOUNT_DEFAULTS_KEY)
    return deepcopy(defaults) if isinstance(defaults, dict) else {}


def follows_new_releases(
    meta_data: Optional[dict[str, Any]],
    *,
    subject_type: str,
    config: dict[str, Any],
) -> bool:
    """Resolve whether a scope's model list admits newer releases.

    Args:
        meta_data: Metadata of the account that owns the subject.
        subject_type: Governance bucket of the subject.
        config: The subject's stored governance config.

    Returns:
        The subject's own choice. Without one, a managed agent inherits the
        account default, which is on; every other subject stays exact.
    """
    own = config.get("follow_new_releases")
    if isinstance(own, bool):
        return own
    if subject_type != SUBJECT_TYPE_MANAGED_AGENTS:
        return False
    defaults = get_account_governance_defaults(meta_data)
    return defaults.get("follow_new_releases") is not False


def model_scope_policy(
    scope_type: str, config: dict[str, Any], *, follow: bool
) -> Optional[ModelScopePolicy]:
    """Build the model rules of one scope from its stored config.

    Args:
        scope_type: Subject type of the scope.
        config: The stored governance config.
        follow: Resolved newer-release switch.

    Returns:
        The policy, or ``None`` when the scope lists and blocks nothing.
    """
    from preloop.services.model_allowlist import (
        ModelScopePolicy,
        normalize_allowed_models,
    )

    lists = []
    for field in ("allowed_models", "denied_models"):
        raw = config.get(field)
        lists.append(
            tuple(normalize_allowed_models(raw if isinstance(raw, list) else None))
        )
    allowed, denied = lists
    if not allowed and not denied:
        return None
    return ModelScopePolicy(scope_type, allowed, denied, follow)


def set_account_governance_defaults(
    meta_data: Optional[dict[str, Any]],
    *,
    defaults: Optional[dict[str, Any]],
) -> dict[str, Any]:
    """Persist sanitized account-wide governance defaults into meta_data."""
    normalized_meta = deepcopy(meta_data or {})
    store = normalize_subject_governance_store(normalized_meta)
    store[ACCOUNT_DEFAULTS_KEY] = sanitize_account_governance_defaults(defaults or {})
    normalized_meta[SUBJECT_GOVERNANCE_KEY] = store
    return normalized_meta


def claude_code_prompts_value(value: Any) -> Optional[str]:
    """Normalize a stored choice for Claude Code's own prompts.

    Args:
        value: Raw value from a payload or the governance store.

    Returns:
        "ask", "rules", "auto", "terminal", or None when nothing valid is set.
    """
    normalized = str(value or "").strip().lower()
    return normalized if normalized in get_args(ClaudeCodePrompts) else None


def sanitize_account_governance_defaults(defaults: dict[str, Any]) -> dict[str, Any]:
    """Keep only the fields account defaults may carry.

    Deliberately a subset of the per-subject config: defaults cover approval
    behavior and the newer-release switch, not per-subject tool/model lists.
    """
    sanitized: dict[str, Any] = {
        "native_tool_approvals": None,
        "claude_code_prompts": claude_code_prompts_value(
            defaults.get("claude_code_prompts")
        ),
        "approval_workflow_id": None,
    }
    mode = defaults.get("justification_mode")
    if mode in ("off", "optional", "required"):
        sanitized["justification_mode"] = mode
    native_tool_approvals = defaults.get("native_tool_approvals")
    if isinstance(native_tool_approvals, str):
        normalized_value = native_tool_approvals.strip().lower()
        if normalized_value in (
            NATIVE_TOOL_APPROVALS_ENFORCE,
            NATIVE_TOOL_APPROVALS_OFF,
        ):
            sanitized["native_tool_approvals"] = normalized_value
    follow = defaults.get("follow_new_releases")
    sanitized["follow_new_releases"] = follow if isinstance(follow, bool) else None
    for key in ("question_window_seconds", "approval_window_seconds"):
        value = defaults.get(key)
        if type(value) is int and 300 <= value <= 2592000:
            sanitized[key] = value
    if defaults.get("notification_policy") is not None:
        from preloop.models.notification_policy import NotificationPolicy

        sanitized["notification_policy"] = NotificationPolicy.model_validate(
            defaults["notification_policy"]
        ).model_dump()
    if defaults.get("wake_after_approval") is False:
        sanitized["wake_after_approval"] = False
    question_defaults = defaults.get("question_defaults_on_timeout")
    sanitized["question_defaults_on_timeout"] = (
        question_defaults if isinstance(question_defaults, bool) else None
    )
    approval_workflow_id = defaults.get("approval_workflow_id")
    if approval_workflow_id is not None and str(approval_workflow_id).strip():
        sanitized["approval_workflow_id"] = str(approval_workflow_id).strip()
    return sanitized


def sanitize_subject_governance_config(config: dict[str, Any]) -> dict[str, Any]:
    sanitized: dict[str, Any] = {
        "allowed_models": [],
        "model_budgets": {},
        "tool_rules": {},
        "tool_enabled_overrides": {},
        "context_optimization": {},
    }
    allowed_models = config.get("allowed_models")
    if isinstance(allowed_models, list):
        sanitized["allowed_models"] = [
            str(item).strip() for item in allowed_models if str(item).strip()
        ]
    denied_models = config.get("denied_models")
    sanitized["denied_models"] = (
        [
            item.strip()
            for item in denied_models
            if isinstance(item, str) and item.strip()
        ]
        if isinstance(denied_models, list)
        else []
    )
    follow = config.get("follow_new_releases")
    sanitized["follow_new_releases"] = follow if isinstance(follow, bool) else None
    model_budgets = config.get("model_budgets")
    if isinstance(model_budgets, dict):
        sanitized["model_budgets"] = deepcopy(model_budgets)
    tool_rules = config.get("tool_rules")
    if isinstance(tool_rules, dict):
        sanitized["tool_rules"] = deepcopy(tool_rules)
    tool_enabled_overrides = config.get("tool_enabled_overrides")
    if isinstance(tool_enabled_overrides, dict):
        sanitized["tool_enabled_overrides"] = deepcopy(tool_enabled_overrides)
    context_optimization = config.get("context_optimization")
    if isinstance(context_optimization, dict):
        sanitized["context_optimization"] = deepcopy(context_optimization)
    sanitized["approval_workflow_id"] = None
    approval_workflow_id = config.get("approval_workflow_id")
    if approval_workflow_id is not None and str(approval_workflow_id).strip():
        sanitized["approval_workflow_id"] = str(approval_workflow_id).strip()
    sanitized["native_tool_approvals"] = None
    native_tool_approvals = config.get("native_tool_approvals")
    if isinstance(native_tool_approvals, str):
        normalized_value = native_tool_approvals.strip().lower()
        if normalized_value in (
            NATIVE_TOOL_APPROVALS_ENFORCE,
            NATIVE_TOOL_APPROVALS_OFF,
        ):
            sanitized["native_tool_approvals"] = normalized_value
    sanitized["claude_code_prompts"] = claude_code_prompts_value(
        config.get("claude_code_prompts")
    )
    return sanitized


def build_subject_context_from_api_key(api_key: Any) -> dict[str, Optional[str]]:
    context_data = (
        api_key.context_data if isinstance(api_key.context_data, dict) else {}
    )
    runtime_principal = (
        context_data.get("runtime_principal")
        if isinstance(context_data.get("runtime_principal"), dict)
        else {}
    )
    return {
        "api_key_id": str(api_key.id) if getattr(api_key, "id", None) else None,
        "managed_agent_id": (
            str(context_data.get("managed_agent_id"))
            if context_data.get("managed_agent_id")
            else None
        ),
        "runtime_session_id": (
            str(context_data.get("runtime_session_id"))
            if context_data.get("runtime_session_id")
            else None
        ),
        # Only execution-scoped flow tokens carry a flow id; it selects the
        # per-flow governance override for that execution's traffic.
        "flow_id": (
            str(context_data.get("flow_id"))
            if context_data.get("flow_execution_id") and context_data.get("flow_id")
            else None
        ),
        "runtime_principal_type": runtime_principal.get("type"),
        "runtime_principal_id": runtime_principal.get("id"),
        "runtime_principal_name": runtime_principal.get("name"),
    }


def oauth_subject(context: Any) -> dict[str, str]:
    """Carry the authenticated member and OAuth pair into auxiliary checks."""
    user_id = getattr(context, "user_id", None)
    member = {"user_id": str(user_id)} if user_id else {}
    if getattr(context, "runtime_principal_type", None) != "mcp_oauth":
        return member
    registration = getattr(context, "oauth_client_id", None)
    if not registration or not user_id:
        return member
    return {
        "runtime_principal_type": "mcp_oauth",
        "runtime_principal_id": registration,
        **member,
    }


def subject_scope_chain(
    subject_context: dict[str, Optional[str]],
) -> list[tuple[str, str]]:
    """Return governance scopes, most specific first.

    A signed-in MCP client is scoped by membership and OAuth registration.
    Other callers use gateway subject, API key, flow and managed agent, in
    that order. Every scope must permit a model. Callers resolve account
    defaults for native tool approvals and approval workflows separately.
    """
    scopes: list[tuple[str, str]] = []
    is_oauth = subject_context.get("runtime_principal_type") == "mcp_oauth"
    if is_oauth and not subject_context.get("api_key_id"):
        member = subject_context.get("user_id")
        registration = subject_context.get("runtime_principal_id")
        if member and registration:
            scopes.append((SUBJECT_TYPE_MCP_CLIENTS, f"{member}:{registration}"))
    gateway_subject_id = subject_context.get("gateway_subject_id")
    if gateway_subject_id:
        scopes.append((SUBJECT_TYPE_GATEWAY_SUBJECTS, str(gateway_subject_id)))
    api_key_id = subject_context.get("api_key_id")
    flow_id = subject_context.get("flow_id")
    managed_agent_id = subject_context.get("managed_agent_id")
    if api_key_id:
        scopes.append((SUBJECT_TYPE_API_KEYS, api_key_id))
    if flow_id:
        scopes.append((SUBJECT_TYPE_FLOWS, str(flow_id)))
    if managed_agent_id:
        scopes.append((SUBJECT_TYPE_MANAGED_AGENTS, managed_agent_id))
    if member_id := subject_context.get("user_id"):
        scopes.append((SUBJECT_TYPE_MEMBERS, str(member_id)))
    return scopes


def get_scoped_tool_rules(
    meta_data: Optional[dict[str, Any]],
    *,
    tool_name: str,
    subject_context: dict[str, Optional[str]],
    preview_first: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Resolve the live caller chain, optionally replacing just its first scope.

    An empty preview removes the last restriction for the selected caller.
    Remaining scopes, including the agent owner or signed-in member, still apply.
    """
    matched_rules: list[dict[str, Any]] = []
    replaced = False
    for subject_type, subject_id in subject_scope_chain(subject_context):
        # Legacy overrides replace less specific machine rules. A member
        # restriction still applies on a miss before the legacy default.
        if replaced and subject_type != SUBJECT_TYPE_MEMBERS:
            continue
        if preview_first is not None:
            rules = preview_first
            preview_first = None
        else:
            # Only this tool's rules are copied below, never the whole scope.
            store = normalize_subject_governance_store(meta_data)
            config = store[subject_type].get(str(subject_id))
            if not isinstance(config, dict):
                continue
            tool_rules = config.get("tool_rules")
            if not isinstance(tool_rules, dict):
                continue
            rules = tool_rules.get(tool_name)
        if isinstance(rules, list):
            copied = [rule for rule in deepcopy(rules) if isinstance(rule, dict)]
            wanted_source = subject_context.get("tool_source")
            if wanted_source:
                copied = [
                    rule
                    for rule in copied
                    if rule.get("source") in (None, "", wanted_source)
                ]
            matched_rules.extend(copied)
            replaced = any(not rule.get("inherit_on_miss") for rule in copied)
    return matched_rules


def has_scoped_tool_rules(meta_data: Optional[dict[str, Any]]) -> bool:
    """Whether any agent, flow, key or member has tool rules of its own."""
    store = normalize_subject_governance_store(meta_data)
    return any(
        isinstance(config, dict)
        and isinstance(config.get("tool_rules"), dict)
        and any(config["tool_rules"].values())
        for subject_type in SUBJECT_TYPES
        for config in store[subject_type].values()
    )


def get_scoped_model_governance(
    meta_data: Optional[dict[str, Any]],
    *,
    subject_context: dict[str, Optional[str]],
) -> list[dict[str, Any]]:
    configs: list[dict[str, Any]] = []
    for subject_type, subject_id in subject_scope_chain(subject_context):
        config = get_subject_governance(
            meta_data, subject_type=subject_type, subject_id=subject_id
        )
        if config:
            configs.append(config)
    return configs


def _tool_enabled_override_names(tool_name: str) -> tuple[str, ...]:
    """Tool name plus its ``TOOL_NAME_ALIASES`` counterpart, when one exists.

    ``search`` and ``search_issues`` are one capability. An override stored
    under either name has to apply to a call under the other.
    """
    alias = TOOL_NAME_ALIASES.get(tool_name)
    if isinstance(alias, str) and alias and alias != tool_name:
        return (tool_name, alias)
    return (tool_name,)


def tool_enabled_check(
    meta_data: Optional[dict[str, Any]],
    *,
    subject_context: dict[str, Optional[str]],
) -> Callable[[str], bool]:
    """Resolve a subject's overrides once, to decide many tools.

    The returned check applies the rules of ``is_tool_enabled_for_subject``.

    Args:
        meta_data: Account governance metadata.
        subject_context: Identifiers of the calling subject.

    Returns:
        A function from tool name to whether the subject may use it.
    """
    chain = []
    for subject_type, subject_id in subject_scope_chain(subject_context):
        overrides = get_subject_governance(
            meta_data, subject_type=subject_type, subject_id=subject_id
        ).get("tool_enabled_overrides")
        if isinstance(overrides, dict) and overrides:
            chain.append(overrides)

    def enabled(tool_name: str) -> bool:
        if not chain:
            return True
        names = _tool_enabled_override_names(tool_name)
        for overrides in chain:
            decisions = [
                overrides[name]
                for name in names
                if isinstance(overrides.get(name), bool)
            ]
            if decisions:
                return False not in decisions
        return True

    return enabled


def is_tool_enabled_for_subject(
    meta_data: Optional[dict[str, Any]],
    *,
    tool_name: str,
    subject_context: dict[str, Optional[str]],
) -> bool:
    """Check if a tool is explicitly enabled or disabled for a subject.

    Walks the scope chain (most specific to least specific).
    Returns False if an explicit override disabled the tool.
    Returns True if an explicit override enabled the tool, or if no override exists.

    A deprecated alias and its canonical name share one decision: an override
    under either name applies to both. When the same scope sets both and they
    disagree, disable wins, so ``{"search": false}`` still blocks
    ``search_issues``.
    """
    return tool_enabled_check(meta_data, subject_context=subject_context)(tool_name)
