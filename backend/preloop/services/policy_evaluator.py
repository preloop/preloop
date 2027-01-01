"""Policy evaluation service for tool access control.

This module provides the logic for determining what action to take when a tool
is executed, based on tool access rules. It supports allow/deny/require_approval
actions with priority-based rule evaluation.
"""

from dataclasses import asdict
import asyncio
import contextvars
import functools
import logging
import math
import operator as operator_module
import re
import uuid
from typing import Any, Callable, Dict, Optional

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_approval_workflow,
    crud_tool_access_rule,
    crud_tool_configuration,
)
from preloop.models.crud.account import get_meta_data_async
from preloop.models.crud.approval_workflow import (
    get_default_approval_workflow_async,
)
from preloop.models.crud.tool_access_rule import get_multi_by_config_async
from preloop.models.crud.tool_configuration import (
    get_tool_config_for_route,
    get_tool_config_for_route_async,
    get_tool_config_by_id_async,
    get_tool_config_by_tool_name_async,
)
from preloop.models.db.session import (
    in_permission_check_db_scope,
    permission_check_db_scope,
    permission_pool_is_reserved,
)
from preloop.services import member_asks
from preloop.services.approval_rule_context import (
    SOURCE_RULE_EVALUATION_ERROR,
    SOURCE_SUBJECT_SCOPED_RULE,
    SOURCE_TOOL_ACCESS_RULE,
    SOURCE_TOOL_DEFAULT_WORKFLOW,
    build_rule_context,
)
from preloop.services.code_call_profiles import (
    InspectionProfile,
    inspection_root,
    empty_inspection,
    inspection_input,
    route_profile,
    inspect_arguments,
)
from preloop.services.db_executor import submit_off_loop
from preloop.services.policy_reads import PolicyReads, read_once
from preloop.services.audit.async_writer import outbox_enabled
from preloop.services.subject_governance import (
    get_scoped_tool_rules,
    is_tool_enabled_for_subject,
)
from preloop.tools.builtin_defs import TOOL_NAME_ALIASES
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# Cap on ``.matches()`` patterns in the simple evaluator. Python ``re`` has
# no timeout; this bound and the compiled-pattern LRU cache are the ReDoS
# mitigation (they limit compile cost and reuse compiled objects, they do
# not bound match time on a hostile pattern that still fits the cap).
SIMPLE_MATCHES_PATTERN_MAX_LEN = 512


def _parse_simple_matches_call(expression: str) -> Optional[tuple[str, str]]:
    """Parse ``field.matches("pattern")`` without nested backtracking.

    Two linear alternatives (double-quoted, then single-quoted) replace a
    backreference-plus-negative-lookahead matcher. A long run of ``\\\\a``
    must stay O(n), not exponential.
    """
    for quote in ('"', "'"):
        pattern = (
            rf"^(\w+(?:\.\w+)*)\.matches\s*\(\s*{quote}"
            rf"((?:[^{quote}\\]|\\.)*){quote}\s*\)$"
        )
        match = re.match(pattern, expression)
        if match:
            return match.group(1), match.group(2)
    return None


@functools.lru_cache(maxsize=128)
def _compile_simple_matches_pattern(pattern: str) -> re.Pattern[str]:
    """Compile a simple-evaluator ``matches()`` pattern (LRU-cached)."""
    return re.compile(pattern)


_SIMPLE_MATCHES_ESCAPES = frozenset({"\\", '"', "'"})


def _decode_simple_matches_literal(text: str) -> str:
    """Decode ``\\\\``, ``\\\"``, and ``\\\\'`` in a ``matches()`` literal.

    CEL decodes those sequences in a quoted argument. The stored text must
    mean the same in simple mode, so ``\\\\.github`` becomes ``\\.github``.
    Other CEL escapes (``\\uXXXX``, ``\\xHH``, octal) are left unchanged
    here; author those patterns in CEL mode if they need that decoding.
    """
    decoded: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if (
            char == "\\"
            and index + 1 < length
            and text[index + 1] in _SIMPLE_MATCHES_ESCAPES
        ):
            decoded.append(text[index + 1])
            index += 2
            continue
        decoded.append(char)
        index += 1
    return "".join(decoded)


def _simple_matches(value: Any, pattern: str) -> bool:
    """Return whether ``pattern`` occurs in ``value`` via ``re.search``.

    Missing or non-string fields are a non-match. Patterns longer than
    :data:`SIMPLE_MATCHES_PATTERN_MAX_LEN` raise ValueError.
    """
    if not isinstance(value, str):
        return False
    if len(pattern) > SIMPLE_MATCHES_PATTERN_MAX_LEN:
        raise ValueError(
            f"matches() pattern exceeds {SIMPLE_MATCHES_PATTERN_MAX_LEN} characters"
        )
    try:
        compiled = _compile_simple_matches_pattern(pattern)
    except re.error as exc:
        raise ValueError(f"Invalid matches() pattern: {exc}") from exc
    return compiled.search(value) is not None


# Bound per evaluation and captured before deferred audit writes leave the call.
_inspected_code: contextvars.ContextVar[
    tuple[InspectionProfile, dict | None] | None
] = contextvars.ContextVar("policy_inspected_code", default=None)


def _install_code_bindings(
    context: dict,
    extra: dict | None,
    profile: InspectionProfile | None,
    binding: dict | None,
) -> None:
    """Reserve the inspection roots for a reading of this route's actual arguments."""
    bindings = dict(extra or {})
    bindings.pop("code", None)
    bindings.pop("sql", None)
    if profile is not None:
        _inspected_code.set((profile, binding))
        if binding is not None:
            bindings[inspection_root(profile)] = binding
    if bindings:
        context[EXTRA_BINDINGS_KEY] = bindings


@functools.lru_cache(maxsize=512)
def references_code(
    expression: str, *, members_only: bool = False, name: str = "code"
) -> bool:
    """Recognize the CEL root without mistaking args.code or a literal for it."""
    if name not in expression:
        return False
    import celpy

    try:
        tree = celpy.Environment().compile(expression)
    except celpy.CELParseError:
        return False
    # CEL comprehension variables are local to the macro's predicate.
    # An existing args.items.exists(code, ...) rule has no detector dependency.
    stack = [(tree, False)]
    while stack:
        node, shadowed = stack.pop()
        root = node
        if members_only:
            # A bare field comparison in the legacy simple grammar reads args.code.
            # Only a member of the inspection object selects the new grammar.
            if node.data in {"member_dot", "member_index"}:
                root = node.children[0]
                while root.data in {"member", "primary"}:
                    root = root.children[0]
        if (
            root.data in {"dot_ident", "ident"}
            and (not members_only or root is not node)
            and root.children == [name]
            and (not shadowed or root.data == "dot_ident")
        ):
            return True
        if node.data == "member_dot_arg" and len(node.children) == 3:
            receiver, method, args = node.children
            if (
                method in {"all", "exists", "exists_one", "filter", "map"}
                and args.children
            ):
                variable = args.children[0]
                while len(variable.children) == 1 and hasattr(
                    variable.children[0], "data"
                ):
                    variable = variable.children[0]
                if variable.data == "ident" and variable.children == [name]:
                    stack.append((receiver, shadowed))
                    stack.extend((child, True) for child in args.children[1:])
                    continue
        stack.extend(
            (child, shadowed) for child in node.children if hasattr(child, "data")
        )
    return False


class PolicyDecision(tuple):
    """A policy outcome that is still the historical 3-tuple.

    Every caller unpacks ``action, approval_workflow_id, rule_description``,
    and several tests patch the evaluator with a plain tuple, so widening the
    return type would break them silently. This subclasses ``tuple`` with
    exactly those three items and hangs the new ``rule_context`` off the side:
    old unpacking keeps working unchanged, new callers read the attribute.

    Read ``rule_context`` with ``getattr(decision, "rule_context", None)``:
    a mocked evaluator returns a bare tuple, and a missing attribute must
    degrade to "no rule context recorded" rather than raise on the approval
    path.

    Attributes:
        rule_context: JSON-serialisable snapshot of the rule that produced a
            ``require_approval`` decision, or None when nothing gated the call
            (allow/deny) or no rule identity exists.
        matched: Whether a rule or an existing explicit gate decided this call.
        read_only: A matching inspection rule verified a read for these arguments.
        source: Why this decision was produced (``rule``, ``scoped_rule``,
            ``unknown_tools_default``, ``no_configuration``, ...). Set
            whenever a rule wins, including allow and deny, so callers do
            not have to read ``rule_context``.
        stored_source: For a scoped rule, the rule dict's own ``source``
            field (``agent``, ``mcp``, ...), or None when absent.
        matched_expression: Condition of the rule that decided, None when it
            covers every call or no rule decided.
    """

    source: str
    rule_context: dict[str, Any] | None

    # No __slots__: CPython rejects a nonempty __slots__ on a tuple subclass,
    # so rule_context lives in the instance dict.

    def __new__(
        cls,
        action: str,
        approval_workflow_id: Optional[Any],
        rule_description: Optional[str],
        rule_context: Optional[Dict[str, Any]] = None,
        *,
        source: Optional[str] = None,
        matched: bool = True,
        stored_source: Optional[str] = None,
        matched_expression: str | None = None,
    ) -> "PolicyDecision":
        """Build the 3-tuple and attach the rule context."""
        decision = super().__new__(
            cls, (action, approval_workflow_id, rule_description)
        )
        if rule_context is not None and (inspected := _inspected_code.get()):
            rule_context = {
                **rule_context,
                f"{inspection_root(inspected[0])}_profile": asdict(inspected[0])
                if inspected[1] is not None
                else None,
            }
        decision.rule_context = rule_context
        if source is None and isinstance(rule_context, dict):
            raw_source = rule_context.get("source")
            source = raw_source if isinstance(raw_source, str) else None
        decision.source = {
            SOURCE_TOOL_ACCESS_RULE: "rule",
            SOURCE_SUBJECT_SCOPED_RULE: "scoped_rule",
        }.get(source, source) or ("rule" if matched else "no_configuration")
        # Only the reserved inspection binding can attest to an argument-level
        # read. A description, tool name or generic allow is insufficient.
        inspected = _inspected_code.get()
        decision.read_only = bool(
            action == "allow"
            and matched_expression
            and inspected
            and inspected[1]
            and inspected[1].get("read_only") is True
            and references_code(matched_expression, name=inspection_root(inspected[0]))
        )
        decision.matched = matched
        decision.matched_expression = matched_expression
        decision.stored_source = stored_source
        decision.scoped_rule_id = None
        decision.scoped_expression = None
        return decision

    @property
    def audit_source(self) -> str:
        """Describe unmatched decisions without claiming a tool has no rules."""
        return {
            "unknown_tools_default": "No access rule matched; applied the account default",
            "no_configuration": "No access rule matched",
        }.get(self.source, self.source)

    @property
    def action(self) -> str:
        """'allow', 'deny', or 'require_approval'."""
        return self[0]

    @property
    def approval_workflow_id(self) -> Optional[Any]:
        """Workflow to raise the approval against, when gating."""
        return self[1]

    @property
    def rule_description(self) -> Optional[str]:
        """Human-readable description of what decided this."""
        return self[2]


