"""Service for LLM-powered policy generation.

Generates valid Preloop policy YAML from:
1. Natural-language descriptions (prompt-based)
2. Historical audit-log tool-call patterns (audit-based)

Uses ``litellm`` for provider-agnostic LLM calls so the same code works
with OpenAI, Anthropic, Google, DeepSeek, Qwen, and custom endpoints.

The caller must ensure at least one AI model is configured on the account
before invoking these methods.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence

import litellm
import yaml
from pydantic import ValidationError
from sqlalchemy.orm import Session

from preloop.services.policy.schema import policy_schema
from preloop.models.crud.ai_model import ai_model as crud_ai_model
from preloop.models.crud.audit_log import crud_audit_log
from preloop.models.models.ai_model import AIModel
from preloop.services.aux_model_retry import call_with_aux_retry
from preloop.services.litellm_routing import to_litellm_model
from preloop.services.model_credentials import (
    build_aux_kwargs,
    check_reasoning_model_empty_content,
    resolve_model_call_credentials,
)
from preloop.services.inspection_author import (
    SPLIT,
    InspectionDraft,
    compile_inspection,
    is_executor,
)
from preloop.services.policy import export_current_policy
from preloop.services.policy.loader import invalid_default_settings
from preloop.services.policy.schema import (
    PolicyDocument,
    PolicyMetadata,
    SensitiveDataConfig,
    ToolDefinition,
    ToolCondition,
    is_known_tool_source,
)
from preloop.services.tool_access_intent import (
    Action,
    class_action,
    class_actions,
    classify_tool,
    intent_problem,
)
from preloop.services.rule_draft_review import (
    apply_decisions,
    named_decisions,
    review_decisions,
    tools_by_target,
)
from preloop.services.rule_edit import (
    SCOPED_SYSTEM_PROMPT,
    ExampleCheck,
    _decide,
    EditScope,
    Proposal,
    ProposedRule,
    RuleEditError,
    assemble,
    check_amount_omissions,
    describe_concerned,
    describe_edit,
    edit_scope,
    find_scope_server,
    parse_proposal,
    render_scope_block,
    run_examples,
    same_rule,
    tool_key,
)
from preloop.services.policy_references import (
    ReferenceProblem,
    fill_missing_sources,
    unlisted_argument_warnings,
    ToolInventory,
    build_tool_inventory,
    describe_changes,
    find_reference_problems,
    problems_feedback,
    render_inventory_block,
)

logger = logging.getLogger(__name__)

# Mapping from our provider_name to litellm prefix.
# litellm uses prefixes like "openai/", "anthropic/", etc.

#: ``preloop policy apply`` only accepts the built-in ``defaults``, so the
#: prompts ask the model to leave them out and show this rule for
#: deny-by-default instead, the pattern of
#: docs/guide/examples/production-access/readonly-policy.yaml. The names
#: are placeholders: apply rejects a scope server the account does not
#: have, so a copied placeholder fails instead of matching no call.
SERVER_ALLOWLIST_EXAMPLE = """\
sensitive_data:
  rules:
    - id: <mcp-server-name>-allowlist
      description: Only the listed tools run on <mcp-server-name>.
      "on": [tool.args]
      scope:
        servers: [<mcp-server-name>]
      condition: "!(tool.name in ['<tool-name>', '<other-tool-name>'])"
      action: deny
"""

#: The audit-log prompt's version: tools the logs never show need approval.
UNSEEN_TOOLS_APPROVAL_EXAMPLE = """\
approval_routes:
  - name: unseen-tool-review
    timeout_seconds: 300
sensitive_data:
  rules:
    - id: <mcp-server-name>-unseen-tools
      description: Tools the logs never show on <mcp-server-name> need approval.
      "on": [tool.args]
      scope:
        servers: [<mcp-server-name>]
      condition: "!(tool.name in ['<seen-tool-name>', '<other-seen-tool-name>'])"
      action: require_approval
      approval_route: unseen-tool-review
"""

#: Sent only with a CURRENT ACCOUNT CONFIGURATION block. Without one the
#: model cannot see the stored entries.
KEEP_SENSITIVE_DATA_RULE = """
- `preloop policy apply` replaces the whole `sensitive_data` block. Keep
  the account's existing detectors, rules and reference_only entries in
  it."""


class PolicyGenerationError(Exception):
    """Raised when policy generation fails."""


class PolicyReferenceError(PolicyGenerationError):
    """The proposal names servers, tools or arguments the account lacks.

    Attributes:
        problems: What could not be resolved, one entry per reference.
    """

    def __init__(self, problems: List[ReferenceProblem]) -> None:
        self.problems = problems
        super().__init__(
            "The proposal named things this account does not have: "
            + " ".join(p.message for p in problems)
        )


class PolicyNotExpressibleError(PolicyReferenceError):
    """The request depends on something no tool argument carries."""

    def __init__(self, what: str) -> None:
        super().__init__(
            [
                ReferenceProblem(
                    kind="not_expressible",
                    message=f"Not something a rule can check: {what}",
                )
            ]
        )


#: How the model should write a rule on a tool that runs many operations.
GENERIC_TOOL_EXAMPLE = """\
tools:
  - name: <tool-name>
    source: <mcp-server-name>
    approval_route: <existing-route-name>
    conditions:
      - expression: "args.<operation-argument> in ['<OperationA>', '<OperationB>']"
        action: require_approval
        description: <the intent in a few words>
