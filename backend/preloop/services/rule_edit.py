"""Minimal edits for the plain-language rule author.

A request such as "refunds over 50 dollars need approval" concerns some of
the account's tool rules and not others. This module decides which, in code:

1. ``edit_scope`` picks the tools and the existing rules a request concerns:
   same server and tool, and an overlapping condition (the catalog intent the
   request names, such as the refund operation ids). A request that names no
   known intent concerns every rule of the server's tools in scope.
2. The model only writes the replacement for those rules (``parse_proposal``).
3. ``assemble`` carries every other rule over unchanged and in place, drops a
   proposed rule that rewrites an unrelated one (a repair the result
   records), and ``check_unrelated_kept`` proves the result.
4. ``run_examples`` evaluates the catalog's example calls against the
   current and the proposed rule sets with the real evaluator, so the preview
   can show what the rules would do and the service can reject a result that
   does not mean what the model said it means.
5. ``describe_edit`` says in plain words what changes, including a narrowed
   or widened rule ("refunds up to 50.00 no longer need approval").
"""

from __future__ import annotations

import copy
import re
import uuid
from dataclasses import dataclass, field
from functools import partial
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yaml

from preloop.route_fields import normalize_fields
from preloop.services.mcp_catalog import CatalogAmount, CatalogHint
from preloop.services.policy.schema import (
    ConditionAction,
    PolicyDocument,
    ToolCondition,
    ToolDefinition,
    is_known_tool_source,
)
from preloop.services.policy_references import (
    InventoryServer,
    ToolInventory,
    describe_rule,
    split_guarded_amount,
)

#: ``args.x in [...]`` or ``args.x == value`` inside a condition.
_IN_RE = re.compile(r"args\.([\w.]+)\s+in\s+\[([^\]]*)\]")
_EQ_RE = re.compile(r"args\.([\w.]+)\s*==\s*([^&|)]+)")

#: Order comparison on a money argument, one ``&&`` part of a condition.
_AMOUNT_RE = re.compile(r"^args\.([\w.]+)\s*(>=|<=|>|<)\s*(-?\d+(?:\.\d+)?)$")

#: Plain verbs for actions, used in "refunds ... no longer need approval".
_VERBS = {
    "require_approval": "need approval",
    "deny": "are blocked",
    "allow": "run without approval",
}

#: Outcome words for the "Checked against" list.
OUTCOME_WORDS = {
    "allow": "runs",
    "require_approval": "waits for approval",
    "deny": "is blocked",
}

ToolKey = Tuple[str, str]

#: How strict an action is; a rule may not shadow a stricter kept rule.
_STRICTNESS = {"allow": 0, "require_approval": 1, "deny": 2}


class RuleEditError(Exception):
    """A proposal that cannot be shown as a minimal edit."""


# ----------------------------------------------------------------------
# Scope: which existing rules a request concerns
# ----------------------------------------------------------------------


@dataclass
class EditScope:
    """The tools and existing rules a request concerns.

    Attributes:
        server: The MCP server the request is about, when one is known.
        tools: Tool keys ``(source lower, name)`` in scope, in order.
        concerned: For each tool in scope, indexes of its current conditions
            the request concerns.
        hints: Catalog intents the request names.
        broad: True when the request names no known intent, so every rule of
            the tools in scope is concerned except blocks.
    """

    server: Optional[InventoryServer]
    tools: List[ToolKey] = field(default_factory=list)
    concerned: Dict[ToolKey, List[int]] = field(default_factory=dict)
    hints: List[CatalogHint] = field(default_factory=list)
    broad: bool = False


def tool_key(tool: ToolDefinition) -> ToolKey:
    """Key that identifies a tool entry across policy documents."""
    return ((tool.source or "").lower(), tool.name)


def _values_in(expression: str) -> Dict[str, set]:
    """Map each ``args.`` path an expression tests by value to those values."""
    found: Dict[str, set] = {}
    for path, raw in _IN_RE.findall(expression or ""):
        values = {v.strip().strip("'\"") for v in raw.split(",") if v.strip()}
        found.setdefault(path, set()).update(values)
    for path, raw in _EQ_RE.findall(expression or ""):
        found.setdefault(path, set()).add(raw.strip().strip("'\""))
    return found


def _hint_values(hint: CatalogHint) -> set:
    if hint.values:
        return {str(v) for v in hint.values}
    equals = hint.equals
    return {"true" if equals is True else "false" if equals is False else str(equals)}


def concerns(expression: str, hints: Sequence[CatalogHint]) -> bool:
    """True when a condition tests one of the hints' argument values."""
    tested = _values_in(expression)
    for hint in hints:
        values = tested.get(hint.argument)
        if values and values & _hint_values(hint):
            return True
    return False