def _also_matched_rule_ids(
    rules: list[Any],
    *,
    start_index: int,
    tool_args: Dict[str, Any],
    context: Dict[str, Any],
) -> list[str]:
    """Ids of lower-priority rules that would also have matched.

    Informational only: the winning rule already decided. Reviewers use this
    to spot overlapping rules they did not intend. Errors are swallowed
    because a broken lower-priority rule must not affect a decision that has
    already been made by a higher-priority one.

    Args:
        rules: The full priority-ordered rule list.
        start_index: Index just past the winning rule.
        tool_args: Arguments the call was made with.
        context: Evaluation context.

    Returns:
        Rule ids as strings, in priority order. Empty when none also matched.
    """
    also: list[str] = []
    for rule in rules[start_index:]:
        try:
            is_enabled = (
                rule.get("is_enabled", True)
                if isinstance(rule, dict)
                else getattr(rule, "is_enabled", True)
            )
            expression = (
                rule.get("condition_expression")
                if isinstance(rule, dict)
                else rule.condition_expression
            )
            condition_type = (
                rule.get("condition_type", "simple")
                if isinstance(rule, dict)
                else rule.condition_type
            )
            rule_id = rule.get("id") if isinstance(rule, dict) else rule.id
            if not is_enabled:
                continue
            if _evaluate_rule_condition(
                expression=expression,
                action=rule.get("action") if isinstance(rule, dict) else rule.action,
                condition_type=condition_type,
                tool_args=tool_args,
                context=context,
            ):
                also.append(str(rule_id))
        except Exception:  # pragma: no cover - best effort annotation only
            continue
    return also