"""


@dataclass
class PromptPlan:
    """What a prompt request read from the database, ready for the model."""

    model: AIModel
    prompt: str
    system_prompt: str
    user_message: str
    inventory: ToolInventory
    current: Optional[PolicyDocument]
    scope: Optional[EditScope] = None
    workflows: List[str] = field(default_factory=list)
    include_current_config: bool = True
    scope_mcp_server_name: Optional[str] = None
    scope_tool_name: Optional[str] = None


class PolicyGenerationService:
    """Generates valid policy YAML using an LLM configured on the account."""

    def __init__(self, db: Session, account_id: str) -> None:
        self.db = db
        self.account_id = account_id
        self._inventory: Optional[ToolInventory] = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def generate_from_prompt(
        self,
        prompt: str,
        *,
        include_current_config: bool = True,
        scope_mcp_server_name: Optional[str] = None,
        scope_tool_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Generate a policy YAML from a natural-language description.

        Args:
            prompt: User's description of the desired policy.
            include_current_config: If True, include the account's current
                policy as context for the LLM. The account's MCP tools and
                their input schemas are always included.
            scope_mcp_server_name: When set, starter-policy generation
                scopes LLM context and raw output to this MCP server.
            scope_tool_name: When set with a server, the request is about
                this one tool.

        Returns:
            ``yaml``, ``warnings``, ``changes``, ``checks`` (example calls
            through the evaluator), ``already`` (plain words when nothing
            would change), ``unchanged_elsewhere`` and ``repairs``.

        Raises:
            PolicyGenerationError: If no model is configured or the LLM
                produces invalid output after retries.
            PolicyReferenceError: If the proposal still names a server, tool
                or argument the account does not have after a retry.
        """
        plan = self.plan_prompt(
            prompt,
            include_current_config=include_current_config,
            scope_mcp_server_name=scope_mcp_server_name,
            scope_tool_name=scope_tool_name,
        )
        return self.finish_prompt(plan, self.run_prompt(plan))

    def plan_prompt(
        self,
        prompt: str,
        *,
        include_current_config: bool = True,
        scope_mcp_server_name: Optional[str] = None,
        scope_tool_name: Optional[str] = None,
    ) -> PromptPlan:
        """Read everything a prompt request needs from the database.

        Runs on the request's thread: sessions are not thread-safe. A request
        about an MCP server the account has is scoped (the model writes only
        the rules the request concerns); anything else uses the
        whole-document author.

        Raises:
            PolicyGenerationError: If no model is configured.
        """
        model = self._resolve_model()
        inventory = self.inventory()
        current = self._current_policy()
        scope = None
        if include_current_config and current is not None:
            scope = edit_scope(
                prompt,
                current,
                inventory,
                scope_server=scope_mcp_server_name,
                scope_tool=scope_tool_name,
            )
        user_message = self._scoped_user_message(
            prompt, scope_mcp_server_name, scope_tool_name
        )
        if scope is not None and current is not None:
            workflows = [w.name for w in current.approval_workflows or []]
            context = render_inventory_block(
                inventory,
                scope_server=scope.server.name if scope.server else None,
                scope_tool=scope_tool_name,
            ) + render_scope_block(current, scope, workflows)
            return PromptPlan(
                model=model,
                prompt=prompt,
                system_prompt=SCOPED_SYSTEM_PROMPT + context,
                user_message=user_message,
                inventory=inventory,
                current=current,
                scope=scope,
                workflows=workflows,
                include_current_config=include_current_config,
                scope_mcp_server_name=scope_mcp_server_name,
                scope_tool_name=scope_tool_name,
            )
        schema_json = json.dumps(policy_schema(), indent=2)
        context_block = ""
        if include_current_config:
            context_block = self._build_context_block(
                prompt, scope_mcp_server_name=scope_mcp_server_name
            )
        context_block += render_inventory_block(
            inventory,
            scope_server=scope_mcp_server_name,
            scope_tool=scope_tool_name,
        )
        return PromptPlan(
            model=model,
            prompt=prompt,
            system_prompt=self._build_system_prompt(schema_json, context_block),
            user_message=user_message,
            inventory=inventory,
            current=current,
            include_current_config=include_current_config,
            scope_mcp_server_name=scope_mcp_server_name,
            scope_tool_name=scope_tool_name,
        )

    def run_prompt(self, plan: PromptPlan) -> Dict[str, Any]:
        """Call the model for a planned request. Safe to run in a thread.

        A scoped request comes back finished; the whole-document author's
        output still needs :meth:`finish_prompt` on the request's thread.
        """
        grounded = self._grounded_edit(plan)
        if grounded is not None:
            return grounded
        if plan.scope is not None and plan.current is not None:
            return self._call_scoped(plan)
        return {
            "yaml": self._call_llm(
                plan.model,
                plan.system_prompt,
                plan.user_message,
                check=self.reference_checker(plan.inventory, plan.current),
            )
        }

    def _grounded_edit(self, plan: PromptPlan) -> dict[str, Any] | None:
        """Expand class requests and scoped inspection intents into checked edits."""
        if not plan.inventory.servers:
            return None
        base = (
            plan.current
            if plan.include_current_config
            else PolicyDocument(metadata=PolicyMetadata(name="Generated Policy"))
        )
        if base is None:
            return None
        server = plan.scope.server if plan.scope else None
        if not server and not plan.include_current_config:
            standalone = edit_scope(
                plan.prompt,
                base,
                plan.inventory,
                scope_server=plan.scope_mcp_server_name,
            )
            server = standalone.server if standalone else None
        if plan.scope_mcp_server_name and not server:
            server = plan.inventory._server(plan.scope_mcp_server_name)
            if not server:
                return None
        actions = class_actions(plan.prompt, server.name if server else "")
        single = (
            plan.scope.tools[0] if plan.scope and len(plan.scope.tools) == 1 else None
        )
        if not actions and not single:
            return None

        def complete(instruction: str) -> str:
            return self._complete(
                plan.model,
                [
                    {"role": "system", "content": instruction},
                    {"role": "user", "content": plan.prompt},
                ],
            )

        scope = EditScope(server=server)
        inspected: dict[tuple[str, str], InspectionDraft] = {}
        rules: list[ProposedRule] = []
        current = {tool_key(t): t for t in base.tools or []}
        entries = [server] if server else plan.inventory.servers.values()
        for entry in entries:
            decisions = entry.class_decisions(actions)
            for tool in entry.tools.values():
                key = (entry.name.lower(), tool.name)
                if plan.scope_tool_name and tool.name != plan.scope_tool_name:
                    continue
                if not actions and key != single:
                    continue
                action = decisions[tool.name]
                if not actions or actions == SPLIT:
                    try:
                        draft = compile_inspection(entry, tool, plan.prompt, complete)
                    except RuleEditError as exc:
                        raise PolicyNotExpressibleError(str(exc)) from exc
                    if draft:
                        # Keep all existing protections, including unconditional holds.
                        scope.tools.append(key)
                        inspected[key] = draft
                        rules.extend(draft.rules)
                        continue
                    if not actions:
                        return None
                    if is_executor(tool):
                        action = "require_approval"
                old = current.get(key)
                if not action:
                    continue
                scope.tools.append(key)
                # Retain argument-specific protections and existing blocks.
                scope.concerned[key] = [
                    i
                    for i, c in enumerate((old.conditions or []) if old else [])
                    if c.enabled
                    and c.expression.strip() == "true"
                    and c.action != "deny"
                ]
                rules.append(
                    ProposedRule(
                        tool.name,
                        entry.name,
                        ToolCondition(expression="true", action=action),
                    )
                )
        if not rules:
            if not actions:
                return None
            raise PolicyGenerationError("No tools match the requested access class.")
        try:
            result = assemble(base, scope, Proposal(rules, {}))
        except RuleEditError as exc:
            raise PolicyGenerationError(str(exc)) from exc
        if not plan.include_current_config and plan.current:
            disabled = {tool_key(t) for t in plan.current.tools or [] if not t.enabled}
            for target in result.document.tools or []:
                if tool_key(target) in disabled:
                    target.enabled = False
        checks = []
        changes = describe_edit(result, plan.inventory)
        if inspected:
            problems = find_reference_problems(result.document, base, plan.inventory)
            if problems:
                raise PolicyReferenceError(problems)
            for key, draft in inspected.items():
                for label, args, expected in draft.samples:
                    check = ExampleCheck(
                        f"{key[1]} · {label}",
                        _decide(base, key, args, plan.inventory),
                        _decide(result.document, key, args, plan.inventory),
                        expected,
                        True,
                    )
                    if not check.ok:
                        raise PolicyNotExpressibleError(
                            f"{check.label} would {check.after} instead of {check.expected}. Review existing rules and inspection settings."
                        )
                    checks.append(check.as_dict())
            for change in changes:
                key = (change["server"].lower(), change["tool"])
                if key in inspected:
                    summaries = {
                        r.condition.expression: r.condition.description
                        for r in inspected[key].rules
                    }
                    for rule in change["rules"]:
                        if rule["new"]:
                            rule["summary"] = summaries[rule["expression"]]
                    change["sentences"] = [
                        r["summary"] for r in change["rules"] if r["new"]
                    ]
        return {
            "yaml": yaml.safe_dump(
                result.document.model_dump(
                    mode="json", exclude_none=True, context="policy_export"
                ),
                sort_keys=False,
            ),
            "_target_servers": [entry.name for entry in entries],
            "_inspected": frozenset(inspected),
            "checks": checks,
            "changes": changes,
            "warnings": result.repairs,
            "unchanged_elsewhere": plan.include_current_config,
            "already": (
                describe_concerned(base, scope, plan.inventory)
                or ["The rules are already present."]
            )
            if result.unchanged
            else None,
        }

    def finish_prompt(self, plan: PromptPlan, result: Dict[str, Any]) -> Dict[str, Any]:
        """Review the final proposal, including model answers from either author."""
        if plan.scope is None and "changes" not in result:
            result = self._finish_document(plan, result)
        scoped = (
            plan.scope.server.name
            if plan.scope and plan.scope.server
            else plan.scope_mcp_server_name
        )
        if not scoped and (not plan.include_current_config or plan.current is None):
            server = find_scope_server(plan.prompt, plan.inventory, None)
            scoped = server.name if server else None
        requested = named_decisions(
            plan.prompt, plan.inventory, scoped, plan.scope_tool_name
        )
        targets = list(result.pop("_target_servers", [scoped] if scoped else []))
        targets.extend(server for server, _ in requested)

        inspected = result.pop("_inspected", frozenset())

        def preview(text: str) -> list[dict[str, Any]]:
            """Use identical coverage and write warnings for either draft."""
            matches = self.tool_matches(
                text,
                plan.inventory,
                plan.current if plan.include_current_config else None,
                plan.prompt,
                target_servers=targets,
                inspected=inspected,
            )
            # A scoped editor can revise a generated Hold or Deny to Allow.
            # Keep this evidence separate from warnings about the original action.
            if plan.scope_mcp_server_name and plan.scope_tool_name:
                server = plan.inventory.servers.get(plan.scope_mcp_server_name)
                tool = server.tools.get(plan.scope_tool_name) if server else None
                if server and tool:
                    for match in matches:
                        if (
                            match["server"] == server.name
                            and match["tool"] == tool.name
                        ):
                            match["allow_warning"] = tool.access.warning
            return matches

        result["tool_matches"] = preview(result["yaml"])
        notices, edits = review_decisions(requested, result, plan.inventory)
        if notices:
            result["deviations"] = notices
        if edits and not inspected:
            document = PolicyDocument.model_validate(yaml.safe_load(result["yaml"]))
            apply_decisions(document, edits, plan.inventory, plan.current)
            text = yaml.safe_dump(
                document.model_dump(
                    mode="json", exclude_none=True, context="policy_export"
                ),
                sort_keys=False,
            )
            try:
                matches = preview(text)
            except PolicyGenerationError:
                # A rejected alternative must not hide a valid original draft.
                return result
            changes = describe_changes(document, plan.current, plan.inventory)
            revised = {
                "yaml": text,
                "tool_matches": matches,
                "changes": changes,
                "warnings": unlisted_argument_warnings(
                    document, plan.current, plan.inventory
                ),
                "unchanged_elsewhere": self._only_described_changes(
                    text, plan.current, changes
                ),
            }
            # A separate policy (e.g. a sensitive-data rule) can still decide
            # the call. Only offer edits that actually correct the preview.
            remaining, unresolved = review_decisions(requested, revised, plan.inventory)
            if not unresolved:
                result["requested_draft"] = {**revised, "deviations": remaining}
        return result

    @staticmethod
    def tool_matches(
        yaml_text: str,
        inventory: ToolInventory,
        current: PolicyDocument | None,
        prompt: str,
        *,
        target_servers: Sequence[str] = (),
        inspected: frozenset[tuple[str, str]] = frozenset(),
    ) -> list[dict[str, Any]]:
        """Preview all tools on each target, including dormant and unchanged rules.

        A disabled tool keeps its enabled flag. Its rules describe what would
        happen on re-enabling it. Only new rules must satisfy the instruction.
        """
        from preloop.services.policy_evaluator import (
            _evaluate_cel_condition_on_bindings,
        )

        document = PolicyDocument.model_validate(yaml.safe_load(yaml_text))

        before = tools_by_target(inventory, current)
        after = tools_by_target(inventory, document)
        targets = {name.lower() for name in target_servers}
        for key in before.keys() | after.keys():
            if before.get(key) != after.get(key):
                server, _ = inventory.find(*key)
                if server:
                    targets.add(server.name.lower())

        matches: list[dict[str, Any]] = []
        expected: dict[str, dict[str, Action | None]] = {}

        def record(
            source: str,
            name: str,
            action: str,
            *,
            new: bool = True,
            conditional: bool = False,
        ) -> None:
            server, tool = inventory.find(source, name)
            source = server.name if server else source
            key = (source.lower(), name)
            entry = after.get(key) or before.get(key)
            access = tool.access if tool else classify_tool(name)
            if new and key not in inspected:
                if conditional and tool and is_executor(tool):
                    raise PolicyNotExpressibleError(
                        "Select the executor and use an active inspection profile. Raw program conditions cannot verify the operation."
                    )
                actions = class_actions(prompt, source)
                if actions and server and tool:
                    if source not in expected:
                        expected[source] = server.class_decisions(actions)
                    incompatible = action != (
                        "require_approval"
                        if actions == SPLIT and is_executor(tool)
                        else expected[source][name]
                    )
                elif actions:
                    incompatible = action != class_action(actions, access.kind)
                else:
                    incompatible = intent_problem(prompt, action, access.kind)
                if incompatible:
                    raise PolicyGenerationError(
                        f"{name} does not match the requested access class. "
                        "Try specifying the tools or actions explicitly."
                    )
            matches.append(
                dict(
                    server=source,
                    tool=name,
                    enabled=entry.enabled if entry else True,
                    shadowed=tool.shadowed if tool else False,
                    action=action,
                    conditional=conditional,
                    write_warning=access.warning if action == "allow" else None,
                )
            )

        previous = (
            current.sensitive_data.rules if current and current.sensitive_data else []
        )
        for rule in document.sensitive_data.rules if document.sensitive_data else []:
            if not rule.enabled or not rule.condition or rule in previous:
                continue
            bindings = re.sub(
                r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""", "", rule.condition
            )
            if re.search(r"\bargs\b", bindings):
                if re.search(r"\btool\b", bindings):
                    raise PolicyGenerationError(
                        "Use separate tool scopes for conditions that also depend on arguments."
                    )
                continue
            initial = len(matches)
            for server in inventory.servers.values():
                for name in server.tools:
                    if not rule.scope.matches(
                        tool_name=name,
                        server_name=server.name,
                        managed_agent_id=next(iter(rule.scope.agents), None),
                    ):
                        continue
                    try:
                        matched = _evaluate_cel_condition_on_bindings(
                            rule.condition,
                            {"tool": {"name": name, "server": server.name}},
                        )
                    except ValueError as exc:
                        raise PolicyGenerationError(
                            "Could not preview the generated tool condition."
                        ) from exc
                    if matched:
                        targets.add(server.name.lower())
                        record(server.name, name, rule.action_value())
            if len(matches) == initial and inventory.servers:
                raise PolicyGenerationError(
                    f"Rule {rule.id} matches no current MCP tools."
                )
        for key, entry in after.items():
            old = before.get(key)
            server, _ = inventory.find(*key)
            if server is None and (entry == old or not entry.enabled):
                continue
            if server and server.name.lower() not in targets:
                continue
            for condition in entry.conditions or []:
                expression = condition.expression.strip().lower()
                if not condition.enabled or expression == "false":
                    continue
                existing = (
                    old
                    and (old.enabled or not entry.enabled)
                    and any(
                        c.enabled and same_rule(condition, c)
                        for c in old.conditions or []
                    )
                )
                record(
                    entry.source,
                    entry.name,
                    str(getattr(condition.action, "value", condition.action)),
                    new=not existing,
                    conditional=expression != "true",
                )
                if expression == "true":
                    break
            if entry.approval_workflow and not any(
                c.enabled for c in entry.conditions or []
            ):
                record(entry.source, entry.name, "require_approval", new=entry != old)

        covered = {(m["server"].lower(), m["tool"]) for m in matches}
        for server in inventory.servers.values():
            if server.name.lower() in targets:
                for name in server.tools:
                    if (server.name.lower(), name) not in covered:
                        record(server.name, name, "unmatched", new=False)
        return matches

    def _finish_document(
        self, plan: PromptPlan, result: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Merge and describe a whole-document answer."""
        yaml_output = result["yaml"]
        if plan.include_current_config:
            yaml_output = self._merge_preserving_unrelated(
                yaml_output,
                plan.prompt,
                scope_mcp_server_name=plan.scope_mcp_server_name,
            )
        warnings = self._validate_output(yaml_output)
        self.reference_checker(plan.inventory, plan.current)(yaml_output)
        warnings += self.argument_warnings(yaml_output, plan.inventory, plan.current)
        changes = self.describe(yaml_output, plan.inventory, plan.current)
        return {
            "yaml": yaml_output,
            "warnings": warnings,
            "changes": changes,
            "unchanged_elsewhere": self._only_described_changes(
                yaml_output, plan.current, changes
            ),
            "checks": [],
            "already": None,
            "repairs": [],
        }

    @staticmethod
    def _only_described_changes(
        yaml_text: str,
        current: Optional[PolicyDocument],
        changes: List[Dict[str, Any]],
    ) -> bool:
        """True when the document differs from ``current`` only in ``changes``."""
        if current is None:
            return False
        try:
            document = PolicyDocument(**(yaml.safe_load(yaml_text) or {}))
        except Exception:
            return False
        described = {((c.get("server") or "").lower(), c.get("tool")) for c in changes}
        if document.model_dump(
            mode="json", exclude_none=True, exclude={"tools"}
        ) != current.model_dump(mode="json", exclude_none=True, exclude={"tools"}):
            return False
        after = {tool_key(t): t for t in document.tools or []}
        for tool in current.tools or []:
            key = tool_key(tool)
            if key in described:
                continue
            if key not in after or after[key].model_dump(
                mode="json", exclude_none=True
            ) != tool.model_dump(mode="json", exclude_none=True):
                return False
        return True

    def _call_scoped(self, plan: PromptPlan) -> Dict[str, Any]:
        """Ask the model for the concerned rules only and assemble the edit.

        Two attempts: a proposal that names unknown tools or arguments, or
        whose example calls do not come out as the model said they would, is
        sent back once with the reason.

        Raises:
            PolicyNotExpressibleError: The request cannot be checked by a rule.
            PolicyReferenceError: Unknown tools or arguments after the retry.
            PolicyGenerationError: Any other failure after the retry.
        """
        assert plan.scope is not None and plan.current is not None
        scope, current = plan.scope, plan.current
        messages: List[Dict[str, str]] = [
            {"role": "system", "content": plan.system_prompt},
            {"role": "user", "content": plan.user_message},
        ]
        for attempt in range(2):
            raw = self._complete(plan.model, messages)
            unsupported = re.match(r"\s*UNSUPPORTED:\s*(.+)", raw, re.S)
            if unsupported:
                raise PolicyNotExpressibleError(
                    unsupported.group(1).strip().splitlines()[0][:300]
                )
            try:
                proposal = parse_proposal(self._extract_yaml(raw), scope)
                if plan.scope_tool_name:
                    # This editor can submit one condition, never a tool default.
                    for rule in proposal.rules:
                        destination = rule.approval_workflow
                        rule.approval_workflow = None
                        if destination and rule.condition.action == "require_approval":
                            if destination not in plan.workflows:
                                raise RuleEditError("Unknown approval route.")
                            rule.condition.approval_workflow = destination
                result = assemble(current, scope, proposal, plan.workflows)
                problems = find_reference_problems(
                    result.document, current, plan.inventory
                )
                if problems:
                    raise PolicyReferenceError(problems)
                for (source, tool), conditions in result.added.items():
                    server, _ = plan.inventory.find(source, tool)
                    if server:
                        check_amount_omissions(server, tool, conditions)
                checks = run_examples(
                    current, result.document, scope, proposal.expected, result
                )
                wrong = [c for c in checks if not c.ok]
                if wrong:
                    raise RuleEditError(
                        "Under the real evaluation order (first match wins) "
                        + "; ".join(
                            f'"{c.label}" would {c.after}, not {c.expected}'
                            for c in wrong
                        )
                        + ". Fix the rules or their expected outcomes."
                    )
            except (RuleEditError, PolicyReferenceError) as exc:
                if attempt == 0:
                    feedback = str(exc)
                    if isinstance(exc, PolicyReferenceError):
                        feedback = problems_feedback(exc.problems, plan.inventory)
                    messages.append({"role": "assistant", "content": raw})
                    messages.append(
                        {
                            "role": "user",
                            "content": f"{feedback}\n\nOutput ONLY the corrected YAML.",
                        }
                    )
                    continue
                if isinstance(exc, PolicyReferenceError):
                    raise
                raise PolicyGenerationError(
                    f"The suggestion did not hold up, so it was not shown: {exc}"
                ) from exc
            yaml_output = yaml.dump(
                result.document.model_dump(
                    mode="json", exclude_none=True, context="policy_export"
                ),
                default_flow_style=False,
                sort_keys=False,
            )
            already = (
                describe_concerned(current, scope, plan.inventory)
                if result.unchanged
                else None
            )
            return {
                "yaml": yaml_output,
                "warnings": unlisted_argument_warnings(
                    result.document, current, plan.inventory
                ),
                "changes": []
                if result.unchanged
                else describe_edit(result, plan.inventory),
                "unchanged_elsewhere": True,
                "checks": [c.as_dict() for c in checks],
                "already": already,
                "repairs": result.repairs,
            }
        raise PolicyGenerationError("Failed to generate a rule after 2 attempts")

    def _complete(self, model: AIModel, messages: List[Dict[str, str]]) -> str:
        """One chat completion with the account's model; returns the text."""
        kwargs = build_aux_kwargs(
            model,
            resolve_model_call_credentials(model, db=self.db),
            call_site_kwargs={
                "model": self._to_litellm_model(model),
                "messages": messages,
                "temperature": 0.2,
                "max_tokens": 4096,
            },
        )
        try:
            response = call_with_aux_retry(
                lambda: litellm.completion(**kwargs),
                operation_name="policy_generation",
                provider=getattr(model, "provider_name", None),
            )
            check_reasoning_model_empty_content(response)
        except Exception as exc:
            raise PolicyGenerationError(f"LLM call failed: {exc}") from exc
        return response.choices[0].message.content or ""

    # ------------------------------------------------------------------
    # References to the account's real tools
    # ------------------------------------------------------------------

    def inventory(self) -> ToolInventory:
        """The account's MCP tools, read once per service instance."""
        if self._inventory is None:
            self._inventory = build_tool_inventory(
                self.db, self.account_id, include_shadowed=True
            )
        return self._inventory

    def _current_policy(self) -> Optional[PolicyDocument]:
        """The account's current policy, or ``None`` when it cannot be read."""
        try:
            return export_current_policy(
                self.db,
                account_id=self.account_id,
                policy_name="(current configuration)",
            )
        except Exception as exc:
            logger.warning("Could not export current policy: %s", type(exc).__name__)
            return None

    @staticmethod
    def _scoped_user_message(
        prompt: str,
        scope_mcp_server_name: Optional[str],
        scope_tool_name: Optional[str],
    ) -> str:
        """Prefix the user's words with the server or tool they started from."""
        if scope_mcp_server_name and scope_tool_name:
            return (
                f"(This request is about tool `{scope_tool_name}` on MCP server "
                f"`{scope_mcp_server_name}`.)\n{prompt}"
            )
        if scope_mcp_server_name:
            return (
                f"(This request is about MCP server `{scope_mcp_server_name}`.)"
                f"\n{prompt}"
            )
        return prompt

    @staticmethod
    def reference_checker(
        inventory: ToolInventory, current: Optional[PolicyDocument]
    ) -> Callable[[str], None]:
        """Check tool references and catalog amount semantics in generated YAML.

        Args:
            inventory: The account's MCP tool inventory.
            current: The current policy; unchanged tools are not checked.

        Returns:
            A callable taking policy YAML. It raises :class:`PolicyReferenceError`
            for unresolved references and :class:`PolicyGenerationError` for an
            unsafe amount threshold.
        """
        existing = {
            tool_key(tool): tool.conditions or []
            for tool in (current.tools or [] if current else [])
        }

        def _check(yaml_text: str) -> None:
            try:
                document = PolicyDocument(**(yaml.safe_load(yaml_text) or {}))
            except Exception:
                return
            problems = find_reference_problems(document, current, inventory)
            if problems:
                raise PolicyReferenceError(problems)
            for tool in document.tools or []:
                key = tool_key(tool)
                server, _ = inventory.find(*key)
                if server is None:
                    continue
                added = [
                    condition
                    for condition in tool.conditions or []
                    if not any(
                        same_rule(condition, old) for old in existing.get(key, [])
                    )
                ]
                try:
                    check_amount_omissions(server, tool.name, added)
                except RuleEditError as exc:
                    raise PolicyGenerationError(str(exc)) from exc

        return _check

    @staticmethod
    def describe(
        yaml_text: str,
        inventory: ToolInventory,
        current: Optional[PolicyDocument],
    ) -> List[Dict[str, Any]]:
        """Plain-words description of what a proposal changes on MCP tools."""
        try:
            document = PolicyDocument(**(yaml.safe_load(yaml_text) or {}))
        except Exception:
            return []
        return describe_changes(document, current, inventory)

    @staticmethod
    def argument_warnings(
        yaml_text: str,
        inventory: ToolInventory,
        current: Optional[PolicyDocument],
    ) -> List[str]:
        """Warnings for conditions on keys the tool's schema does not list."""
        try:
            document = PolicyDocument(**(yaml.safe_load(yaml_text) or {}))
        except Exception:
            return []
        return unlisted_argument_warnings(document, current, inventory)

    def generate_from_audit_logs(
        self,
        *,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        audit_logs_json: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Generate a policy that reflects historical tool-call patterns.

        Analyses tool-call audit logs and produces a policy that:
        - **Allows** calls that fall within observed norms.
        - **Requires approval** for calls outside those norms.

        The LLM is used to interpret the patterns and generate natural
        conditions/expressions.

        Args:
            start_date: Only consider logs after this date (optional).
            end_date: Only consider logs before this date (optional).
            audit_logs_json: Raw JSON dump of audit logs to use instead of
                querying the database (optional).

        Returns:
            ``{"yaml": "<valid policy YAML>", "warnings": [...]}``

        Raises:
            PolicyGenerationError: If no model is configured, no logs
                found, or the LLM produces invalid output.
        """
        model = self._resolve_model()

        if audit_logs_json:
            summary = self._summarise_external_logs(audit_logs_json)
        else:
            summary = self._summarise_account_logs(start_date, end_date)

        if not summary:
            raise PolicyGenerationError(
                "No tool-call audit logs found for the specified criteria. "
                "Run some MCP tool calls first, then retry."
            )

        schema_json = json.dumps(policy_schema(), indent=2)
        context_block = self._build_context_block()

        system_prompt = self._build_audit_system_prompt(schema_json, context_block)

        yaml_output = self._call_llm(model, system_prompt, summary)
        # The audit summary asks to remove nothing, so put back everything
        # configured that the model left out.
        yaml_output = self._merge_preserving_unrelated(yaml_output, "")
        warnings = self._validate_output(yaml_output)

        return {"yaml": yaml_output, "warnings": warnings}

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _resolve_model(self) -> AIModel:
        """Pick the best AI model for the account.

        Priority:
        1. Default model for the account (is_default=True)
        2. Most recently added model
        3. Raise if none found
        """
        # Try default first
        default = crud_ai_model.get_default_active_model(
            self.db, account_id=self.account_id
        )
        if default:
            return default

        # Fall back to most recently created
        all_models = crud_ai_model.get_by_account(self.db, account_id=self.account_id)
        if not all_models:
            raise PolicyGenerationError(
                "No AI models configured on your account. "
                "Add a default model at /console/ai-models before "
                "generating policies."
            )

        # Most recently created
        return sorted(all_models, key=lambda m: m.created_at, reverse=True)[0]

    _REMOVAL_RE = re.compile(r"\b(remove|delete|drop|without)\b", re.IGNORECASE)

    def _starter_policy_server_name(
        self,
        prompt: str,
        scope_mcp_server_name: Optional[str] = None,
    ) -> Optional[str]:
        """Return the MCP server a whole-document request is scoped to, if any.

        Only an explicit ``scope_mcp_server_name`` from the API scopes a
        request; the prompt text is not read for a server name.
        """
        if scope_mcp_server_name and scope_mcp_server_name.strip():
            return scope_mcp_server_name.strip()
        return None

    @staticmethod
    def _source_belongs_to_mcp_server(source: str, server_name: str) -> bool:
        """True when a tool source is the named MCP server, not a native type."""
        source_lower = (source or "").lower()
        if is_known_tool_source(source_lower):
            return False
        return source_lower == server_name.lower()

    @classmethod
    def _raw_tool_belongs_to_mcp_server(
        cls, tool: Dict[str, Any], server_name: str
    ) -> bool:
        """True when a raw YAML tool mapping belongs to the named MCP server."""
        return cls._source_belongs_to_mcp_server(
            str(tool.get("source") or ""), server_name
        )

    @classmethod
    def _tool_belongs_to_mcp_server(
        cls, tool: ToolDefinition, server_name: str
    ) -> bool:
        """True when a policy tool is scoped to the named MCP server.

        Exported MCP tools use the server name as ``source``. Known ToolSource
        values (builtin, mcp, http, agent) are never a specific server.
        """
        return cls._source_belongs_to_mcp_server(tool.source or "", server_name)

    def _scope_tools_to_starter_server(
        self,
        tools: Optional[Sequence[ToolDefinition]],
        prompt: str,
        scope_mcp_server_name: Optional[str] = None,
    ) -> Optional[List[ToolDefinition]]:
        """Keep only the target MCP server's tools for a starter-policy prompt."""
        server_name = self._starter_policy_server_name(prompt, scope_mcp_server_name)
        if not server_name:
            return list(tools) if tools else None
        scoped = [
            tool
            for tool in (tools or [])
            if self._tool_belongs_to_mcp_server(tool, server_name)
        ]
        return scoped or None

    def _prompt_asks_to_drop(self, prompt: str, name: str) -> bool:
        """True when the prompt names this item and asks to remove it."""
        if not name:
            return False
        lowered = prompt.lower()
        if name.lower() not in lowered:
            return False
        return bool(self._REMOVAL_RE.search(lowered))

    def _merge_preserving_unrelated(
        self,
        generated_yaml: str,
        prompt: str,
        scope_mcp_server_name: Optional[str] = None,
    ) -> str:
        """Restore current items the model omitted unless the prompt drops them.

        The LLM is asked to emit a complete document. When it drops unrelated
        tools, workflows, MCP servers, model_io rules or ``sensitive_data``
        entries, put them back so an edit cannot silently wipe the rest of
        the policy.

        Starter-policy generation still filters the raw LLM tools list to the
        target MCP server so ``source: agent`` rows never land in the parsed
        document. The merge then restores *all* current tools so
        ``/policies/diff`` only reports the target server's changes.
        """
        try:
            generated_data = yaml.safe_load(generated_yaml)
            if not isinstance(generated_data, dict):
                return generated_yaml
        except yaml.YAMLError:
            return generated_yaml

        starter_server = self._starter_policy_server_name(prompt, scope_mcp_server_name)
        scoped_generated_yaml = False
        if starter_server and isinstance(generated_data.get("tools"), list):
            original_tools = generated_data["tools"]
            generated_data["tools"] = [
                tool
                for tool in original_tools
                if isinstance(tool, dict)
                and self._raw_tool_belongs_to_mcp_server(tool, starter_server)
            ] or None
            scoped_generated_yaml = generated_data["tools"] != original_tools

        try:
            generated = PolicyDocument(**generated_data)
        except Exception:
            return generated_yaml

        try:
            current = export_current_policy(
                self.db,
                account_id=self.account_id,
                policy_name="(current configuration)",
            )
        except Exception as exc:
            logger.warning(
                "Could not export current policy for merge: %s", type(exc).__name__
            )
            if not starter_server:
                return generated_yaml
            generated.tools = self._scope_tools_to_starter_server(
                generated.tools, prompt, scope_mcp_server_name
            )
            return yaml.dump(
                generated.model_dump(
                    mode="json", exclude_none=True, context="policy_export"
                ),
                default_flow_style=False,
                sort_keys=False,
            )

        restored = False

        def _restore(
            current_items: Optional[Sequence[Any]],
            generated_items: Optional[List[Any]],
            key_fn,
        ) -> List[Any]:
            nonlocal restored
            merged = list(generated_items or [])
            seen = {key_fn(item) for item in merged}
            for item in current_items or []:
                key = key_fn(item)
                if key in seen:
                    continue
                label = key[-1] if isinstance(key, tuple) else key
                if self._prompt_asks_to_drop(prompt, str(label)):
                    continue
                merged.append(item)
                restored = True
            return merged

        generated.mcp_servers = (
            _restore(
                current.mcp_servers,
                generated.mcp_servers,
                lambda item: item.name,
            )
            or None
        )
        generated.approval_workflows = (
            _restore(
                current.approval_workflows,
                generated.approval_workflows,
                lambda item: item.name,
            )
            or None
        )
        if starter_server:
            filtered_generated = self._scope_tools_to_starter_server(
                generated.tools, prompt, scope_mcp_server_name
            )
            generated.tools = (
                _restore(
                    current.tools,
                    filtered_generated,
                    lambda item: (item.source, item.name),
                )
                or None
            )
        else:
            generated.tools = (
                _restore(
                    current.tools,
                    generated.tools,
                    lambda item: (item.source, item.name),
                )
                or None
            )
        generated.model_io = (
            _restore(
                current.model_io,
                generated.model_io,
                lambda item: item.id,
            )
            or None
        )
        # Apply replaces the stored sensitive_data block with a generated
        # one. A document without the block keeps the stored one.
        if generated.sensitive_data is not None and current.sensitive_data is not None:
            merged_sensitive_data = self._merge_sensitive_data(
                current.sensitive_data, generated.sensitive_data, _restore
            )
            if merged_sensitive_data != generated.sensitive_data:
                restored = True
            generated.sensitive_data = merged_sensitive_data

        if not restored and not scoped_generated_yaml:
            return generated_yaml

        return yaml.dump(
            generated.model_dump(
                mode="json", exclude_none=True, context="policy_export"
            ),
            default_flow_style=False,
            sort_keys=False,
        )

    @staticmethod
    def _merge_sensitive_data(
        current: SensitiveDataConfig,
        generated: SensitiveDataConfig,
        restore: Callable[..., List[Any]],
    ) -> SensitiveDataConfig:
        """Add the stored ``sensitive_data`` entries the generated block lacks.

        Rules and reference_only entries match by id, custom patterns and
        keyword lists by name. A detector setting the model did not write
        keeps its stored value. ``restore`` is the merge's list helper, so
        an entry the prompt asks to drop stays out.
        """
        detectors = generated.detectors
        if detectors is None:
            detectors = current.detectors
        elif current.detectors is not None:
            unwritten = {
                field: getattr(current.detectors, field)
                for field in type(current.detectors).model_fields
                if field not in detectors.model_fields_set
            }
            detectors = detectors.model_copy(
                update={
                    **unwritten,
                    "custom_patterns": restore(
                        current.detectors.custom_patterns,
                        detectors.custom_patterns,
                        lambda item: item.name,
                    ),
                    "keywords": restore(
                        current.detectors.keywords,
                        detectors.keywords,
                        lambda item: item.name,
                    ),
                }
            )
        return generated.model_copy(
            update={
                "detectors": detectors,
                "rules": restore(current.rules, generated.rules, lambda item: item.id),
                "reference_only": restore(
                    current.reference_only,
                    generated.reference_only,
                    lambda item: item.id,
                ),
            }
        )

    def _build_context_block(
        self,
        prompt: str = "",
        scope_mcp_server_name: Optional[str] = None,
    ) -> str:
        """Export the account's current policy config as YAML context.

        The output is structured so the LLM knows it should preserve
        existing items (MCP servers, approval routes, tools with rules)
        and only add or modify what the user's prompt requests.

        A starter-policy prompt for one MCP server only includes that
        server's tools so native (agent) tools and other servers are not
        copied into the suggestion.
        """
        try:
            current = export_current_policy(
                self.db,
                account_id=self.account_id,
                policy_name="(current configuration)",
            )
            if self._starter_policy_server_name(prompt, scope_mcp_server_name):
                current.tools = self._scope_tools_to_starter_server(
                    current.tools, prompt, scope_mcp_server_name
                )
            current_yaml = yaml.dump(
                current.model_dump(
                    mode="json", exclude_none=True, context="policy_export"
                ),
                default_flow_style=False,
                sort_keys=False,
            )

            # Count existing items for the annotation
            n_servers = len(current.mcp_servers or [])
            n_policies = len(current.approval_workflows or [])
            n_tools = len(current.tools or [])
            n_model_io = len(current.model_io or [])

            header_lines = [
                "\n\n--- CURRENT ACCOUNT CONFIGURATION ---",
                (
                    f"The account currently has {n_servers} MCP server(s), "
                    f"{n_policies} approval routes, {n_tools} tool "
                    f"configuration(s), and {n_model_io} model I/O rule(s)."
                ),
                "",
                (
                    "IMPORTANT: This is an edit of the current policy. You MUST "
                    "keep the items below unless the user's prompt explicitly "
                    "asks to remove them. Reference existing "
                    "approval_routes by name instead of creating "
                    "duplicates. Carry forward existing tool conditions, "
                    "model_io rules, MCP servers, and routes that are "
                    "compatible with the user's request."
                ),
                "",
            ]

            return (
                "\n".join(header_lines)
                + current_yaml
                + "--- END CURRENT CONFIGURATION ---\n"
            )
        except Exception as exc:
            logger.warning("Could not export current config: %s", type(exc).__name__)
            return ""

    def _build_system_prompt(self, schema_json: str, context_block: str) -> str:
        keep_sensitive_data = KEEP_SENSITIVE_DATA_RULE if context_block else ""
        return f"""\
You are an expert at generating Preloop access-policy YAML files.

Given the JSON schema below and the user's description, produce a
complete, valid policy YAML document. Output ONLY the raw YAML.
No markdown fences, no explanation.

### RULES
- The YAML MUST conform to the following JSON Schema.
- Use `version: "1.0"`.
- Every `approval_route` referenced by a tool or model_io rule MUST
  be defined in `approval_routes`.
- Prefer `condition_type: simple` unless the description clearly
  requires CEL capabilities (contains, startsWith, regex, etc.).
- If the user mentions specific people or teams, include them in
  `approver_users` / `approver_teams`.
- If the user describes async behaviour, set `async_approval: true`.
- If the user mentions justification, set `justification: required`.
- Fill in sensible `timeout_seconds` (default 300).
- `defaults.unknown_tools` governs unmatched MCP calls: allow (the
  backward-compatible default), deny, or require_approval. For require_approval,
  set `defaults.default_approval_route` to a defined route name.
  Native tools retain the client decision. Do not set scoped defaults.
  `require_approval_for_new_tools: true` approves each unmatched MCP route once;
  it also requires a defined `defaults.default_approval_route`.
- To deny every tool on an MCP server except a list, add a
  `sensitive_data` rule scoped to that server whose CEL `condition` is
  true for any tool not on the list, as in the example below. Replace
  `<mcp-server-name>` with a server name from the CURRENT ACCOUNT
  CONFIGURATION block or the user's description, and the tool
  placeholders with that server's tool names. `preloop policy apply`
  rejects a scope server the account does not have. Quote the "on" key:
  YAML reads a bare on as true.{keep_sensitive_data}
- Model input/output rules live under `model_io` with target
  `model.request` or `model.response`. Actions are allow, deny, or
  require_approval. Detector attributes include pii.found,
  injection.score, and moderation.flagged.

### TOOLS AND ARGUMENTS MUST EXIST
- An entry under `tools` for an MCP tool MUST use a tool name and
  `source` (server name) listed under "MCP TOOLS THIS ACCOUNT HAS". Never
  invent a tool name. A proposal naming any other tool is rejected.
- Conditions may only read `args.<name>` paths that the tool's input
  schema lists. Inside an object argument without listed properties any
  nested path is allowed.
- Some servers expose one generic tool for many operations (for example
  a "write" tool that takes an operation id). To govern one kind of
  operation, add a condition on the operation argument, as in the example
  below, instead of a new tool. When a "Known intent" line matches the
  request, use its condition exactly.
- A tool rule with conditions only affects calls that match a condition;
  other calls keep their current behaviour. Do not add a catch-all
  condition unless the user asks for it.
- For approvals, reference an existing approval route by name (the
  default one when the user does not name one). Put it in the tool's
  `approval_route`.
- Give each new condition a short `description` in plain words.
- Never invent an argument. A condition may read a key inside an object
  argument without listed properties only when the tool's description or
  a Known intent says calls send it.
- If the request depends on something no argument carries (time of day,
  weekday, someone's mood, facts outside the call), output only one line:
  `UNSUPPORTED: <what cannot be checked, in a few words>` and no YAML.

### EXAMPLE: APPROVAL FOR ONE OPERATION OF A GENERIC TOOL
```yaml
{GENERIC_TOOL_EXAMPLE}```

### REUSE EXISTING CONFIGURATION
If a "CURRENT ACCOUNT CONFIGURATION" block is provided below, you MUST
follow these rules:
1. Preserve existing MCP servers. Include them unchanged in
   `mcp_servers` unless the user says to remove or replace one.
2. Reuse existing approval routes. If the account already has
   suitable approval routes, reference them by name instead of
   creating new ones. Only create a new route when no existing one
   satisfies the request.
3. Keep existing tool rules. For tools already configured with access
   rules or conditions, carry those rules forward unless they
   directly conflict with the user's prompt.
4. Keep existing model_io rules. Add or edit only what the user asked
   for. Do not drop unrelated model I/O rules.
5. Merge, do not replace. Add new tool or model_io entries for items
   not yet covered, but do not drop existing configurations.
6. Preserve enabled/disabled state. If an existing tool or rule is
   disabled, keep it disabled unless the user asks otherwise.

### EXAMPLE: ONLY LISTED TOOLS ON ONE MCP SERVER
```yaml
{SERVER_ALLOWLIST_EXAMPLE}```

### EXAMPLE: DENY UNMATCHED MCP TOOLS ACCOUNT-WIDE
```yaml
defaults:
  unknown_tools: deny
```

### JSON SCHEMA
```json
{schema_json}
```
{context_block}
"""

    def _build_audit_system_prompt(self, schema_json: str, context_block: str) -> str:
        keep_sensitive_data = KEEP_SENSITIVE_DATA_RULE if context_block else ""
        return f"""\
You are an expert at generating Preloop access-policy YAML files.

The user will provide a summary of historical MCP tool-call data
(tool names, argument patterns, value ranges, frequencies).  Your job
is to produce a policy that:

1. **Allows** tool calls that fall within the observed norms without
   requiring approval.
2. **Requires approval** for calls that go significantly beyond those
   norms (unusual arguments, large values, rare tools, etc.).
3. Uses sensible thresholds based on the observed data (e.g. if the
   maximum observed payment amount was $500, require approval for
   amounts > $500).

Output ONLY the raw YAML. No fences, no explanation.

### RULES
- The YAML MUST conform to the following JSON Schema.
- Use `version: "1.0"`.
- Every `approval_route` referenced MUST be defined.
- Prefer `condition_type: simple` for straightforward conditions.
- `defaults.unknown_tools` governs unmatched MCP calls: allow (the
  backward-compatible default), deny, or require_approval. For require_approval,
  set `defaults.default_approval_route` to a defined route name.
  Native tools retain the client decision. Do not set scoped defaults.
  `require_approval_for_new_tools: true` approves each unmatched MCP route once;
  it also requires a defined `defaults.default_approval_route`.
- To require approval for tools the logs never show, add a
  `sensitive_data` rule like the example below. Its condition lists the
  tools seen in the logs, its action is `require_approval`, and its
  `approval_route` is defined (reuse an existing one when it fits).
  Add one rule per MCP server and replace `<mcp-server-name>` with a
  server name from the CURRENT ACCOUNT CONFIGURATION block.
  `preloop policy apply` rejects a scope server the account does not
  have. Quote the "on" key: YAML reads a bare on as true.{keep_sensitive_data}

### REUSE EXISTING CONFIGURATION
If a "CURRENT ACCOUNT CONFIGURATION" block is provided below:
1. **Reuse existing approval routes** by name when they fit. Only
   create new ones when the audit patterns require different behaviour.
2. **Keep existing MCP servers** unchanged in the output.
3. **Merge with existing tool configs** — add or tighten rules based
   on the audit data, but preserve existing rules that don't conflict.
4. **Do not drop** tools, servers, or policies already configured.

### EXAMPLE: APPROVAL FOR TOOLS THE LOGS NEVER SHOW
```yaml
{UNSEEN_TOOLS_APPROVAL_EXAMPLE}```

### EXAMPLE: DENY UNMATCHED MCP TOOLS ACCOUNT-WIDE
```yaml
defaults:
  unknown_tools: deny
```

### JSON SCHEMA
```json
{schema_json}
```
{context_block}
"""

    def _call_llm(
        self,
        model: AIModel,
        system_prompt: str,
        user_message: str,
        check: Optional[Callable[[str], None]] = None,
    ) -> str:
        """Call the LLM and extract YAML from the response.

        Makes up to 2 attempts; the second attempt includes validation
        errors from the first.

        Args:
            model: The account model to call.
            system_prompt: System prompt.
            user_message: The user's request.
            check: Optional extra validation, such as the reference check.
                It raises ``PolicyGenerationError`` to trigger the retry.

        Returns:
            The YAML text.

        Raises:
            PolicyGenerationError: If both attempts fail validation.
        """
        litellm_model = self._to_litellm_model(model)
        creds_kwargs = resolve_model_call_credentials(model, db=self.db)

        call_site_kwargs: Dict[str, Any] = {
            "model": litellm_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "temperature": 0.2,
            "max_tokens": 8192,
        }
        kwargs = build_aux_kwargs(
            model, creds_kwargs, call_site_kwargs=call_site_kwargs
        )

        for attempt in range(2):
            try:
                response = call_with_aux_retry(
                    lambda: litellm.completion(**kwargs),
                    operation_name="policy_generation",
                    provider=getattr(model, "provider_name", None),
                )
                check_reasoning_model_empty_content(response)
                raw = response.choices[0].message.content or ""
                unsupported = re.match(r"\s*UNSUPPORTED:\s*(.+)", raw, re.S)
                if unsupported:
                    raise PolicyNotExpressibleError(
                        unsupported.group(1).strip().splitlines()[0][:300]
                    )
                yaml_text = self._extract_yaml(raw)
                if self._inventory is not None:
                    yaml_text = fill_missing_sources(yaml_text, self._inventory)

                # Quick-validate
                self._validate_output(yaml_text)
                if check is not None:
                    check(yaml_text)
                return yaml_text

            except PolicyNotExpressibleError:
                raise
            except PolicyGenerationError as pge:
                if attempt == 0:
                    # Retry with error feedback
                    feedback = str(pge)
                    if isinstance(pge, PolicyReferenceError) and self._inventory:
                        feedback = problems_feedback(pge.problems, self._inventory)
                    kwargs["messages"].append({"role": "assistant", "content": raw})
                    kwargs["messages"].append(
                        {
                            "role": "user",
                            "content": (
                                f"The YAML you produced has validation "
                                f"errors:\n{feedback}\n\nPlease fix them and "
                                f"output ONLY the corrected YAML."
                            ),
                        }
                    )
                    continue
                raise
            except Exception as exc:
                raise PolicyGenerationError(f"LLM call failed: {exc}") from exc

        # Should not reach here, but just in case
        raise PolicyGenerationError("Failed to generate valid policy after 2 attempts")

    @staticmethod
    def _to_litellm_model(model: AIModel) -> str:
        """Convert our AIModel to a litellm model string."""
        return to_litellm_model(model)

    @staticmethod
    def _extract_yaml(raw: str) -> str:
        """Strip markdown fences if the LLM wrapped the output."""
        text = raw.strip()
        if text.startswith("```"):
            # Remove opening fence
            first_newline = text.index("\n")
            text = text[first_newline + 1 :]
        if text.endswith("```"):
            text = text[: text.rfind("```")]
        return text.strip()

    @staticmethod
    def _validate_output(yaml_text: str) -> List[str]:
        """Parse YAML and validate against PolicyDocument schema.

        Returns a list of non-fatal warnings.  Raises
        ``PolicyGenerationError`` if the YAML is invalid.
        """
        warnings: List[str] = []

        try:
            data = yaml.safe_load(yaml_text)
        except yaml.YAMLError as exc:
            raise PolicyGenerationError(
                f"Generated output is not valid YAML: {exc}"
            ) from exc

        if not isinstance(data, dict):
            raise PolicyGenerationError("Generated output is not a YAML mapping.")

        try:
            document = PolicyDocument(**data)
        except ValidationError as exc:
            errors = "; ".join(f"{e['loc']}: {e['msg']}" for e in exc.errors())
            raise PolicyGenerationError(
                f"Generated policy has schema errors: {errors}"
            ) from exc

        if document.defaults is not None:
            unsupported = invalid_default_settings(
                document.defaults, {w.name for w in document.approval_workflows or []}
            )
            if unsupported:
                raise PolicyGenerationError(
                    "Generated policy sets defaults that `preloop policy apply` "
                    f"rejects: {'; '.join(unsupported)}. Leave out `defaults`. "
                    "To deny the tools an MCP server does not list, use a "
                    "sensitive_data rule scoped to that server with a CEL "
                    "condition."
                )

        return warnings

    # ------------------------------------------------------------------
    # Audit-log summarisation
    # ------------------------------------------------------------------

    def _summarise_account_logs(
        self,
        start_date: Optional[datetime],
        end_date: Optional[datetime],
    ) -> str:
        """Query tool_call audit logs and produce a summary for the LLM."""
        logs = crud_audit_log.get_by_account(
            self.db,
            account_id=self.account_id,
            action="tool_call",
            start_date=start_date,
            end_date=end_date,
            limit=5000,
        )

        if not logs:
            return ""

        return self._format_log_summary(logs)

    def _summarise_external_logs(self, raw_json: str) -> str:
        """Parse user-provided audit-log JSON and produce a summary."""
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise PolicyGenerationError(f"Invalid audit-log JSON: {exc}") from exc

        if not isinstance(data, list):
            raise PolicyGenerationError(
                "audit_logs_json must be a JSON array of log entries"
            )

        if not data:
            return ""

        return self._format_external_log_summary(data)

    @staticmethod
    def _format_log_summary(logs: list) -> str:
        """Build a concise summary of tool-call patterns from DB records."""
        tool_stats: Dict[str, Dict[str, Any]] = {}

        for log in logs:
            details = log.details or {}
            tool_name = details.get("tool_name", "unknown")
            # Tool-call audit rows store the arguments as ``tool_args``.
            args = details.get("tool_args", details.get("arguments", {}))

            if tool_name not in tool_stats:
                tool_stats[tool_name] = {
                    "count": 0,
                    "statuses": {},
                    "arg_samples": [],
                    "numeric_ranges": {},
                }

            stats = tool_stats[tool_name]
            stats["count"] += 1

            # Track statuses
            s = log.status or "unknown"
            stats["statuses"][s] = stats["statuses"].get(s, 0) + 1

            # Collect arg samples (up to 10)
            if len(stats["arg_samples"]) < 10 and args:
                stats["arg_samples"].append(args)

            # Track numeric ranges
            if isinstance(args, dict):
                for k, v in args.items():
                    try:
                        num_val = float(v)
                        if k not in stats["numeric_ranges"]:
                            stats["numeric_ranges"][k] = {
                                "min": num_val,
                                "max": num_val,
                            }
                        else:
                            stats["numeric_ranges"][k]["min"] = min(
                                stats["numeric_ranges"][k]["min"], num_val
                            )
                            stats["numeric_ranges"][k]["max"] = max(
                                stats["numeric_ranges"][k]["max"], num_val
                            )
                    except (TypeError, ValueError):
                        # Argument value is not numeric; skip range tracking for this field.
                        pass

        lines = [f"Tool-call audit log summary ({len(logs)} total calls):\n"]
        for tool, stats in sorted(tool_stats.items()):
            lines.append(f"\n## Tool: {tool}")
            lines.append(f"  Calls: {stats['count']}")
            lines.append(f"  Statuses: {stats['statuses']}")
            if stats["numeric_ranges"]:
                lines.append(f"  Numeric ranges: {stats['numeric_ranges']}")
            if stats["arg_samples"]:
                lines.append(f"  Sample args ({len(stats['arg_samples'])} samples):")
                for sample in stats["arg_samples"][:5]:
                    lines.append(f"    - {json.dumps(sample)}")

        return "\n".join(lines)

    @staticmethod
    def _format_external_log_summary(data: list) -> str:
        """Build a summary from user-provided log entries."""
        # Just pass through a truncated JSON representation
        # so the LLM can interpret any format
        truncated = data[:200]  # Limit to 200 entries
        return (
            f"External audit log dump ({len(data)} entries, "
            f"showing first {len(truncated)}):\n\n"
            + json.dumps(truncated, indent=2, default=str)
        )