#: Requests about something other than MCP tool calls.
_NOT_MCP_RE = re.compile(
    r"\b(shell|bash|command|terminal|file|files|web ?fetch|"
    r"model (request|response|input|output)|prompt|pii|sensitive|secret|"
    r"redact|default|unknown tools?|unlisted)\b",
    re.IGNORECASE,
)


def _names(name: str, text: str) -> bool:
    """True when ``name`` is a word in ``text``, not part of a host name."""
    return bool(re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-]|\.\w)", text))


def find_scope_server(
    prompt: str, inventory: ToolInventory, scope_server: Optional[str]
) -> Optional[InventoryServer]:
    """Resolve the server named or selected for a description."""
    if scope_server:
        return inventory._server(scope_server)
    if _NOT_MCP_RE.search(prompt):
        # About native tools, model traffic, sensitive data or defaults: the
        # whole-document author handles those, even when a server is named
        # (for example a shell command that calls api.stripe.com).
        return None
    lowered = prompt.lower()
    named = [s for s in inventory.servers.values() if _names(s.name.lower(), lowered)]
    if not named:
        named = [
            s
            for s in inventory.servers.values()
            if _names(s.display_name.lower(), lowered)
        ]
    if len(named) == 1:
        return named[0]
    hinted = [
        s
        for s in inventory.servers.values()
        if s.catalog and any(h.mentioned_in(prompt) for h in s.catalog.hints)
    ]
    return hinted[0] if len(hinted) == 1 else None


def edit_scope(
    prompt: str,
    current: PolicyDocument,
    inventory: ToolInventory,
    *,
    scope_server: Optional[str] = None,
    scope_tool: Optional[str] = None,
) -> Optional[EditScope]:
    """Decide which tools and existing rules a request concerns.

    Args:
        prompt: The request in the user's words.
        current: The account's current policy.
        inventory: The account's MCP tools.
        scope_server: The server the request started from, when known.
        scope_tool: The tool the request started from, when known.

    Returns:
        The scope, or ``None`` when the request names no MCP server the
        account has (the caller then uses the whole-document author).
    """
    server = find_scope_server(prompt, inventory, scope_server)
    if server is None:
        return None
    hints = [
        h
        for h in (server.catalog.hints if server.catalog else [])
        if h.mentioned_in(prompt)
    ]
    if scope_tool:
        names = [scope_tool]
    elif hints:
        names = []
        for hint in hints:
            for exposed, inventory_tool in server.tools.items():
                if inventory_tool.upstream_name == hint.tool and exposed not in names:
                    names.append(exposed)
    else:
        names = list(server.tools)
    scope = EditScope(
        server=server,
        tools=[(server.name.lower(), name) for name in names],
        hints=hints,
        broad=not hints,
    )
    by_key = {tool_key(t): t for t in current.tools or []}
    for key in scope.tools:
        tool = by_key.get(key)
        conditions = (tool.conditions or []) if tool else []
        # A broad request ("ask me before they change anything") does not
        # lift an existing block: blocks stay first and keep winning. A
        # request that names the blocked intent can still change it.
        scope.concerned[key] = [
            index
            for index, condition in enumerate(conditions)
            if (scope.broad and _action(condition) != "deny")
            or (not scope.broad and concerns(condition.expression, hints))
        ]
    return scope


# ----------------------------------------------------------------------
# Model output
# ----------------------------------------------------------------------


@dataclass
class ProposedRule:
    """One rule the model wrote."""

    tool: str
    source: str
    condition: ToolCondition
    approval_workflow: Optional[str] = None


@dataclass
class Proposal:
    """What the model returned for a scoped request."""

    rules: List[ProposedRule]
    expected: Dict[str, str]