def _matched_rule_context(
    rule: Any,
    *,
    rules: list[Any],
    index: int,
    tool_config: Any,
    tool_args: Dict[str, Any],
    context: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Snapshot of the rule that gated a call, or None when it did not gate.

    Shared by the sync and async evaluators so the two cannot drift into
    recording different things about the same rule. Only ``require_approval``
    produces a snapshot: allow and deny create no approval to attach one to.

    Args:
        rule: The winning rule.
        rules: The full priority-ordered rule list.
        index: Index of the winning rule within ``rules``.
        tool_config: The tool configuration the rules belong to.
        tool_args: Arguments the call was made with.
        context: Evaluation context.

    Returns:
        The snapshot dict, or None when the action is not require_approval.
    """
    if rule.action != "require_approval":
        return None
    return build_rule_context(
        source=SOURCE_TOOL_ACCESS_RULE,
        decision=rule.action,
        rule_id=rule.id,
        rule_name=rule.description,
        expression=rule.condition_expression,
        expression_type=rule.condition_type,
        priority=rule.priority,
        tool_configuration_id=tool_config.id,
        also_matched_rule_ids=_also_matched_rule_ids(
            rules,
            start_index=index + 1,
            tool_args=tool_args,
            context=context,
        ),
    )


#: Server and agent for the policy-decision row currently being written.
#: ``evaluate_policy`` / ``evaluate_policy_async`` set this so every log on
#: that call, including ones buried in helpers, stores arguments under the
#: same scope the operator named. A reference-only rule scoped only by
#: servers or only by agents never matches a scope that drops those fields,
#: and the raw arguments would be sealed into the chain.
_policy_storage_scope: contextvars.ContextVar[tuple[Optional[str], Optional[str]]] = (
    contextvars.ContextVar("policy_storage_scope", default=(None, None))
)


def _storage_scope_identity(
    subject_context: Optional[Dict[str, Any]], server_name: Optional[str]
) -> tuple[Optional[str], Optional[str]]:
    """``(server_name, managed_agent_id)`` for one evaluation."""
    agent = (subject_context or {}).get("managed_agent_id")
    return (
        str(server_name) if server_name else None,
        str(agent) if agent else None,
    )


# Shared rule evaluation is synchronous even in the async evaluator. Collect
# writes locally, then flush them through AsyncSession.run_sync before returning.
# ContextVars isolate concurrent evaluations; no Session crosses a worker thread.
_policy_audit_writes: contextvars.ContextVar[
    Optional[list[Callable[[Session], None]]]
] = contextvars.ContextVar("policy_audit_writes", default=None)


def _flush_policy_audit(db: Session, writes: list[Callable[[Session], None]]) -> None:
    for write in writes:
        write(db)


def _get_audit_service():
    """Resolve the core audit singleton lazily to avoid circular imports."""
    from preloop.services.audit import get_audit_service

    return get_audit_service()


def _get_db_factory():
    """Get a database session factory for async audit logging."""
    try:
        from preloop.models.db.session import get_session_factory

        def _create_session():
            """Create a session that the caller is responsible for closing."""
            factory = get_session_factory()
            return factory()

        return _create_session
    except ImportError:
        return None


_record_policy_denials: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "record_policy_denials", default=True
)


def _log_policy_decision_async(
    account_id: uuid.UUID,
    tool_name: str,
    action: str,
    rule_description: Optional[str] = None,
    condition_matched: Optional[str] = None,
    tool_args: Optional[Dict[str, Any]] = None,
    user_id: Optional[uuid.UUID] = None,
    execution_id: Optional[uuid.UUID] = None,
    correlation_id: Optional[str] = None,
    extra_details: Optional[Dict[str, Any]] = None,
    server_name: Optional[str] = None,
    managed_agent_id: Optional[str] = None,
    db: Optional[Session] = None,
) -> None:
    """Admit a decision in the owning transaction when durable audit is enabled.

    Shared evaluators collect writes until their sync or async session can
    flush them. Explicit ``db`` callers flush immediately without committing.
    Other callers retain the bounded asynchronous fallback.

    Args:
        account_id: Account ID
        tool_name: Name of the tool being evaluated
        action: Policy decision ('allow', 'deny', 'require_approval')
        rule_description: Description of the rule that matched
        condition_matched: The condition expression that matched
        tool_args: Tool arguments that were evaluated
        user_id: User ID (if available)
        execution_id: Flow execution ID (if applicable)
        correlation_id: Correlation ID for grouping related audit events
    """
    from preloop.services.mcp_code_gateway import read_only_call

    # Policy evaluation needs the actual arguments. Its asynchronous audit
    # writers and denial webhooks must never copy intermediate script data.
    code_child = read_only_call.get() is not None
    if code_child:
        tool_args = {"arguments_withheld": True}
        if rule_description and rule_description.startswith("Rule evaluation error:"):
            rule_description = "Rule evaluation error (failing closed)"
    # Outbound webhooks share this chokepoint so every deny path reaches
    # subscribers, including the ones that reach it through
    # model_content_policy. Emitted before the audit branch below, which
    # must not affect policy.denied delivery when audit collection fails.
    if action == "deny":
        # Do not enqueue on this thread: enqueue_event_detached opens a
        # session and runs select + count + insert + commit, which would
        # stall the deny path (and the event loop on the async evaluator).
        emit_kwargs = {
            "account_id": account_id,
            "tool_name": tool_name,
            "rule_description": rule_description,
            "condition_matched": condition_matched,
            "execution_id": execution_id,
            "user_id": user_id,
            "correlation_id": correlation_id,
            "extra_details": dict(extra_details) if extra_details else None,
        }

        def _emit_policy_denied() -> None:
            try:
                from preloop.services.event_webhooks.emitters import (
                    emit_policy_denied,
                )

                emit_policy_denied(**emit_kwargs)
            except Exception as exc:  # noqa: BLE001 - denial must still return
                logger.debug("Failed to emit policy.denied webhook: %s", exc)

        submit_off_loop(_emit_policy_denied)

    if action == "deny" and not _record_policy_denials.get():
        # Native permission checks record their final refusal in a minute
        # counter, including auth and approval refusals outside this evaluator.
        return

    try:
        audit_service = _get_audit_service()
        if not audit_service:
            return

        from preloop.services.sensitive_data.storage import (
            StorageScope,
            apply_storage_redaction,
            has_cached_config,
        )

        inspected = None if code_child else _inspected_code.get()
        bound_server, bound_agent = _policy_storage_scope.get()
        scope = StorageScope(
            target="tool.args",
            tool_name=tool_name,
            server_name=server_name if server_name is not None else bound_server,
            managed_agent_id=(
                str(managed_agent_id) if managed_agent_id else bound_agent
            ),
        )

        def _write(
            args: Optional[Dict[str, Any]], session: Optional[Session] = None
        ) -> None:
            # Stored copy of the arguments: the account's redact rules apply
            # before the row is written and sealed into the chain (#1123).
            config = None
            if args:
                if session is not None:
                    from preloop.services.sensitive_data.policy_store import (
                        load_sensitive_data_config,
                    )

                    config = load_sensitive_data_config(session, account_id)
                    if config is not None:
                        args = apply_storage_redaction(
                            account_id, args, scope=scope, config=config
                        )
                else:
                    args = apply_storage_redaction(account_id, args, scope=scope)
            details = extra_details
            if scope.server_name == "preloop-mcp":
                details = {**(details or {}), "tool_source": "builtin"}
            elif scope.server_name:
                details = {**(details or {}), "server_name": scope.server_name}
            if inspected:
                from preloop.services.code_call_profiles import visible_inspection

                root = inspection_root(inspected[0])
                summary = visible_inspection(
                    inspected[1] or empty_inspection(root),
                    tool_args,
                    args,
                    inspected[0],
                )
                # A path assembled from constants can contain a sensitive value
                # even when no individual source literal triggered redaction.
                if summary is not None and (session is None or config is not None):
                    redacted = apply_storage_redaction(
                        account_id, summary, scope=scope, config=config
                    )
                    if redacted != summary:
                        summary = None
                if summary is not None:
                    details = {**(details or {}), f"{root}_inspection": summary}
            fields = dict(
                account_id=account_id,
                tool_name=tool_name,
                action=action,
                rule_description=rule_description,
                condition_matched=condition_matched,
                tool_args=args,
                user_id=user_id,
                execution_id=execution_id,
                correlation_id=correlation_id,
                extra_details=details,
            )

            if session is not None:
                audit_service.enqueue_in_transaction(
                    session, "log_policy_decision", priority=True, **fields
                )
            else:
                audit_service.log_policy_decision_async(
                    db_factory=_get_db_factory(), **fields
                )

        writes = _policy_audit_writes.get()
        if outbox_enabled() and db is not None:
            _write(tool_args, db)
        elif outbox_enabled() and writes is not None:
            writes.append(lambda session: _write(tool_args, session))
        elif not tool_args or has_cached_config(account_id):
            _write(tool_args)
        else:
            # A cache miss reads the policy; this can run on the async
            # evaluator's loop, so move the read and the write off it.
            submit_off_loop(lambda: _write(tool_args))
    except Exception as e:
        if db is not None and outbox_enabled():
            raise
        logger.debug("Failed to log policy decision to audit: %s", type(e).__name__)


#: A tool configuration pins a workflow and has no access rules. Native
#: permission checks do not apply that result.
NOT_APPLIED_LEGACY_TOOL_APPROVAL = "legacy_tool_approval_not_applied_to_native_checks"


def _scoped_rule_stored_source(rule: Any) -> Optional[str]:
    """Return a subject-scoped rule's stored ``source``, if it has one."""
    if not isinstance(rule, dict):
        return None
    raw_source = rule.get("source")
    if isinstance(raw_source, str) and raw_source:
        return raw_source
    return None


def _native_check_audit_fields(
    *,
    action: str,
    native_check_tool_source: Optional[str],
    not_applied_reason: Optional[str],
    extra_details: Optional[Dict[str, Any]],
) -> tuple[str, Optional[Dict[str, Any]]]:
    """Action and details to store for one policy evaluation.

    Native permission checks do not apply every require-approval result
    they evaluate. When ``not_applied_reason`` is set, the row's action is
    the allow that takes effect, and the evaluated result stays in
    details. Every other caller, and every honoured decision, is stored
    exactly as evaluated: ``extra_details`` is returned unchanged.

    Args:
        action: Evaluated policy action.
        native_check_tool_source: ``agent`` or ``mcp`` when this check will
            allow an unapplied require-approval result, otherwise None.
        not_applied_reason: Why a require-approval result is not applied,
            or None when the evaluated action takes effect.
        extra_details: Details the evaluator would otherwise store.

    Returns:
        The action and details to pass to the audit log.
    """
    if (
        not native_check_tool_source
        or action != "require_approval"
        or not not_applied_reason
    ):
        return action, extra_details
    details = dict(extra_details or {})
    details["evaluated_decision"] = "require_approval"
    details["not_applied_reason"] = not_applied_reason
    return "allow", details


def _approval_action(action: str, behavior: Any, context: dict[str, Any]) -> str:
    """Refuse an attended-only approval before creating a request for a run."""
    if (
        action == "require_approval"
        and behavior == "attended_only"
        and (
            context.get("execution_id")
            or context.get("flow_id")
            or context.get("unattended") is True
            or context.get("runtime_principal_type") in ("flow_execution", "flow")
        )
    ):
        return "deny"
    return action


def _evaluate_rule_candidates(
    *,
    rules: list[Any],
    tool_name: str,
    tool_args: Dict[str, Any],
    context: Dict[str, Any],
    account_id: uuid.UUID,
    user_id: Optional[uuid.UUID],
    execution_id: Optional[uuid.UUID],
    correlation_id: Optional[str] = None,
    extra_details: Optional[Dict[str, Any]] = None,
    default_approval_workflow_id: Optional[Any] = None,
    defer_scoped_audit: bool = False,
    record: bool = True,
    trace: Optional[list[dict[str, Any]]] = None,
) -> Optional[PolicyDecision]:
    for index, rule in enumerate(rules):
        is_enabled = (
            rule.get("is_enabled", True) if isinstance(rule, dict) else rule.is_enabled
        )
        if not is_enabled:
            continue
        condition_expression = (
            rule.get("condition_expression")
            if isinstance(rule, dict)
            else rule.condition_expression
        )
        condition_type = (
            rule.get("condition_type", "simple")
            if isinstance(rule, dict)
            else rule.condition_type
        )
        action = rule.get("action") if isinstance(rule, dict) else rule.action
        approval_workflow_id = (
            rule.get("approval_workflow_id")
            if isinstance(rule, dict)
            else rule.approval_workflow_id
        ) or default_approval_workflow_id
        description = (
            rule.get("description") if isinstance(rule, dict) else rule.description
        )
        behavior = (
            rule.get("approval_behavior")
            if isinstance(rule, dict)
            else getattr(rule, "approval_behavior", None)
        )
        try:
            matches = _evaluate_rule_condition(
                action=action,
                expression=condition_expression,
                condition_type=str(condition_type or "simple"),
                tool_args=tool_args,
                context=context,
                quiet=not record,
            )
            action = _approval_action(str(action), behavior, context)
            if action != "require_approval":
                approval_workflow_id = None
            if trace is not None:
                trace.append(
                    {
                        "id": (
                            rule.get("id", str(index + 1))
                            if isinstance(rule, dict)
                            else str(rule.id)
                        ),
                        "expression": condition_expression,
                        "condition_type": condition_type,
                        "action": action,
                        "workflow_id": approval_workflow_id,
                        "matched": bool(matches),
                        "error": None,
                    }
                )
            if not matches:
                continue
            rule_desc = (
                description or condition_expression or f"Scoped rule {index + 1}"
            )
            stored_source = _scoped_rule_stored_source(rule)
            if record and not (defer_scoped_audit and action != "deny"):
                _log_policy_decision_async(
                    account_id=account_id,
                    tool_name=tool_name,
                    action=action,
                    rule_description=rule_desc,
                    condition_matched=condition_expression,
                    tool_args=tool_args,
                    user_id=user_id,
                    execution_id=execution_id,
                    correlation_id=correlation_id,
                    extra_details={
                        **(extra_details or {}),
                        "rule_id": str(
                            rule.get("id")
                            if isinstance(rule, dict)
                            else getattr(rule, "id", "")
                        ),
                    },
                )
            rule_context = None
            if action == "require_approval":
                rule_context = build_rule_context(
                    source=SOURCE_SUBJECT_SCOPED_RULE,
                    decision=action,
                    rule_id=(
                        rule.get("id")
                        if isinstance(rule, dict)
                        else getattr(rule, "id", None)
                    ),
                    rule_name=description,
                    expression=condition_expression,
                    expression_type=str(condition_type or "simple"),
                    priority=(
                        rule.get("priority")
                        if isinstance(rule, dict)
                        else getattr(rule, "priority", None)
                    ),
                )
            if rule_context is not None and behavior == "every_call":
                rule_context["approval_behavior"] = behavior
            decision = PolicyDecision(
                action,
                approval_workflow_id,
                rule_desc,
                rule_context,
                source=SOURCE_SUBJECT_SCOPED_RULE,
                matched_expression=condition_expression,
                stored_source=stored_source,
            )
            decision.scoped_rule_id = str(
                rule.get("id") if isinstance(rule, dict) else rule.id
            )
            decision.scoped_expression = condition_expression
            if not record:
                decision.also_matched_rule_ids = _also_matched_rule_ids(
                    rules,
                    start_index=index + 1,
                    tool_args=tool_args,
                    context=context,
                )
            return decision
        except Exception as e:
            action = _approval_action("require_approval", behavior, context)
            if trace is not None:
                trace.append(
                    {
                        "id": (
                            rule.get("id", str(index + 1))
                            if isinstance(rule, dict)
                            else str(rule.id)
                        ),
                        "expression": condition_expression,
                        "condition_type": condition_type,
                        "action": action,
                        "rule_action": str(
                            rule.get("action")
                            if isinstance(rule, dict)
                            else rule.action
                        ),
                        "workflow_id": approval_workflow_id,
                        "matched": False,
                        "error": str(e),
                    }
                )
            error_desc = (
                "Rule evaluation error: private arguments withheld (failing closed)"
                if "_condition_arguments" in context
                else "Rule evaluation error: "
                f"{getattr(e, 'reason', e)} (failing closed)"
            )
            if record and not (defer_scoped_audit and action != "deny"):
                _log_policy_decision_async(
                    account_id=account_id,
                    tool_name=tool_name,
                    action=action,
                    rule_description=error_desc,
                    condition_matched=condition_expression,
                    tool_args=tool_args,
                    user_id=user_id,
                    execution_id=execution_id,
                    correlation_id=correlation_id,
                    extra_details=extra_details,
                )
            if action == "deny":
                return PolicyDecision(
                    "deny", None, error_desc, source=SOURCE_RULE_EVALUATION_ERROR
                )
            error_context = build_rule_context(
                source=SOURCE_RULE_EVALUATION_ERROR,
                decision=action,
                rule_id=rule.get("id")
                if isinstance(rule, dict)
                else getattr(rule, "id", None),
                rule_name=description or None,
                expression=condition_expression,
                expression_type=str(condition_type or "simple"),
                explanation=_unreadable_explanation(e)
                or (
                    "A scoped governance rule could not be evaluated, so "
                    "Preloop failed closed and asked for approval instead "
                    "of deciding on its own."
                ),
            )
            if behavior == "every_call":
                error_context["approval_behavior"] = behavior
            return PolicyDecision(
                action, approval_workflow_id, error_desc, error_context
            )
    return None


def _evaluate_loaded_access_rules(
    *,
    rules: list[Any],
    tool_config: Any,
    tool_name: str,
    tool_args: Dict[str, Any],
    context: Dict[str, Any],
    account_id: uuid.UUID,
    user_id: Optional[uuid.UUID],
    execution_id: Optional[uuid.UUID],
    default_workflow_id_for_account: Optional[Any] = None,
    correlation_id: Optional[str] = None,
    extra_details: Optional[Dict[str, Any]] = None,
    record: bool = True,
    trace: Optional[list[dict[str, Any]]] = None,
    native_check_tool_source: Optional[str] = None,
    scoped_decision: PolicyDecision | None = None,
) -> PolicyDecision:
    """Evaluate already-loaded ToolAccessRule rows.

    Shared by the sync and async evaluators so match order, fail-closed,
    and the legacy no-rules path cannot drift. Callers keep their own I/O.
    """
    # A console page evaluates every tool it lists. Only a call is worth a line.
    note = logger.info if record else logger.debug
    note(
        "Policy evaluation for '%s': found %d access rules, "
        "tool_config.approval_workflow_id=%s",
        tool_name,
        len(rules),
        tool_config.approval_workflow_id,
    )

    def keep_scoped(
        chosen: PolicyDecision, behavior: str | None = None
    ) -> PolicyDecision:
        """Audit the winning scoped decision once, after checking general denials."""
        details = chosen.rule_context or {}
        if behavior == "every_call":
            details["approval_behavior"] = behavior
        if record:
            _log_policy_decision_async(
                account_id=account_id,
                tool_name=tool_name,
                action=chosen.action,
                rule_description=chosen.rule_description,
                condition_matched=details.get("expression") or chosen.scoped_expression,
                tool_args=tool_args,
                user_id=user_id,
                execution_id=execution_id,
                correlation_id=correlation_id,
                extra_details={
                    **(extra_details or {}),
                    "rule_id": details.get("rule_id") or chosen.scoped_rule_id,
                },
            )
        return chosen

    if not rules:
        if scoped_decision is not None:
            return keep_scoped(scoped_decision)
        if tool_config.approval_workflow_id:
            (logger.warning if record else logger.debug)(
                f"LEGACY PATH: tool '{tool_name}' has approval_workflow_id="
                f"{tool_config.approval_workflow_id} but no access rules. "
                f"ALL calls will require approval regardless of arguments. "
                f"Add access rules with conditions to enable conditional approval."
            )
            audit_action, audit_details = _native_check_audit_fields(
                action="require_approval",
                native_check_tool_source=native_check_tool_source,
                not_applied_reason=NOT_APPLIED_LEGACY_TOOL_APPROVAL,
                extra_details=extra_details,
            )
            if record:
                _log_policy_decision_async(
                    account_id=account_id,
                    tool_name=tool_name,
                    action=audit_action,
                    rule_description=(
                        "Tool has approval route configured (legacy mode)"
                    ),
                    tool_args=tool_args,
                    user_id=user_id,
                    execution_id=execution_id,
                    correlation_id=correlation_id,
                    extra_details=audit_details,
                )
            return PolicyDecision(
                "require_approval",
                tool_config.approval_workflow_id,
                "Tool has approval route configured (legacy mode)",
                build_rule_context(
                    source=SOURCE_TOOL_DEFAULT_WORKFLOW,
                    decision="require_approval",
                    rule_name="Tool default policy",
                    tool_configuration_id=tool_config.id,
                ),
            )
        return PolicyDecision("allow", None, "No access rules defined", matched=False)

    from preloop.services.mcp_code_gateway import read_only_call

    # Scripts can encode private intermediate values even in argument names.
    # Quiet evaluations include the preflight before an approval hold.
    arg_keys = sorted(tool_args) if record and read_only_call.get() is None else None
    for index, rule in enumerate(rules):
        behavior = getattr(rule, "approval_behavior", None)
        try:
            logger.debug(
                "Evaluating rule %s (priority=%s, action=%s): condition_type=%s, arg_keys=%s",
                rule.id,
                rule.priority,
                rule.action,
                rule.condition_type,
                arg_keys,
            )
            matches = _evaluate_rule_condition(
                action=rule.action,
                expression=rule.condition_expression,
                condition_type=rule.condition_type,
                tool_args=tool_args,
                context=context,
                quiet=not record,
            )
            action = _approval_action(rule.action, behavior, context)
            if trace is not None:
                trace.append(
                    {
                        "id": str(rule.id),
                        "expression": rule.condition_expression,
                        "condition_type": rule.condition_type,
                        "action": action,
                        "workflow_id": rule.approval_workflow_id
                        or tool_config.approval_workflow_id
                        or default_workflow_id_for_account,
                        "matched": bool(matches),
                        "error": None,
                    }
                )
            note("Rule %s evaluated: matches=%s", rule.id, matches)

            if matches:
                if scoped_decision is not None and action != "deny":
                    # An earlier general Ask or Allow cannot mask a later
                    # matching Deny when granting a caller exception.
                    if scoped_decision.action == "allow":
                        continue
                    return keep_scoped(scoped_decision, behavior)
                note("Rule matched: id=%s action=%s", rule.id, action)

                approval_workflow_id = None
                if action == "require_approval":
                    approval_workflow_id = (
                        rule.approval_workflow_id
                        or tool_config.approval_workflow_id
                        or default_workflow_id_for_account
                    )

                rule_desc = (
                    rule.description or f"Rule matched: {rule.condition_expression}"
                )

                if record:
                    _log_policy_decision_async(
                        account_id=account_id,
                        tool_name=tool_name,
                        action=action,
                        rule_description=rule_desc,
                        condition_matched=rule.condition_expression,
                        tool_args=tool_args,
                        user_id=user_id,
                        execution_id=execution_id,
                        correlation_id=correlation_id,
                        extra_details={
                            **(extra_details or {}),
                            "rule_id": str(rule.id),
                        },
                    )

                rule_context = _matched_rule_context(
                    rule,
                    rules=rules,
                    index=index,
                    tool_config=tool_config,
                    tool_args=tool_args,
                    context=context,
                )

                if action != "require_approval":
                    rule_context = None
                elif rule_context is not None and behavior == "every_call":
                    rule_context["approval_behavior"] = behavior
                decision = PolicyDecision(
                    action,
                    approval_workflow_id,
                    rule_desc,
                    rule_context,
                    source=SOURCE_TOOL_ACCESS_RULE,
                    matched_expression=rule.condition_expression,
                )
                if not record:
                    decision.also_matched_rule_ids = _also_matched_rule_ids(
                        rules,
                        start_index=index + 1,
                        tool_args=tool_args,
                        context=context,
                    )
                return decision

        except Exception as e:
            action = _approval_action("require_approval", behavior, context)
            if trace is not None:
                trace.append(
                    {
                        "id": str(rule.id),
                        "expression": rule.condition_expression,
                        "condition_type": rule.condition_type,
                        "action": action,
                        "rule_action": _approval_action(rule.action, behavior, context),
                        "workflow_id": rule.approval_workflow_id
                        or tool_config.approval_workflow_id
                        or default_workflow_id_for_account,
                        "matched": False,
                        "error": str(e),
                    }
                )
            (logger.error if record else logger.debug)(
                "Rule %s failed with %s. Applying %s.",
                rule.id,
                type(e).__name__,
                action,
            )
            if (
                scoped_decision is not None
                and scoped_decision.action == "require_approval"
                and action != "deny"
            ):
                return keep_scoped(scoped_decision, behavior)
            error_desc = (
                "Rule evaluation error: private arguments withheld (failing closed)"
                if "_condition_arguments" in context
                else "Rule evaluation error: "
                f"{getattr(e, 'reason', e)} (failing closed)"
            )
            if record:
                _log_policy_decision_async(
                    account_id=account_id,
                    tool_name=tool_name,
                    action=action,
                    rule_description=error_desc,
                    condition_matched=rule.condition_expression,
                    tool_args=tool_args,
                    user_id=user_id,
                    execution_id=execution_id,
                    correlation_id=correlation_id,
                    extra_details=extra_details,
                )
            if action == "deny":
                return PolicyDecision(
                    "deny", None, error_desc, source=SOURCE_RULE_EVALUATION_ERROR
                )
            error_context = build_rule_context(
                source=SOURCE_RULE_EVALUATION_ERROR,
                decision=action,
                rule_id=rule.id,
                rule_name=rule.description,
                expression=rule.condition_expression,
                expression_type=rule.condition_type,
                priority=rule.priority,
                explanation=_unreadable_explanation(e),
                tool_configuration_id=tool_config.id,
            )
            if behavior == "every_call":
                error_context["approval_behavior"] = behavior
            return PolicyDecision(
                action,
                rule.approval_workflow_id
                or tool_config.approval_workflow_id
                or default_workflow_id_for_account,
                error_desc,
                error_context,
            )

    if scoped_decision is not None:
        return keep_scoped(scoped_decision)
    return PolicyDecision(
        "allow", None, "No rules matched (default allow)", matched=False
    )


#: Tool sources whose unmatched calls follow the account's unknown-tools
#: default. Copilot Studio tools reach Preloop only through the external
#: runtime provider, so, like MCP tools, a tool no rule names is unknown.
UNKNOWN_TOOLS_DEFAULT_SOURCES = frozenset({"mcp", "copilot_studio"})


def _unmatched_policy_decision(
    *,
    account_meta: dict[str, Any],
    tool_source: Optional[str],
    tool_config: Any,
    decision: PolicyDecision,
    workflow: Any = None,
) -> PolicyDecision:
    """Apply account defaults to MCP and Copilot Studio calls no rule decided."""
    from preloop.services.policy.defaults import (
        POLICY_DEFAULTS_META_KEY,
        parse_defaults,
    )

    if tool_source is None and tool_config is not None:
        tool_source = getattr(tool_config, "tool_source", None)
    if tool_source not in UNKNOWN_TOOLS_DEFAULT_SOURCES:
        return decision
    defaults = parse_defaults(account_meta.get(POLICY_DEFAULTS_META_KEY))
    action = defaults.unknown_tools
    workflow_id = workflow.id if workflow is not None else None
    if action == "require_approval" and workflow_id is None:
        return PolicyDecision(
            "deny",
            None,
            "defaults.default_approval_route is unavailable (failing closed)",
            matched=False,
            source="unknown_tools_default",
        )
    return PolicyDecision(
        action,
        workflow_id if action == "require_approval" else None,
        f"No rule matched; defaults.unknown_tools={action}",
        build_rule_context(source="unknown_tools_default", decision=action)
        if action == "require_approval"
        else None,
        matched=False,
        source="unknown_tools_default",
    )


def _defaults_workflow(
    db: Session, account_id: Any, account_meta: dict[str, Any], *, record: bool = True
) -> Any:
    """Resolve the configured workflow by name in this account only."""
    from preloop.services.policy.defaults import (
        POLICY_DEFAULTS_META_KEY,
        parse_defaults,
    )

    defaults = parse_defaults(account_meta.get(POLICY_DEFAULTS_META_KEY))
    if not defaults.default_approval_workflow:
        return None
    lookup = (
        crud_approval_workflow.get_by_name
        if record
        else crud_approval_workflow.preview_reference
    )
    return lookup(
        db, account_id=str(account_id), name=defaults.default_approval_workflow
    )


def _account_authorizer_denial(
    db: Any,
    *,
    tool_name: str,
    tool_args: Dict[str, Any],
    account_id: Any,
    tool_configuration_id: Optional[Any],
    user_id: Optional[Any],
    execution_id: Optional[Any],
    subject_context: Optional[Dict[str, Any]],
    correlation_id: Optional[str] = None,
    record: bool = True,
) -> Optional[PolicyDecision]:
    """Ask the account authorizer (hook H4) about a tool call.

    Returns a deny decision when the authorizer denies ``tool:call``, else
    None so the existing rule evaluation decides. Deny wins: an allow here
    never overrides a tool rule. With no authorizer registered this returns
    None without doing anything.
    """
    from preloop.plugins.account_hooks import (
        ACTION_TOOL_CALL,
        AuthorizationContext,
        authorize,
        get_authorizer,
    )

    if get_authorizer() is None:
        return None
    ctx = AuthorizationContext(
        account_id=account_id,
        db=db,
        principal=subject_context or {},
        attributes={
            "tool_name": tool_name,
            "tool_configuration_id": (
                str(tool_configuration_id) if tool_configuration_id else None
            ),
            "user_id": str(user_id) if user_id else None,
            "execution_id": str(execution_id) if execution_id else None,
        },
    )
    decision = authorize(ctx, ACTION_TOOL_CALL, {"tool_name": tool_name})
    if decision.allowed:
        return None
    reason = decision.reason or "Denied by account access rule"
    if record:
        _log_policy_decision_async(
            account_id=account_id,
            tool_name=tool_name,
            action="deny",
            rule_description=reason,
            tool_args=tool_args,
            user_id=user_id,
            execution_id=execution_id,
            correlation_id=correlation_id,
            extra_details={"access_rule_ids": list(decision.rule_ids)},
        )
    return PolicyDecision(
        "deny",
        None,
        reason,
        {"source": "access_rule", "rule_ids": list(decision.rule_ids)},
        source="access_rule",
    )


async def _account_authorizer_denial_off_loop(
    db: Any, **call: Any
) -> Optional[PolicyDecision]:
    """Ask the account authorizer from a worker thread.

    The authorizer reads its rules synchronously when they are not cached.
    On the event loop that read stops every request in the process while it
    waits for a connection. It uses the connections and workers reserved for
    permission checks, so dashboards that fill the request pool cannot delay
    or fail a decision. An error propagates: it never becomes an allow.
    """
    from preloop.api.loop_safety import run_db_off_loop
    from preloop.plugins.account_hooks import get_authorizer

    if get_authorizer() is None:
        return None
    with permission_check_db_scope(
        enabled=in_permission_check_db_scope() or permission_pool_is_reserved()
    ):
        return await run_db_off_loop(lambda: _account_authorizer_denial(db, **call))


def _member_ask(
    db: Session,
    decision: PolicyDecision,
    account_id: uuid.UUID,
    meta: dict[str, Any],
    user_id: uuid.UUID | str | None,
    agent_id: Any,
) -> PolicyDecision:
    """Replace only the final recipient, retaining the complete policy trace."""
    if (
        decision.action != "require_approval"
        or not decision.approval_workflow_id
        or decision.source == "registry"
    ):
        return decision
    original = uuid.UUID(str(decision.approval_workflow_id))
    route = member_asks.resolve(
        db, uuid.UUID(str(account_id)), meta, user_id, agent_id, original
    )
    if route is None:
        return decision
    result = PolicyDecision(decision.action, route.id, decision.rule_description)
    vars(result).update(vars(decision))
    result.rule_context = member_asks.snapshot(decision.rule_context, original, route)
    return result


def evaluate_policy(
    db: Session,
    tool_name: str,
    tool_args: Dict[str, Any],
    account_id: uuid.UUID,
    tool_configuration_id: Optional[uuid.UUID] = None,
    user_id: Optional[uuid.UUID] = None,
    execution_id: Optional[uuid.UUID] = None,
    trigger_event: Optional[Dict[str, Any]] = None,
    subject_context: Optional[Dict[str, Any]] = None,
    server_name: Optional[str] = None,
    resolve_tool_configuration: bool = True,
    extra_bindings: Optional[Dict[str, Any]] = None,
    record: bool = True,
    trace: Optional[list[dict[str, Any]]] = None,
    tool_source: Optional[str] = None,
    mcp_server_id: Optional[uuid.UUID] = None,
    upstream_name: Optional[str] = None,
    server_label: Optional[str] = None,
    preview_scoped: list[dict[str, Any]] | None = None,
    preview_rules: tuple[models.ToolConfiguration, list[models.ToolAccessRule]]
    | None = None,
    preview_inspection: Callable[
        [InspectionProfile | None, dict[str, Any] | None], None
    ]
    | None = None,
    reads: PolicyReads | None = None,
) -> PolicyDecision:
    """Evaluate tool access policy and determine the action to take.

    This function implements the policy evaluation logic:
    1. Find the tool configuration
    2. Load all ToolAccessRule records for the tool, ordered by priority (lower first)
    3. For each enabled rule, evaluate the condition
    4. Return the action of the first matching rule
    5. If no rules match, return 'allow' (default allow)

    Args:
        db: Database session.
        tool_name: Name of the tool being executed.
        tool_args: Arguments passed to the tool.
        account_id: Account ID.
        tool_configuration_id: Optional tool configuration ID (for lookup).
        user_id: Optional user ID (for condition evaluation context).
        execution_id: Optional execution ID (for condition evaluation context).
        trigger_event: Optional trigger event data (for condition evaluation context).
        subject_context: Subject identity and scope for tool rules.
        server_name: Server identity for policy storage scope.
        resolve_tool_configuration: Look up a configuration by name when no ID is given.
        extra_bindings: Additional condition roots, such as sensitive-data findings.
        record: Emit audit records when True; disable for read-only simulation.
        preview_scoped: Replace only the selected caller's rules in a simulation.
        preview_rules: Simulation-only configuration and ordered rules for a draft.
        preview_inspection: Receive the static reading from this simulation only.
        reads: Simulation-only rows shared with the other tools of one request.
        trace: Optional list populated with condition results in evaluation order.

    Returns:
        A :class:`PolicyDecision`, which unpacks as the historical 3-tuple
        (action, approval_workflow_id, matched_rule_description) and also
        carries ``.rule_context`` describing the rule that gated the call.
        - action: 'allow', 'deny', or 'require_approval'
        - approval_workflow_id: Policy ID to use if action is 'require_approval'
        - matched_rule_description: Description of the matched rule (or reason for default)
        - rule_context: Snapshot of the winning rule for 'require_approval'
          decisions, else None. Persisted on the approval request so the
          approver can see WHICH rule fired and what its expression was.
    """
    if record and (preview_rules is not None or preview_scoped is not None):
        raise ValueError("Draft rules require read-only evaluation.")
    if record and preview_inspection is not None:
        raise ValueError("Inspection previews require read-only evaluation.")
    if record and reads is not None:
        raise ValueError("Shared rows require read-only evaluation.")
    writes: list[Callable[[Session], None]] = []
    audit_token = _policy_audit_writes.set(writes)
    code_token = _inspected_code.set(None)
    scope_token = _policy_storage_scope.set(
        _storage_scope_identity(subject_context, server_name or server_label)
    )
    try:
        denial = _account_authorizer_denial(
            db,
            record=record,
            tool_name=tool_name,
            tool_args=tool_args,
            account_id=account_id,
            tool_configuration_id=tool_configuration_id,
            user_id=user_id,
            execution_id=execution_id,
            subject_context=subject_context,
        )
        if denial is not None:
            return denial

        account = read_once(
            reads, ("account",), lambda: crud_account.get(db, id=account_id)
        )
        account_meta = (account.meta_data or {}) if account else {}

        # Replay carries the authenticated member in the original subject context.
        actor = user_id or (subject_context or {}).get("user_id")
        agent_id = (subject_context or {}).get("managed_agent_id")

        def finish(result: PolicyDecision) -> PolicyDecision:
            """Apply member routing only after all policy gates have run."""
            if result.action == "require_approval" and member_asks.candidate(
                account_meta, actor, agent_id
            ):
                return _member_ask(
                    db, result, account_id, account_meta, actor, agent_id
                )
            return result

        if not is_tool_enabled_for_subject(
            account_meta, tool_name=tool_name, subject_context=subject_context or {}
        ):
            return PolicyDecision(
                "deny", None, "Tool disabled by agent or API key configuration"
            )

        subject_context = {
            **(subject_context or {}),
            "user_id": str(user_id) if user_id else None,
            "tool_source": tool_source or (subject_context or {}).get("tool_source"),
        }
        scoped_rules = get_scoped_tool_rules(
            account_meta,
            tool_name=tool_name,
            subject_context=subject_context,
            preview_first=preview_scoped,
        )
        if not scoped_rules:
            alias = TOOL_NAME_ALIASES.get(tool_name)
            if alias:
                scoped_rules = get_scoped_tool_rules(
                    account_meta,
                    tool_name=alias,
                    subject_context=subject_context or {},
                )

        # Get tool configuration
        if preview_rules is not None:
            tool_config = preview_rules[0]
        elif tool_configuration_id:
            tool_config = crud_tool_configuration.get(
                db, id=tool_configuration_id, account_id=account_id
            )
        elif tool_source is not None:
            tool_config = read_once(
                reads,
                ("config", mcp_server_id or tool_source, upstream_name or tool_name),
                lambda: get_tool_config_for_route(
                    db,
                    account_id=account_id,
                    tool_name=tool_name,
                    tool_source=tool_source,
                    mcp_server_id=mcp_server_id,
                    **({"upstream_name": upstream_name} if upstream_name else {}),
                    **(
                        {"builtin_alias": TOOL_NAME_ALIASES[tool_name]}
                        if tool_source == "builtin" and tool_name in TOOL_NAME_ALIASES
                        else {}
                    ),
                ),
            )
        elif resolve_tool_configuration:
            tool_config = crud_tool_configuration.get_by_tool_name(
                db, account_id=account_id, tool_name=tool_name
            )
            if not tool_config:
                alias = TOOL_NAME_ALIASES.get(tool_name)
                if alias:
                    tool_config = crud_tool_configuration.get_by_tool_name(
                        db, account_id=account_id, tool_name=alias
                    )

        else:
            tool_config = None

        # Resolve the account's default approval workflow (if any) up front so it
        # can serve as the implicit fallback for ``require_approval`` rules that
        # don't pin a specific workflow.
        default_workflow = (
            crud_approval_workflow.get_default(db, account_id=account_id)
            if record
            else read_once(
                reads,
                ("default_workflow",),
                lambda: crud_approval_workflow.preview_reference(
                    db, account_id=account_id
                ),
            )
        )
        default_workflow_id_for_account = (
            default_workflow.id if default_workflow else None
        )

        context = {
            "tool_name": tool_name,
            "args": tool_args,
            "user_id": str(user_id) if user_id else None,
            "account_id": str(account_id),
            "execution_id": str(execution_id) if execution_id else None,
            "trigger_event": trigger_event or {},
            "api_key_id": (subject_context or {}).get("api_key_id"),
            "managed_agent_id": (subject_context or {}).get("managed_agent_id"),
            "flow_id": (subject_context or {}).get("flow_id"),
            "unattended": (subject_context or {}).get("unattended") is True,
            "runtime_session_id": (subject_context or {}).get("runtime_session_id"),
            "runtime_principal_type": (subject_context or {}).get(
                "runtime_principal_type"
            ),
            "runtime_principal_id": (subject_context or {}).get("runtime_principal_id"),
            "runtime_principal_name": (subject_context or {}).get(
                "runtime_principal_name"
            ),
        }
        route = inspection_input(tool_config, mcp_server_id, upstream_name)
        profile = (
            read_once(
                reads,
                ("profile", route[0], route[1]),
                lambda: route_profile(db, account_id, route),
            )
            if route
            else None
        )
        binding = inspect_arguments(profile, tool_args)
        _install_code_bindings(context, extra_bindings, profile, binding)
        if preview_inspection is not None:
            preview_inspection(profile, binding)
        scoped_decision = _evaluate_rule_candidates(
            defer_scoped_audit=tool_config is not None,
            record=record,
            trace=trace,
            rules=scoped_rules,
            tool_name=tool_name,
            tool_args=tool_args,
            context=context,
            account_id=account_id,
            user_id=user_id,
            execution_id=execution_id,
            default_approval_workflow_id=(
                (tool_config.approval_workflow_id if tool_config else None)
                or default_workflow_id_for_account
            ),
        )
        if scoped_decision is not None and (
            scoped_decision.action == "deny" or tool_config is None
        ):
            return finish(scoped_decision)

        # Additive agent restrictions leave account checks in force on a miss.
        # Legacy replacement lists retain their own default.
        if (
            scoped_decision is None
            and scoped_rules
            and not all(r.get("inherit_on_miss") for r in scoped_rules)
        ):
            decision = PolicyDecision(
                "allow",
                None,
                "No scoped rules matched (default allow for subject)",
                matched=False,
            )
        elif not tool_config:
            decision = PolicyDecision(
                "allow",
                None,
                "No tool configuration found",
                matched=False,
            )
        else:
            # Load all access rules for this tool, ordered by priority (lower first)
            rules = (
                preview_rules[1]
                if preview_rules is not None
                else read_once(
                    reads,
                    ("rules", tool_config.id),
                    lambda: crud_tool_access_rule.get_multi_by_config(
                        db,
                        config_id=tool_config.id,
                        account_id=account_id,
                        enabled_only=True,
                    ),
                )
            )

            decision = _evaluate_loaded_access_rules(
                scoped_decision=scoped_decision,
                record=record,
                trace=trace,
                rules=rules,
                tool_config=tool_config,
                tool_name=tool_name,
                tool_args=tool_args,
                context=context,
                account_id=account_id,
                user_id=user_id,
                execution_id=execution_id,
                default_workflow_id_for_account=default_workflow_id_for_account,
            )

        if decision.matched:
            return finish(decision)
        effective_source = tool_source or (subject_context or {}).get("tool_source")
        if effective_source is None and tool_config is not None:
            effective_source = getattr(tool_config, "tool_source", None)
        workflow = (
            read_once(
                reads,
                ("defaults_workflow",),
                lambda: _defaults_workflow(db, account_id, account_meta, record=record),
            )
            if effective_source in UNKNOWN_TOOLS_DEFAULT_SOURCES
            else None
        )
        from preloop.services.policy.defaults import (
            POLICY_DEFAULTS_META_KEY,
            parse_defaults,
        )

        defaults = (
            parse_defaults(account_meta.get(POLICY_DEFAULTS_META_KEY))
            if effective_source == "mcp"
            else None
        )
        if defaults is not None and defaults.require_approval_for_new_tools:
            from preloop.services.tool_registry import observe_sync, simulated

            if reads is not None:
                return simulated(
                    reads.registry_state(db, account_id, mcp_server_id, tool_name),
                    workflow,
                )
            decision = observe_sync(
                db=db,
                account_id=account_id,
                tool_name=tool_name,
                tool_args=tool_args,
                server_id=mcp_server_id or getattr(tool_config, "mcp_server_id", None),
                server_label=server_label,
                server_name=server_name,
                workflow=workflow,
                user_id=user_id,
                subject_context=subject_context,
                execution_id=execution_id,
                record=record,
            )
        else:
            decision = _unmatched_policy_decision(
                account_meta=account_meta,
                tool_source=effective_source,
                tool_config=tool_config,
                decision=decision,
                workflow=workflow,
            )

        if record:
            _log_policy_decision_async(
                account_id=account_id,
                tool_name=tool_name,
                action=decision.action,
                rule_description=decision.rule_description,
                tool_args=tool_args,
                user_id=user_id,
                execution_id=execution_id,
                extra_details={"source": decision.audit_source},
            )
        return finish(decision)

    finally:
        _policy_storage_scope.reset(scope_token)
        _policy_audit_writes.reset(audit_token)
        _inspected_code.reset(code_token)
        if writes:
            _flush_policy_audit(db, writes)


class UnreadableArgumentError(ValueError):
    """An ordering rule met a value it cannot put in order.

    Attributes:
        reason: Plain sentence for the person who decides. It names the
            argument as the rule spells it and never repeats the value.
    """

    def __init__(self, reason: str, message: str | None = None) -> None:
        super().__init__(message or reason)
        self.reason = reason


def _unreadable_explanation(error: Exception) -> str | None:
    """Why a person is asked, when a rule could not read an argument."""
    if not isinstance(error, UnreadableArgumentError):
        return None
    return (
        f"{error.reason}. The rule could not decide, so Preloop asks for "
        "approval instead."
    )


_JOINERS = (
    (re.compile(r"\s+or(?:\s+|$)|\s*\|\|\s*", re.IGNORECASE), True),
    (re.compile(r"\s+and(?:\s+|$)|\s*&&\s*", re.IGNORECASE), False),
)
_COMPARISON = re.compile(r"==|!=|>=|<=|>|<")
_CONDITION = re.compile(
    r"^(?:args\.|not\b|!|\()|^(?:true|false)?$|==|!=|[<>]|\.(?:contains|matches)\s*\(",
    re.IGNORECASE,
)


def _closing_quote(expression: str, start: int) -> int | None:
    """Position of the quote that closes the one at ``start``, if any."""
    position = start + 1
    while position < len(expression):
        if expression[position] == "\\":
            position += 1
        elif expression[position] == expression[start]:
            return position
        position += 1
    return None


def _mask_quotes(expression: str) -> str:
    """Blank out quoted text, keeping every position.

    A quote that is never closed is ordinary text, and so is every later quote
    of that kind. Each kind is therefore searched to the end at most once.
    """
    masked: list[str] = []
    unclosed: set[str] = set()
    position = 0
    while position < len(expression):
        character = expression[position]
        if character in "'\"" and character not in unclosed:
            end = _closing_quote(expression, position)
            if end is not None:
                masked.append("_" * (end + 1 - position))
                position = end + 1
                continue
            unclosed.add(character)
        masked.append(character)
        position += 1
    return "".join(masked)


def _mask_literals(expression: str) -> str:
    """Blank out quoted text and parentheses, keeping every position."""
    masked = _mask_quotes(expression)
    depth = 0
    characters = []
    for character in masked:
        depth -= character == ")" and depth > 0
        characters.append("_" if depth else character)
        depth += character == "("
    return "".join(characters)


def _evaluate_joined(expression: str, leaf: Callable[[str], bool]) -> bool:
    """Evaluate comparisons joined by ``and``/``&&`` and ``or``/``||``.

    ``and`` binds tighter than ``or``. A comparison that cannot be read fails
    the whole condition unless another part already decides it. A part that is
    not a condition is always an error, whatever the other parts say.

    Args:
        expression: Simple condition, joined or not.
        leaf: Evaluates one comparison.

    Returns:
        Whether the condition matches.

    Raises:
        ValueError: If a part is unsupported or cannot be read.
    """
    masked = _mask_literals(expression)
    for joiner, decisive in _JOINERS:
        spans = [match.span() for match in joiner.finditer(masked)]
        if not spans:
            continue
        starts = [0, *(end for _, end in spans)]
        ends = [*(start for start, _ in spans), len(expression)]
        bounds = list(zip(starts, ends, strict=False))
        first = _COMPARISON.search(masked[slice(*bounds[0])])
        if (first and first.group() in ("==", "!=")) and not all(
            _CONDITION.search(masked[start:end].strip()) for start, end in bounds[1:]
        ):
            # An unquoted value that contains the word: ``genre == rock and roll``.
            continue
        unreadable: UnreadableArgumentError | None = None
        decided = False
        for start, end in bounds:
            try:
                decided |= _evaluate_joined(expression[start:end], leaf) is decisive
            except UnreadableArgumentError as error:
                unreadable = unreadable or error
        if unreadable is not None and not decided:
            raise unreadable
        return decisive if decided else not decisive
    return leaf(expression)


def _evaluate_rule_condition(
    expression: Optional[str],
    condition_type: str,
    tool_args: Dict[str, Any],
    context: Dict[str, Any],
    action: str | None = None,
    quiet: bool = False,
) -> bool:
    """Evaluate a rule condition.

    Args:
        expression: The condition expression to evaluate.
        condition_type: Type of condition ('simple' or 'cel').
        tool_args: Tool arguments to evaluate against.
        context: Additional context for evaluation.
        quiet: True for a sample call, where missing arguments are expected
            and not an error to log.

    Returns:
        True if condition matches, False otherwise.
    """
    tool_args = context.get("_condition_arguments", tool_args)
    if not expression:
        # No expression means always match (catch-all rule)
        return True

    if action and any(
        name not in _extra_bindings(context)
        and references_code(
            expression, members_only=condition_type == "simple", name=name
        )
        for name in ("code", "sql")
    ):
        return action in {"deny", "require_approval"}

    if condition_type == "simple":
        bindings = _extra_bindings(context)

        def compare(part: str) -> bool:
            if bindings and _references_binding(part, bindings):
                return _evaluate_simple_comparison_on_bindings(
                    part, {**bindings, "args": tool_args}
                )
            return _evaluate_simple_comparison(part, tool_args)

        return _evaluate_joined(expression, compare)
    elif condition_type == "cel":
        return _evaluate_cel_condition(expression, tool_args, context, type_probe=quiet)
    else:
        raise ValueError(f"Unknown condition type: {condition_type}")


#: Context key under which detector bindings (``pii.*``) travel with a tool
#: evaluation so conditions can read them next to ``args``.
EXTRA_BINDINGS_KEY = "_bindings"


def _extra_bindings(context: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    bindings = (context or {}).get(EXTRA_BINDINGS_KEY)
    return bindings if isinstance(bindings, dict) else {}


def _references_binding(expression: str, bindings: Dict[str, Any]) -> bool:
    """True when a simple expression starts with a bound root such as ``pii.``."""
    stripped = expression.strip()
    return any(stripped.startswith(f"{root}.") for root in bindings)


def _evaluate_simple_condition(expression: str, tool_args: Dict[str, Any]) -> bool:
    """Evaluate one or more comparisons joined by ``and`` or ``or``."""
    return _evaluate_joined(
        expression, lambda part: _evaluate_simple_comparison(part, tool_args)
    )


def _evaluate_simple_comparison(expression: str, tool_args: Dict[str, Any]) -> bool:
    """Evaluate one comparison of a simple condition.

    Supported expressions:
        - args.field == 'value'
        - args.field != 'value'
        - args.field > number
        - args.field < number
        - args.field >= number
        - args.field <= number
        - args.field.contains('substring')
        - args.field.matches('regex')

    ``.matches()`` uses Python ``re.search``. Python's ``re`` has no
    timeout. The 512-character pattern cap and the compiled-pattern LRU
    cache are the ReDoS mitigation: they bound compile cost and reuse
    compiled objects. They do not bound match time on a hostile pattern
    that still fits the cap. Oversized patterns raise ValueError rather
    than evaluating.

    Args:
        expression: Simple condition expression.
        tool_args: Tool arguments to evaluate against.

    Returns:
        True if condition matches, False otherwise.

    Raises:
        ValueError: If expression is invalid or unsupported, or an ordering
            comparison meets a value that it cannot put in order.
    """
    expression = expression.strip()

    # Handle boolean literals before any normalisation. Users configure
    # catch-all rules with a bare 'true' (or 'false'); prepending 'args.'
    # would turn these into unparsable field references.
    lowered = expression.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False

    # Normalise: if the expression doesn't start with 'args.', prepend it.
    # Users often configure rules via the UI with just the field name, e.g.
    # "amount > 300" instead of "args.amount > 300".
    if not expression.startswith("args."):
        expression = f"args.{expression}"

    # Handle .contains() method
    contains_pattern = r"^args\.(\w+(?:\.\w+)*)\.contains\s*\(\s*['\"](.+?)['\"]\s*\)$"
    contains_match = re.match(contains_pattern, expression)
    if contains_match:
        field_path = contains_match.group(1)
        substring = contains_match.group(2)
        value = _get_nested_value(tool_args, field_path)
        if value is None:
            return False
        if isinstance(value, str):
            return substring in value
        elif isinstance(value, list):
            return substring in value
        return False

    matches_parsed = _parse_simple_matches_call(
        expression[5:] if expression.startswith("args.") else expression
    )
    if matches_parsed:
        field_path, raw_pattern = matches_parsed
        pattern = _decode_simple_matches_literal(raw_pattern)
        value = _get_nested_value(tool_args, field_path)
        return _simple_matches(value, pattern)

    # Handle comparison operators
    # Order matters: >= and <= must be checked before > and <
    comparison_pattern = r"^args\.(\w+(?:\.\w+)*)\s*(==|!=|>=|<=|>|<)\s*(.+)$"
    comparison_match = re.match(comparison_pattern, expression)
    if comparison_match:
        field_path = comparison_match.group(1)
        operator = comparison_match.group(2)
        raw_value = comparison_match.group(3).strip()

        # Parse the right-hand value
        rhs_value = _parse_value(raw_value)

        return _compare_field(tool_args, field_path, operator, rhs_value)

    raise ValueError(f"Unsupported simple expression format: {expression}")


def _get_nested_value(data: Dict[str, Any], path: str) -> Any:
    """Get a nested value from a dictionary using dot notation.

    Args:
        data: Dictionary to search.
        path: Dot-separated path (e.g., 'nested.field.value').

    Returns:
        The value at the path, or None if not found.
    """
    parts = path.split(".")
    current = data

    for part in parts:
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return None

    return current


def _parse_value(raw_value: str) -> Any:
    """Parse a raw value string into a Python value.

    Args:
        raw_value: String representation of a value.

    Returns:
        Parsed value (string, int, float, bool, or None).
    """
    # Strip whitespace
    raw_value = raw_value.strip()

    # Check for quoted string
    if (raw_value.startswith("'") and raw_value.endswith("'")) or (
        raw_value.startswith('"') and raw_value.endswith('"')
    ):
        return raw_value[1:-1]

    # Check for boolean
    if raw_value.lower() == "true":
        return True
    if raw_value.lower() == "false":
        return False

    # Check for null/None
    if raw_value.lower() in ("null", "none"):
        return None

    # Try to parse as number
    try:
        if "." in raw_value:
            return float(raw_value)
        return int(raw_value)
    except ValueError:
        pass

    # Return as string if nothing else matches
    return raw_value


def _compare_field(
    data: Dict[str, Any], path: str, operator: str, expected: Any
) -> bool:
    """Compare the value at ``path`` with the rule's value.

    Equality never fails: values of different types are not equal. An ordering
    comparison needs a value that can be ordered. A numeric rule reads numbers
    and numeric text, and text is ordered against text, such as ISO dates.
    Anything else is an error, so that the caller fails closed instead of
    treating the rule as one that does not apply.

    An argument that is absent or null does not match an ordering comparison.
    Most tools have optional arguments, and a rule on one of them has always
    left calls without it alone.

    Args:
        data: Arguments or bindings.
        path: Dotted path of the value.
        operator: Comparison operator.
        expected: Right-hand side of the rule.

    Returns:
        Result of the comparison.

    Raises:
        UnreadableArgumentError: If the value is present but not comparable.
    """
    if operator == "==":
        return bool(_get_nested_value(data, path) == expected)
    if operator == "!=":
        return bool(_get_nested_value(data, path) != expected)

    limit = _coerce_number(expected)
    unreadable = UnreadableArgumentError(
        f"The {path} could not be read as a number"
        if limit is not None
        else f"The {path} could not be compared with the value in the rule"
    )
    actual: Any = data
    for part in path.split("."):
        if actual is None:
            return False
        if not isinstance(actual, dict):
            raise unreadable
        actual = actual.get(part)
    if actual is None:
        return False
    if limit is not None:
        # SECURITY: a numeric rule only ever compares numbers. Ordering the
        # text "1,000,000" against 300 would answer a different question.
        actual, expected = _coerce_number(actual), limit
        if actual is None:
            raise unreadable
    elif not (isinstance(actual, str) and isinstance(expected, str)):
        raise unreadable
    return bool(_ORDER_FUNCTIONS[operator](actual, expected))


_ORDER_FUNCTIONS: Dict[str, Callable[[Any, Any], bool]] = {
    ">": operator_module.gt,
    "<": operator_module.lt,
    ">=": operator_module.ge,
    "<=": operator_module.le,
}


def _coerce_number(value: Any) -> int | float | None:
    """Return ``value`` as a number if it is numeric or a numeric string.

    Bools are intentionally excluded (``True`` is not a quantity here), and so
    is NaN, which compares as False with everything.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    if isinstance(value, float) and math.isnan(value):
        return None
    return value if isinstance(value, (int, float)) else None


def evaluate_condition_against_bindings(
    expression: str,
    condition_type: str,
    bindings: Dict[str, Any],
) -> bool:
    """Evaluate a simple or CEL condition against a named binding dict.

    Used by model I/O rules so CEL can write ``pii.found`` and
    ``injection.score`` instead of wrapping everything under ``args``.
    Tool evaluation still uses ``_evaluate_simple_condition`` /
    ``_evaluate_cel_condition`` and is unchanged.

    Args:
        expression: Condition expression.
        condition_type: ``simple`` or ``cel``.
        bindings: Root attributes (model, session, request, pii, ...).

    Returns:
        True when the condition matches.

    Raises:
        ValueError: If the expression or condition type is invalid.
    """
    if not expression or not expression.strip():
        return True
    if condition_type == "simple":
        return _evaluate_simple_condition_on_bindings(expression, bindings)
    if condition_type == "cel":
        return _evaluate_cel_condition_on_bindings(expression, bindings)
    raise ValueError(f"Unknown condition type: {condition_type}")


def is_simple_expression(expression: str) -> bool:
    """Return whether the simple evaluator can read ``expression``.

    This checks syntax only: the expression is evaluated against empty
    bindings, so no stored value can change the answer. Callers that guard a
    write use it to reject an expression declared ``simple`` but written in
    CEL syntax (``in``, ``&&``, ``||``, indexing, CEL functions); the simple
    evaluator raises on those at request time, and a mis-typed deny rule then
    fails closed.

    Args:
        expression: Condition expression to check.

    Returns:
        True when the simple evaluator recognizes the expression form.
    """
    try:
        evaluate_condition_against_bindings(expression, "simple", {})
    except ValueError:
        return False
    return True


def _evaluate_simple_condition_on_bindings(
    expression: str, bindings: Dict[str, Any]
) -> bool:
    """Evaluate joined simple comparisons against a root binding dict."""
    return _evaluate_joined(
        expression,
        lambda part: _evaluate_simple_comparison_on_bindings(part, bindings),
    )


def _evaluate_simple_comparison_on_bindings(
    expression: str, bindings: Dict[str, Any]
) -> bool:
    """Evaluate a simple comparison against a root binding dict."""
    expression = expression.strip()
    lowered = expression.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False

    contains_pattern = r"^(\w+(?:\.\w+)*)\.contains\s*\(\s*['\"](.+?)['\"]\s*\)$"
    contains_match = re.match(contains_pattern, expression)
    if contains_match:
        field_path = contains_match.group(1)
        substring = contains_match.group(2)
        value = _get_nested_value(bindings, field_path)
        if value is None:
            return False
        if isinstance(value, str):
            return substring in value
        if isinstance(value, list):
            return substring in value
        return False

    matches_parsed = _parse_simple_matches_call(expression)
    if matches_parsed:
        field_path, raw_pattern = matches_parsed
        pattern = _decode_simple_matches_literal(raw_pattern)
        value = _get_nested_value(bindings, field_path)
        return _simple_matches(value, pattern)

    comparison_pattern = r"^(\w+(?:\.\w+)*)\s*(==|!=|>=|<=|>|<)\s*(.+)$"
    comparison_match = re.match(comparison_pattern, expression)
    if comparison_match:
        field_path = comparison_match.group(1)
        operator = comparison_match.group(2)
        raw_value = comparison_match.group(3).strip()
        rhs_value = _parse_value(raw_value)
        return _compare_field(bindings, field_path, operator, rhs_value)

    raise ValueError(f"Unsupported simple expression format: {expression}")


def _evaluate_cel_condition_on_bindings(
    expression: str, bindings: Dict[str, Any]
) -> bool:
    """Evaluate a CEL expression against a root binding dict."""
    try:
        import celpy

        from preloop.services.cel_programs import compile_cel_program

        program = compile_cel_program(expression)
        activation = celpy.json_to_cel(bindings)
        result = program.evaluate(activation)
        return bool(result)
    except Exception as e:
        logger.error("CEL evaluation failed: error_type=%s", type(e).__name__)
        raise _cel_error(expression, bindings, e) from e


_CEL_ORDERING = re.compile(
    r"\b(\w+(?:\.\w+)+)\s*(>=|<=|>|<)\s*(-?\d+(?:\.\d+)?)(?![\w.])"
)


def _cel_error(
    expression: str, bindings: Dict[str, Any], error: Exception
) -> ValueError:
    """Turn a CEL failure into an error that names an unreadable number."""
    message = f"CEL evaluation failed: {error}"
    for path, operator, limit in _CEL_ORDERING.findall(_mask_quotes(expression)):
        name = path.removeprefix("args.")
        try:
            _compare_field(bindings, path, operator, float(limit))
        except UnreadableArgumentError:
            return UnreadableArgumentError(
                f"The {name} could not be read as a number", message
            )
        if isinstance(_get_nested_value(bindings, path), str):
            return UnreadableArgumentError(
                f"The {name} was sent as text, not as a number", message
            )
    return ValueError(message)


def _evaluate_cel_condition(
    expression: str,
    tool_args: Dict[str, Any],
    context: Dict[str, Any],
    *,
    type_probe: bool = False,
) -> bool:
    """Evaluate a CEL condition expression.

    This uses the CEL (Common Expression Language) evaluator for more
    complex expressions. This is intended for enterprise users who need
    advanced condition logic.

    Args:
        expression: CEL expression to evaluate.
        tool_args: Tool arguments to evaluate against.
        context: Additional context for evaluation.
        type_probe: Whether synthetic arguments are being tried for type checking.

    Returns:
        True if condition matches, False otherwise.
    """
    import celpy

    from preloop.services.cel_programs import ordering_functions

    bindings = {**_extra_bindings(context), "args": tool_args}
    try:
        # Create CEL environment
        env = celpy.Environment()
        ast = env.compile(expression)
        program = env.program(ast, functions=ordering_functions())

        # Evaluate with tool arguments (convert to CEL types). Detector
        # bindings (pii.*) sit next to args when the caller supplied them.
        activation = celpy.json_to_cel(bindings)
        result = program.evaluate(activation)

        return bool(result)

    except Exception as e:
        # A schema probe may deliberately try several incompatible types.
        if not (type_probe and isinstance(e, celpy.CELEvalError)):
            logger.error("CEL evaluation failed: error_type=%s", type(e).__name__)
        raise _cel_error(expression, bindings, e) from e


def evaluate_cel_expression(expression: str, tool_args: Dict[str, Any]) -> bool:
    """Evaluate a CEL expression for testing purposes.

    This is a simplified version that's used by the test endpoint
    to validate CEL expressions before saving them.

    Args:
        expression: CEL expression to evaluate.
        tool_args: Sample tool arguments to test against.

    Returns:
        True if expression matches, False otherwise.

    Raises:
        Exception: If expression is invalid or evaluation fails.
    """
    return _evaluate_cel_condition(expression, tool_args, {})


def evaluate_simple_expression(expression: str, tool_args: Dict[str, Any]) -> bool:
    """Evaluate a simple expression for testing purposes.

    This is used by the test endpoint to validate simple expressions
    before saving them.

    Args:
        expression: Simple expression to evaluate.
        tool_args: Sample tool arguments to test against.

    Returns:
        True if expression matches, False otherwise.

    Raises:
        ValueError: If expression is invalid or unsupported.
    """
    return _evaluate_simple_condition(expression, tool_args)


# Async version for use with async database sessions
async def evaluate_policy_async(
    db,  # AsyncSession
    tool_name: str,
    tool_args: Dict[str, Any],
    account_id: uuid.UUID,
    tool_configuration_id: Optional[uuid.UUID] = None,
    user_id: Optional[uuid.UUID] = None,
    execution_id: Optional[uuid.UUID] = None,
    trigger_event: Optional[Dict[str, Any]] = None,
    correlation_id: Optional[str] = None,
    extra_details: Optional[Dict[str, Any]] = None,
    subject_context: Optional[Dict[str, Any]] = None,
    extra_bindings: Optional[Dict[str, Any]] = None,
    server_name: Optional[str] = None,
    resolve_tool_configuration: bool = True,
    record: bool = True,
    record_denials: bool = True,
    record_unmatched_allow: bool = True,
    trace: Optional[list[dict[str, Any]]] = None,
    defer_note_scope: bool = False,
    tool_source: Optional[str] = None,
    mcp_server_id: Optional[uuid.UUID] = None,
    upstream_name: Optional[str] = None,
    server_label: Optional[str] = None,
    native_check_tool_source: Optional[str] = None,
    server_args: Optional[Dict[str, Any]] = None,
    condition_arguments: Optional[Dict[str, Any]] = None,
) -> PolicyDecision:
    """Async version of evaluate_policy.

    See evaluate_policy for full documentation. ``extra_bindings`` adds
    roots next to ``args`` for conditions (``pii.found``, ``pii.types_found``,
    ``pii.paths`` from the sensitive-data scan).

    ``native_check_tool_source`` is set only when a native permission check
    will allow the command without creating an approval. A legacy tool
    workflow (a configuration that names a workflow and has no access
    rules) is then recorded as allow, with the evaluated result in
    details. Callers that still create an approval leave it unset, so
    that row stays require_approval. The returned decision is unchanged.

    ``condition_arguments`` is a transient view for conditions only. Audit and
    registry requests always receive the original tool arguments.

    ``server_args`` repeats the fields of ``tool_args`` the server stamped, so
    an approval the tool registry raises here keeps them apart from what the
    agent sent.
    """
    writes: list[Callable[[Session], None]] = []
    denial_token = _record_policy_denials.set(record_denials)
    audit_token = _policy_audit_writes.set(writes)
    code_token = _inspected_code.set(None)
    scope_token = _policy_storage_scope.set(
        _storage_scope_identity(subject_context, server_name or server_label)
    )
    try:
        denial = await _account_authorizer_denial_off_loop(
            db,
            record=record,
            tool_name=tool_name,
            tool_args=tool_args,
            account_id=account_id,
            tool_configuration_id=tool_configuration_id,
            user_id=user_id,
            execution_id=execution_id,
            subject_context=subject_context,
            correlation_id=correlation_id,
        )
        if denial is not None:
            return denial

        account_meta_data = await get_meta_data_async(db, account_id=str(account_id))

        # Replay carries the authenticated member in the original subject context.
        actor = user_id or (subject_context or {}).get("user_id")
        agent_id = (subject_context or {}).get("managed_agent_id")

        async def finish(result: PolicyDecision) -> PolicyDecision:
            """Apply member routing only after all policy gates have run."""
            if result.action == "require_approval" and member_asks.candidate(
                account_meta_data, actor, agent_id
            ):
                routed: PolicyDecision = await db.run_sync(
                    _member_ask,
                    result,
                    account_id,
                    account_meta_data,
                    actor,
                    agent_id,
                )
                return routed
            return result

        if not is_tool_enabled_for_subject(
            account_meta_data,
            tool_name=tool_name,
            subject_context=subject_context or {},
        ):
            return PolicyDecision(
                "deny", None, "Tool disabled by agent or API key configuration"
            )

        # send_note evaluates the same rules after resolving every target and
        # authenticating its caller lineage. Raw tool input lacks those facts.
        if (
            defer_note_scope
            and tool_name == "send_note"
            and server_name == "preloop-mcp"
        ):
            return PolicyDecision("allow", None, None)

        subject_context = {
            **(subject_context or {}),
            "user_id": str(user_id) if user_id else None,
            "tool_source": tool_source or (subject_context or {}).get("tool_source"),
        }
        scoped_rules = get_scoped_tool_rules(
            account_meta_data,
            tool_name=tool_name,
            subject_context=subject_context or {},
        )
        if not scoped_rules:
            alias = TOOL_NAME_ALIASES.get(tool_name)
            if alias:
                scoped_rules = get_scoped_tool_rules(
                    account_meta_data,
                    tool_name=alias,
                    subject_context=subject_context or {},
                )

        # Get tool configuration
        if tool_configuration_id:
            tool_config = await get_tool_config_by_id_async(
                db, id=tool_configuration_id, account_id=account_id
            )
        elif tool_source is not None:
            tool_config = await get_tool_config_for_route_async(
                db,
                account_id=account_id,
                tool_name=tool_name,
                tool_source=tool_source,
                mcp_server_id=mcp_server_id,
                **({"upstream_name": upstream_name} if upstream_name else {}),
                **(
                    {"builtin_alias": TOOL_NAME_ALIASES[tool_name]}
                    if tool_source == "builtin" and tool_name in TOOL_NAME_ALIASES
                    else {}
                ),
            )
        elif resolve_tool_configuration:
            tool_config = await get_tool_config_by_tool_name_async(
                db, account_id=account_id, tool_name=tool_name
            )
            if not tool_config:
                alias = TOOL_NAME_ALIASES.get(tool_name)
                if alias:
                    tool_config = await get_tool_config_by_tool_name_async(
                        db, account_id=account_id, tool_name=alias
                    )

        else:
            tool_config = None

        # Resolve the account's default approval workflow (if any) up front so it
        # can serve as the implicit fallback for ``require_approval`` rules that
        # don't pin a specific workflow. Without this fallback the system would
        # silently auto-approve, which is the opposite of the user's intent.
        default_workflow = await get_default_approval_workflow_async(
            db, account_id=account_id
        )
        default_workflow_id_for_account = (
            default_workflow.id if default_workflow else None
        )

        context = {
            "tool_name": tool_name,
            "args": tool_args,
            "user_id": str(user_id) if user_id else None,
            "account_id": str(account_id),
            "execution_id": str(execution_id) if execution_id else None,
            "trigger_event": trigger_event or {},
            "api_key_id": (subject_context or {}).get("api_key_id"),
            "managed_agent_id": (subject_context or {}).get("managed_agent_id"),
            "flow_id": (subject_context or {}).get("flow_id"),
            "unattended": (subject_context or {}).get("unattended") is True,
            "runtime_session_id": (subject_context or {}).get("runtime_session_id"),
            "runtime_principal_type": (subject_context or {}).get(
                "runtime_principal_type"
            ),
            "runtime_principal_id": (subject_context or {}).get("runtime_principal_id"),
            "runtime_principal_name": (subject_context or {}).get(
                "runtime_principal_name"
            ),
        }
        if condition_arguments is not None:
            context["_condition_arguments"] = condition_arguments
        route = inspection_input(tool_config, mcp_server_id, upstream_name)
        profile = await db.run_sync(route_profile, account_id, route) if route else None
        binding = (
            await asyncio.to_thread(
                inspect_arguments, profile, condition_arguments or tool_args
            )
            if profile
            else None
        )
        _install_code_bindings(context, extra_bindings, profile, binding)
        scoped_decision = _evaluate_rule_candidates(
            defer_scoped_audit=tool_config is not None,
            record=record,
            trace=trace,
            rules=scoped_rules,
            tool_name=tool_name,
            tool_args=tool_args,
            context=context,
            account_id=account_id,
            user_id=user_id,
            execution_id=execution_id,
            correlation_id=correlation_id,
            extra_details=extra_details,
            default_approval_workflow_id=(
                (tool_config.approval_workflow_id if tool_config else None)
                or default_workflow_id_for_account
            ),
        )
        if scoped_decision is not None and (
            scoped_decision.action == "deny" or tool_config is None
        ):
            return await finish(scoped_decision)

        # Additive agent restrictions leave account checks in force on a miss.
        # Legacy replacement lists retain their own default.
        if (
            scoped_decision is None
            and scoped_rules
            and not all(r.get("inherit_on_miss") for r in scoped_rules)
        ):
            decision = PolicyDecision(
                "allow",
                None,
                "No scoped rules matched (default allow for subject)",
                matched=False,
            )
        elif not tool_config:
            decision = PolicyDecision(
                "allow",
                None,
                "No tool configuration found",
                matched=False,
            )
        else:
            # Load all access rules for this tool, ordered by priority (lower first)
            rules = await get_multi_by_config_async(
                db,
                config_id=tool_config.id,
                account_id=account_id,
                enabled_only=True,
            )

            decision = _evaluate_loaded_access_rules(
                scoped_decision=scoped_decision,
                record=record,
                trace=trace,
                rules=rules,
                tool_config=tool_config,
                tool_name=tool_name,
                tool_args=tool_args,
                context=context,
                account_id=account_id,
                user_id=user_id,
                execution_id=execution_id,
                default_workflow_id_for_account=default_workflow_id_for_account,
                correlation_id=correlation_id,
                extra_details=extra_details,
                native_check_tool_source=native_check_tool_source,
            )

        if decision.matched:
            return await finish(decision)
        effective_source = tool_source or (subject_context or {}).get("tool_source")
        if effective_source is None and tool_config is not None:
            effective_source = getattr(tool_config, "tool_source", None)
        workflow = (
            await db.run_sync(_defaults_workflow, account_id, account_meta_data)
            if effective_source in UNKNOWN_TOOLS_DEFAULT_SOURCES
            else None
        )
        from preloop.services.policy.defaults import (
            POLICY_DEFAULTS_META_KEY,
            parse_defaults,
        )

        defaults = (
            parse_defaults(account_meta_data.get(POLICY_DEFAULTS_META_KEY))
            if effective_source == "mcp"
            else None
        )
        if defaults is not None and defaults.require_approval_for_new_tools:
            from preloop.services.tool_registry import observe

            stamps = server_args or {}
            decision = await observe(
                db=db,
                account_id=account_id,
                tool_name=tool_name,
                tool_args={k: v for k, v in tool_args.items() if k not in stamps},
                server_args=dict(stamps),
                server_id=mcp_server_id or getattr(tool_config, "mcp_server_id", None),
                server_label=server_label,
                server_name=server_name,
                workflow=workflow,
                user_id=user_id,
                subject_context=subject_context,
                execution_id=execution_id,
                record=record,
            )
        else:
            decision = _unmatched_policy_decision(
                account_meta=account_meta_data,
                tool_source=effective_source,
                tool_config=tool_config,
                decision=decision,
                workflow=workflow,
            )

        # A host permission hook may still escalate an unmatched call or
        # hand it to the MCP gateway for its own decision.
        if record and (
            decision.action != "allow" or decision.matched or record_unmatched_allow
        ):
            _log_policy_decision_async(
                account_id=account_id,
                tool_name=tool_name,
                action=decision.action,
                rule_description=decision.rule_description,
                tool_args=tool_args,
                user_id=user_id,
                execution_id=execution_id,
                correlation_id=correlation_id,
                extra_details={
                    **(extra_details or {}),
                    "source": decision.audit_source,
                },
            )
        return await finish(decision)

    finally:
        _policy_storage_scope.reset(scope_token)
        _record_policy_denials.reset(denial_token)
        _policy_audit_writes.reset(audit_token)
        _inspected_code.reset(code_token)
        if writes:
            await db.run_sync(_flush_policy_audit, writes)