def parse_proposal(text: str, scope: EditScope) -> Proposal:
    """Parse the model's YAML answer for a scoped request.

    Args:
        text: YAML with ``rules`` (tool, expression, action, description,
            approval_workflow) and ``expected`` (example label to action).
        scope: The request's scope; a rule without ``source`` gets its server.

    Returns:
        The parsed proposal.

    Raises:
        RuleEditError: If the answer is not that shape.
    """
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise RuleEditError("The answer is not valid YAML.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
        raise RuleEditError("The answer must be a mapping with a `rules` list.")
    default_source = scope.server.name if scope.server else "mcp"
    rules: List[ProposedRule] = []
    for index, item in enumerate(data.get("rules") or []):
        if not isinstance(item, dict) or not item.get("tool"):
            raise RuleEditError(f"rules[{index}] needs `tool` and `expression`.")
        expression = str(item.get("expression") or "true").strip()
        action = str(item.get("action", "require_approval"))
        if action not in _STRICTNESS:
            raise RuleEditError(
                f"rules[{index}].action must be allow, require_approval or deny."
            )
        try:
            item = normalize_fields(item, {"approval_workflow"})
            condition = ToolCondition(
                expression=expression,
                action=action,
                description=item.get("description"),
            )
        except Exception as exc:
            raise RuleEditError(f"rules[{index}] is not a valid rule: {exc}") from exc
        rules.append(
            ProposedRule(
                tool=str(item["tool"]),
                source=str(item.get("source") or default_source),
                condition=condition,
                approval_workflow=item.get("approval_workflow"),
            )
        )
    expected_raw = data.get("expected") or {}
    if not isinstance(expected_raw, dict):
        raise RuleEditError("`expected` must map example labels to actions.")
    expected = {str(k): str(v) for k, v in expected_raw.items()}
    for label, action in expected.items():
        if action not in OUTCOME_WORDS:
            raise RuleEditError(
                f'expected["{label}"] must be allow, require_approval or deny.'
            )
    return Proposal(rules=rules, expected=expected)


# ----------------------------------------------------------------------
# Assembly and the difference check
# ----------------------------------------------------------------------


def _action(condition: ToolCondition) -> str:
    return str(getattr(condition.action, "value", condition.action))


def same_rule(a: ToolCondition, b: ToolCondition) -> bool:
    """Compare the expression and action independently of rule metadata."""
    return " ".join(a.expression.split()) == " ".join(b.expression.split()) and (
        _action(a) == _action(b)
    )


def _same_test(a: ToolCondition, b: ToolCondition) -> bool:
    return " ".join(a.expression.split()) == " ".join(b.expression.split())


@dataclass
class EditResult:
    """A proposal assembled into a whole policy document.

    Attributes:
        document: The current policy with the edit applied.
        repairs: What the code put back that the model had rewritten.
        removed: Per tool, the concerned rules the edit replaces.
        added: Per tool, the rules the edit writes.
        unchanged: True when the document equals the current policy.
    """

    document: PolicyDocument
    repairs: List[str] = field(default_factory=list)
    removed: Dict[ToolKey, List[ToolCondition]] = field(default_factory=dict)
    added: Dict[ToolKey, List[ToolCondition]] = field(default_factory=dict)
    unchanged: bool = False


def _insert_new(conditions: List[ToolCondition], new: ToolCondition) -> None:
    """Insert a rule that replaces nothing where its action keeps its meaning.

    The first matching rule wins, so a block goes first, an approval goes
    before the first rule that lets calls run, and a rule that lets calls
    run goes last (an earlier approval or block for the same call stays).
    """
    action = _action(new)
    if action == "deny":
        conditions.insert(0, new)
        return
    if action == "require_approval":
        for index, existing in enumerate(conditions):
            if _action(existing) == "allow":
                conditions.insert(index, new)
                return
    conditions.append(new)


def assemble(
    current: PolicyDocument,
    scope: EditScope,
    proposal: Proposal,
    workflow_names: Sequence[str] = (),
) -> EditResult:
    """Apply the proposed rules to the current policy as a minimal edit.

    Concerned rules of each tool in scope are replaced by the proposed rules
    for that tool, at the place of the first concerned rule. Every other
    rule stays where it is. A proposed rule that tests the same thing as an
    unconcerned rule is dropped and recorded as a repair, so the model cannot
    rewrite a rule the request is not about.

    Args:
        current: The account's current policy.
        scope: The request's scope.
        proposal: The model's rules.
        workflow_names: Approval workflows the account has.

    Returns:
        The assembled edit.
    """
    document = current.model_copy(deep=True)
    tools = list(document.tools or [])
    by_key = {tool_key(t): t for t in tools}
    result = EditResult(document=document)

    proposed: Dict[ToolKey, List[ProposedRule]] = {}
    for rule in proposal.rules:
        key = (rule.source.lower(), rule.tool)
        proposed.setdefault(key, []).append(rule)

    real = {
        (server.name.lower(), name)
        for server in ([scope.server] if scope.server else [])
        for name in server.tools
    }
    # A tool the account does not have is left to the reference check, which
    # tells the model the real names; a real tool outside the scope is not
    # this request's to change.
    unknown = [key for key in proposed if key not in scope.tools and key not in real]
    outside = [key for key in proposed if key not in scope.tools and key in real]
    if outside:
        raise RuleEditError(
            "Only change the tools this request is about ("
            + ", ".join(name for _, name in scope.tools)
            + "); the answer also wrote rules for "
            + ", ".join(name for _, name in outside)
            + "."
        )
    source_name = scope.server.name if scope.server else None
    for key in list(scope.tools) + unknown:
        rules = proposed.get(key, [])
        concerned = set(scope.concerned.get(key, []))
        tool = by_key.get(key)
        old = list((tool.conditions or []) if tool else [])
        kept = [c for i, c in enumerate(old) if i not in concerned]
        new: List[ToolCondition] = []
        workflow = None
        for rule in rules:
            clash = next((k for k in kept if _same_test(k, rule.condition)), None)
            if clash is not None:
                if not same_rule(clash, rule.condition):
                    result.repairs.append(
                        f"Kept the rule on {key[1]} for `{clash.expression}` "
                        "unchanged: the request is not about it."
                    )
                continue
            if any(same_rule(n, rule.condition) for n in new):
                continue
            # A concerned rule the answer repeats stays exactly as it was.
            original = next(
                (
                    c
                    for i, c in enumerate(old)
                    if i in concerned and same_rule(c, rule.condition)
                ),
                None,
            )
            new.append(original or rule.condition)
            if rule.approval_workflow and rule.approval_workflow in workflow_names:
                workflow = rule.approval_workflow
        removed = [c for i, c in enumerate(old) if i in concerned]
        if concerned:
            position = min(concerned)
            # First match wins: a new rule must not get ahead of a kept rule
            # that is stricter than it (a block, or an approval when the new
            # rule lets calls run), or it would shadow that rule.
            if new:
                weakest = min(_STRICTNESS[_action(n)] for n in new)
                stricter = [
                    i
                    for i, c in enumerate(old)
                    if i not in concerned and _STRICTNESS[_action(c)] > weakest
                ]
                if stricter:
                    position = max(position, max(stricter) + 1)
            before = [
                c for i, c in enumerate(old) if i < position and i not in concerned
            ]
            after = [
                c for i, c in enumerate(old) if i >= position and i not in concerned
            ]
            final = before + new + after
        else:
            final = list(kept)
            for condition in new:
                _insert_new(final, condition)
        result.removed[key] = [
            c for c in removed if not any(same_rule(c, n) for n in new)
        ]
        result.added[key] = [
            n for n in new if not any(same_rule(n, c) for c in removed)
        ]
        if tool is None:
            if not new:
                continue
            tool = ToolDefinition(
                name=key[1], source=source_name or rules[0].source, conditions=final
            )
            if workflow:
                tool.approval_workflow = workflow
            tools.append(tool)
            by_key[key] = tool
            continue
        tool.conditions = final or None
        if workflow and not tool.approval_workflow:
            tool.approval_workflow = workflow
    document.tools = tools or None
    result.unchanged = _dump(document) == _dump(current)
    check_unrelated_kept(current, document, scope)
    return result


def _dump(document: PolicyDocument) -> Any:
    return document.model_dump(mode="json", exclude_none=True)


def check_unrelated_kept(
    current: PolicyDocument, proposed: PolicyDocument, scope: EditScope
) -> None:
    """Raise unless every rule the request does not concern is still there.

    Tools out of scope must be identical. On tools in scope every unconcerned
    rule must appear unchanged and in the same order relative to the others.
    Everything outside ``tools`` must be identical.

    Raises:
        RuleEditError: Naming the first rule that was dropped or changed.
    """
    before = current.model_dump(mode="json", exclude_none=True, exclude={"tools"})
    after = proposed.model_dump(mode="json", exclude_none=True, exclude={"tools"})
    if before != after:
        raise RuleEditError("The proposal changed settings outside tool rules.")
    after_tools = {tool_key(t): t for t in proposed.tools or []}
    for tool in current.tools or []:
        key = tool_key(tool)
        new_tool = after_tools.get(key)
        if new_tool is None:
            raise RuleEditError(f"The proposal dropped the tool {tool.name}.")
        concerned = set(scope.concerned.get(key, [])) if key in scope.tools else set()
        if key not in scope.tools:
            if _tool_dump(tool) != _tool_dump(new_tool):
                raise RuleEditError(f"The proposal changed {tool.name}.")
            continue
        wanted = [c for i, c in enumerate(tool.conditions or []) if i not in concerned]
        # Precedence, not only presence: no new rule may come before a kept
        # rule that is stricter than it.
        after_rules = list(new_tool.conditions or [])
        for index, c in enumerate(after_rules):
            if any(same_rule(c, w) for w in wanted):
                continue
            for later in after_rules[index + 1 :]:
                if any(same_rule(later, w) for w in wanted) and (
                    _STRICTNESS[_action(later)] > _STRICTNESS[_action(c)]
                ):
                    raise RuleEditError(
                        f"A new rule on {tool.name} would get ahead of the "
                        f"stricter rule `{later.expression}`."
                    )
        position = 0
        remaining = list(new_tool.conditions or [])
        for condition in wanted:
            while position < len(remaining) and not same_rule(
                remaining[position], condition
            ):
                position += 1
            if position == len(remaining):
                raise RuleEditError(
                    f"The proposal dropped or changed the rule on {tool.name} "
                    f"for `{condition.expression}`."
                )
            position += 1


def _tool_dump(tool: ToolDefinition) -> Any:
    return tool.model_dump(mode="json", exclude_none=True)


# ----------------------------------------------------------------------
# Example calls through the real evaluator
# ----------------------------------------------------------------------


def _example_context(
    document: PolicyDocument,
    key: ToolKey,
    args: Dict[str, Any],
    inventory: ToolInventory | None,
) -> Dict[str, Any]:
    """Build inspection bindings from the candidate's actual route, never its args."""
    from preloop.services.code_call_profiles import (
        InspectionProfile,
        inspect_arguments,
        inspection_root,
        resolve_profile,
    )
    from preloop.services.policy_evaluator import EXTRA_BINDINGS_KEY
    from preloop.services.sql_inspection import SQL_TOOLS, sql_profile

    if not inventory:
        return {}
    server, route = inventory.find(*key)
    if not server or not route or route.shadowed:
        return {}
    tool = next((t for t in document.tools or [] if tool_key(t) == key), None)
    if not tool:
        return {}
    # As in the policy loader, a supplied custom_config replaces the route settings.
    settings = tool.custom_config or {}
    name, schema = route.upstream_name, route.input_schema
    profile: InspectionProfile | None
    if (
        name in SQL_TOOLS
        or "sql_inspection" in settings
        or (not settings and route.sql_setting is not None)
    ):
        profile = sql_profile(
            name,
            schema,
            settings.get("sql_inspection") if settings else route.sql_setting,
        )
    else:
        profile = resolve_profile(
            server.url,
            name,
            schema,
            settings.get("code_inspection") if settings else route.inspection_setting,
        )
    binding = inspect_arguments(profile, args)
    if profile is None or binding is None:
        return {}
    return {EXTRA_BINDINGS_KEY: {inspection_root(profile): binding}}


def _decide(
    document: PolicyDocument,
    key: ToolKey,
    args: Dict[str, Any],
    inventory: ToolInventory | None = None,
    *,
    context: Dict[str, Any] | None = None,
) -> str:
    """The action the evaluator takes for one call under ``document``."""
    from preloop.services.policy.loader import _detect_condition_type
    from preloop.services.policy_evaluator import _evaluate_loaded_access_rules

    tool = next((t for t in document.tools or [] if tool_key(t) == key), None)
    if tool is None:
        return "allow"
    if not tool.enabled:
        return "deny"
    rules = [
        SimpleNamespace(
            id=f"rule-{index}",
            is_enabled=True,
            condition_expression=condition.expression,
            condition_type=(
                "cel"
                if str(
                    getattr(condition.condition_type, "value", condition.condition_type)
                )
                == "cel"
                else _detect_condition_type(condition.expression)
            ),
            action=_action(condition),
            approval_workflow_id=None,
            description=condition.description,
            priority=index,
            source_scope=None,
            managed_agent_id=None,
        )
        for index, condition in enumerate(tool.conditions or [])
    ]
    config = SimpleNamespace(
        id=None,
        approval_workflow_id="workflow" if tool.approval_workflow else None,
        is_enabled=True,
    )
    decision = _evaluate_loaded_access_rules(
        rules=rules,
        tool_config=config,
        tool_name=tool.name,
        tool_args=args,
        context=context
        if context is not None
        else _example_context(document, key, args, inventory),
        account_id=uuid.UUID(int=0),
        user_id=None,
        execution_id=None,
        default_workflow_id_for_account="workflow",
        record=False,
    )
    return str(decision[0])


@dataclass
class ExampleCheck:
    """One example call evaluated before and after the edit."""

    label: str
    before: str
    after: str
    expected: str
    #: The request is about this call (it names the call's intent), so the
    #: preview lists it before the calls kept only to show nothing else moved.
    about: bool = False

    @property
    def ok(self) -> bool:
        """True when the proposed rules decide what was expected."""
        return self.after == self.expected

    def as_dict(self) -> Dict[str, Any]:
        """JSON shape for the API."""
        return {
            "label": self.label,
            "before": self.before,
            "outcome": self.after,
            "outcome_text": OUTCOME_WORDS.get(self.after, self.after),
            "expected": self.expected,
            "ok": self.ok,
        }


def check_amount_omissions(
    server: InventoryServer, tool: str, conditions: Sequence[ToolCondition]
) -> None:
    """Require a generated lower bound to cover a qualifying full-amount call.

    The catalog identifies operations where omission means the full amount.
    Test each such call with a value that satisfies the comparison and again
    with the amount omitted. An evaluation error is not an explicit match.
    """
    from preloop.services.policy.loader import _detect_condition_type
    from preloop.services.policy_evaluator import _evaluate_rule_condition

    if server.catalog is None:
        return
    for amount in server.amounts_for(tool):
        examples = [
            e for e in server.catalog.examples if e.label in amount.omission_examples
        ]
        if not examples:
            continue
        comparison = re.compile(
            rf"\bargs\.{re.escape(amount.argument)}\s*(?:>=|>)\s*(-?\d+(?:\.\d+)?)\b"
        )
        for condition in conditions:
            expression = condition.expression
            comparisons = comparison.findall(expression)
            if _action(condition) == "allow" or not comparisons:
                continue
            kind = _detect_condition_type(expression)
            for example in examples:
                for literal in comparisons:
                    value = float(literal) if "." in literal else int(literal)
                    priced = copy.deepcopy(example.args)
                    target = priced
                    *parents, field = amount.argument.split(".")
                    for parent in parents:
                        target = target.setdefault(parent, {})
                    target[field] = value + 1
                    try:
                        covered = _evaluate_rule_condition(expression, kind, priced, {})
                    except ValueError:
                        continue
                    if not covered:
                        continue
                    try:
                        full = _evaluate_rule_condition(
                            expression, kind, example.args, {}
                        )
                    except ValueError:
                        full = False
                    if not full:
                        raise RuleEditError(
                            f'The amount check missed "{example.label}". '
                            f"Cover it when {amount.argument} is absent, by checking "
                            "for a missing amount within the same operation filter."
                        )
                    break


def _touches(
    conditions: Sequence[ToolCondition],
    args: Dict[str, Any],
    context: Dict[str, Any] | None = None,
) -> bool:
    """True when one of ``conditions`` matches the call (or cannot be read)."""
    from preloop.services.policy.loader import _detect_condition_type
    from preloop.services.policy_evaluator import _evaluate_rule_condition

    for condition in conditions:
        try:
            if _evaluate_rule_condition(
                condition.expression,
                _detect_condition_type(condition.expression),
                args,
                context or {},
                action=_action(condition),
            ):
                return True
        except Exception:
            return True
    return False


def concerns_example(scope: EditScope, tool: str, args: Dict[str, Any]) -> bool:
    """True for an example on an editable tool whose intent the user named."""
    source = scope.server.name.lower() if scope.server else "mcp"
    return (source, tool) in scope.tools and (
        scope.broad
        or _touches(
            [
                ToolCondition(expression=h.condition(), action=ConditionAction.DENY)
                for h in scope.hints
            ],
            args,
        )
    )


def run_examples(
    current: PolicyDocument,
    proposed: PolicyDocument,
    scope: EditScope,
    expected: Dict[str, str],
    edit: Optional[EditResult] = None,
) -> List[ExampleCheck]:
    """Evaluate the scope's example calls before and after the edit.

    An example the model gave no expectation for keeps its current outcome
    unless the request is about it (it is one of the intents the request
    names, or the request is broad) and a rule the edit adds or removes
    matches it. A call the request is not about must come out as before.

    Returns:
        One check per example call.
    """
    checks: List[ExampleCheck] = []
    if scope.server is None:
        return checks
    source = scope.server.name.lower()
    inventory = ToolInventory(servers={scope.server.name: scope.server})
    for example in scope.server.examples():
        key = (source, example.tool)
        previous = _example_context(current, key, example.args, inventory)
        candidate = _example_context(proposed, key, example.args, inventory)
        before = _decide(current, key, example.args, context=previous)
        after = _decide(proposed, key, example.args, context=candidate)
        default = before
        about_request = concerns_example(scope, example.tool, example.args)
        if (
            edit is not None
            and about_request
            and (
                _touches(edit.added.get(key, []), example.args, candidate)
                or _touches(edit.removed.get(key, []), example.args, previous)
            )
        ):
            default = after
        checks.append(
            ExampleCheck(
                label=example.label,
                before=before,
                after=after,
                expected=(
                    expected.get(example.label, default) if about_request else before
                ),
                about=about_request,
            )
        )
    # Calls the request is about first, so a rule that blocks cancellations
    # is shown a cancellation before the refunds it leaves alone.
    checks.sort(key=lambda check: not check.about)
    return checks


# ----------------------------------------------------------------------
# Plain words
# ----------------------------------------------------------------------


def _parts(expression: str) -> List[str]:
    return [" ".join(p.split()) for p in expression.split("&&")]


def _amount_part(
    expression: str, amounts: Sequence[CatalogAmount]
) -> Tuple[List[str], Optional[Tuple[str, float, CatalogAmount]]]:
    """Split a condition into its other parts and one money comparison."""
    for amount in amounts:
        guarded = split_guarded_amount(expression, amount)
        if guarded is not None:
            prefix, comparison = guarded
            match = _AMOUNT_RE.fullmatch(comparison)
            assert match is not None
            return _parts(prefix) if prefix else [], (match[2], float(match[3]), amount)
    others: List[str] = []
    found = None
    for part in _parts(expression):
        match = _AMOUNT_RE.match(part)
        amount = (
            next((a for a in amounts if match and a.argument == match.group(1)), None)
            if match
            else None
        )
        if match and amount and found is None:
            found = (match.group(2), float(match.group(3)), amount)
        else:
            others.append(part)
    return others, found


_COMPLEMENT = {">": "up to", ">=": "under", "<": "of at least", "<=": "over"}


def _subject(expression: str, hints: Sequence[CatalogHint]) -> str:
    for hint in hints:
        if concerns(expression, [hint]):
            return hint.plural
    return "calls"


def _change_sentence(
    old: ToolCondition,
    new: ToolCondition,
    hints: Sequence[CatalogHint],
    amounts: Sequence[CatalogAmount],
) -> Optional[str]:
    """Say how ``new`` narrows, widens or changes ``old``, or ``None``."""
    old_rest, old_amount = _amount_part(old.expression, amounts)
    new_rest, new_amount = _amount_part(new.expression, amounts)
    if sorted(old_rest) != sorted(new_rest):
        return None
    subject = _subject(new.expression, hints)
    old_verb = _VERBS[_action(old)]
    new_verb = _VERBS[_action(new)]
    if old_amount is None and new_amount is not None and _action(old) == _action(new):
        operator, value, amount = new_amount
        main = value / amount.minor_units
        return (
            f"Changes: {subject} {_COMPLEMENT[operator]} {main:,.2f} no longer "
            f"{old_verb}."
        )
    if old_amount is not None and new_amount is None and _action(old) == _action(new):
        operator, value, amount = old_amount
        main = value / amount.minor_units
        return (
            f"Changes: {subject} {_COMPLEMENT[operator]} {main:,.2f} now "
            f"{new_verb} too; the rule covers every amount."
        )
    if old_amount == new_amount and _action(old) != _action(new):
        return f"Changes: {subject} now {new_verb} (they {old_verb} until now)."
    if (
        old_amount is not None
        and new_amount is not None
        and old_amount[0] == new_amount[0]
        and _action(old) == _action(new)
    ):
        unit = new_amount[2].minor_units
        return (
            f"Changes: the threshold for {subject} moves from "
            f"{old_amount[1] / unit:,.2f} to {new_amount[1] / unit:,.2f}."
        )
    return None


def _sentence(
    condition: ToolCondition,
    *,
    server_label: str,
    tool_name: str,
    workflow: Optional[str],
    hints: Sequence[CatalogHint],
    amounts: Sequence[CatalogAmount],
) -> str:
    return describe_rule(
        server_label=server_label,
        tool_name=tool_name,
        condition=condition,
        workflow=condition.approval_workflow or workflow,
        hints=hints,
        amounts=amounts,
    )


def default_workflow_name(document: PolicyDocument) -> Optional[str]:
    """The workflow an approval rule without its own uses: the default one."""
    workflows = document.approval_workflows or []
    chosen = next((w for w in workflows if getattr(w, "is_default", False)), None)
    return chosen.name if chosen else None


def describe_edit(result: EditResult, inventory: ToolInventory) -> List[Dict[str, Any]]:
    """Plain-words changes of an assembled edit, one entry per changed tool.

    Returns:
        Entries shaped like ``describe_changes``: server, tool, sentences and
        the tool's rules after the edit.
    """
    changes: List[Dict[str, Any]] = []
    by_key = {tool_key(t): t for t in result.document.tools or []}
    for key in dict.fromkeys(list(result.removed) + list(result.added)):
        removed = result.removed.get(key, [])
        added = result.added.get(key, [])
        if not removed and not added:
            continue
        server, _ = inventory.find(key[0], key[1])
        label = server.name if server else key[0]
        hints = server.hints_for(key[1]) if server else []
        amounts = server.amounts_for(key[1]) if server else []
        tool = by_key.get(key)
        workflow = (tool.approval_workflow if tool else None) or default_workflow_name(
            result.document
        )

        sentence = partial(
            _sentence,
            server_label=label,
            tool_name=key[1],
            workflow=workflow,
            hints=hints,
            amounts=amounts,
        )

        sentences: List[str] = []
        unpaired_old = list(removed)
        for condition in added:
            pair = next(
                (
                    (old, text)
                    for old in unpaired_old
                    if (text := _change_sentence(old, condition, hints, amounts))
                ),
                None,
            )
            if pair:
                unpaired_old.remove(pair[0])
                sentences.append(pair[1])
            sentences.append(sentence(condition))
        prefix = "Replaces: " if added else "No longer: "
        sentences.extend(prefix + sentence(old) for old in unpaired_old)
        rules = [
            {
                "expression": c.expression,
                "action": _action(c),
                "approval_workflow": c.approval_workflow or workflow
                if _action(c) == "require_approval"
                else None,
                "new": any(same_rule(c, a) for a in added),
                "summary": sentence(c),
            }
            for c in (tool.conditions or [] if tool else [])
        ]
        changes.append(
            {
                "server": server.name if server else key[0],
                "server_label": label,
                "tool": key[1],
                "sentences": sentences,
                "rules": rules,
            }
        )
    return changes


def describe_concerned(
    current: PolicyDocument, scope: EditScope, inventory: ToolInventory
) -> List[str]:
    """The concerned rules in plain words, for "This is already the case"."""
    by_key = {tool_key(t): t for t in current.tools or []}
    sentences: List[str] = []
    for key in scope.tools:
        tool = by_key.get(key)
        if tool is None:
            continue
        server, _ = inventory.find(key[0], key[1])
        for index in scope.concerned.get(key, []):
            sentences.append(
                describe_rule(
                    server_label=server.name if server else key[0],
                    tool_name=key[1],
                    condition=(tool.conditions or [])[index],
                    workflow=tool.approval_workflow or default_workflow_name(current),
                    hints=server.hints_for(key[1]) if server else [],
                    amounts=server.amounts_for(key[1]) if server else [],
                )
            )
    return sentences


# ----------------------------------------------------------------------
# Prompt
# ----------------------------------------------------------------------


def _rule_line(condition: ToolCondition) -> str:
    text = f"expression: {condition.expression!r}, action: {_action(condition)}"
    if condition.description:
        text += f", description: {condition.description!r}"
    return text


def render_scope_block(
    current: PolicyDocument, scope: EditScope, workflow_names: Sequence[str]
) -> str:
    """Prompt text: the concerned rules, the kept rules, and example calls."""
    by_key = {tool_key(t): t for t in current.tools or []}
    lines = ["\n--- RULES THIS REQUEST CONCERNS ---"]
    any_concerned = False
    for key in scope.tools:
        tool = by_key.get(key)
        if tool is None:
            continue
        for index in scope.concerned.get(key, []):
            any_concerned = True
            condition = (tool.conditions or [])[index]
            lines.append(f"- tool {key[1]}: {_rule_line(condition)}")
    if not any_concerned:
        lines.append("(none: the request adds new rules)")
    lines.append("--- END RULES THIS REQUEST CONCERNS ---")
    lines.append(
        "\n--- OTHER RULES (kept automatically, first match wins, in order) ---"
    )
    for key in scope.tools:
        tool = by_key.get(key)
        concerned = set(scope.concerned.get(key, []))
        for index, condition in enumerate((tool.conditions or []) if tool else []):
            if index not in concerned:
                lines.append(f"- tool {key[1]}: {_rule_line(condition)}")
    lines.append("--- END OTHER RULES ---")
    examples = scope.server.examples() if scope.server else []
    if examples:
        lines.append("\n--- EXAMPLE CALLS ---")
        for example in examples:
            lines.append(
                f"- {example.label!r}: tool {example.tool}, args {example.args}"
            )
        lines.append("--- END EXAMPLE CALLS ---")
    if workflow_names:
        lines.append(
            "\nApproval workflows: " + ", ".join(workflow_names) + " (use one by name)."
        )
    return "\n".join(lines) + "\n"


SCOPED_SYSTEM_PROMPT = """\
You edit access rules for tools that AI agents call through Preloop.

You get the user's request, the rules it concerns, the other rules (kept
automatically), the tools with their input schemas, and example calls.
Output ONLY YAML of this shape, no fences, no explanation:

rules:
  - tool: <tool name>
    expression: "<condition over args>"
    action: require_approval | deny | allow
    description: <the intent in a few words>
expected:
  "<example call label>": allow | require_approval | deny

### RULES
- `rules` is the complete replacement for the RULES THIS REQUEST CONCERNS:
  repeat a concerned rule unchanged when it should stay, leave it out when
  the request removes it, edit it when the request narrows or widens it
  (for example keep the refund operation filter and add the amount test
  from the catalog). Do NOT repeat OTHER RULES; they are kept as they are.
- When nothing should change, output the concerned rules unchanged.
- Calls no rule matches run without approval, so "smaller ones are fine"
  needs no rule of its own.
- Only use tools and `args.` paths listed under MCP TOOLS THIS ACCOUNT HAS.
  When a "Known intent" line matches, use its condition as the operation
  filter and combine it with any requested amount or other tests using `&&`.
- Conditions use CEL: `args.x in ['A', 'B']`, `&&`, `||`, `>`, `==`.
- `expected` says, for each example call this request decides, what should
  happen to it under the edited rules. Leave out example calls the request
  is not about.
- If the request depends on something no argument carries (time of day,
  weekday, someone's mood, facts outside the call), output only one line:
  `UNSUPPORTED: <what cannot be checked, in a few words>` and no YAML.
"""


def is_mcp_source(source: str) -> bool:
    """True for a server name, false for built-in, agent and HTTP sources."""
    return source.lower() == "mcp" or not is_known_tool_source(source)
