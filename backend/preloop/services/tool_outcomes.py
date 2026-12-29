"""Say what happens when a tool is called, for many tools at once.

Every outcome comes from ``evaluate_policy`` or ``preview_access``, the code
that decides a live call. This module only shares their database reads and puts
the result into words. Two questions are answered:

* ``account_outcomes``: what happens when some agent calls this tool, before
  knowing which one. Conditions and rules for single callers make it
  ``depends``. Tool sets are not part of it, because they belong to a caller.
* ``member_outcomes``: what happens when this member calls it, with their tool
  sets, sign-ins and personal rules.
"""

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from typing import Any, Literal
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import agent_access, crud_account, crud_rest_api
from preloop.services.effective_access import (
    Preview,
    Stage,
    combine_stages,
    condition_phrase,
    every_call,
    open_policy_stage,
    preview_access,
    rest_restriction,
)
from preloop.services.policy_evaluator import evaluate_policy
from preloop.services.policy_reads import PolicyReads
from preloop.services.subject_governance import (
    SUBJECT_TYPES,
    normalize_subject_governance_store,
)

Outcome = Literal["allowed", "approval", "blocked", "depends", "unknown"]
#: ``choose`` offers the three-way control, ``rule`` opens the saved rule.
Control = Literal["choose", "rule", "none"]
OUTCOMES: tuple[Outcome, ...] = (
    "allowed",
    "approval",
    "blocked",
    "depends",
    "unknown",
)
_BY_ACTION: dict[str, Outcome] = {
    "allow": "allowed",
    "require_approval": "approval",
    "deny": "blocked",
}
WORDS: dict[Outcome, str] = {
    "allowed": "allowed",
    "approval": "needs approval",
    "blocked": "blocked",
    "depends": "depends on the call",
    "unknown": "not known",
}
_BY_PREVIEW: dict[str, Outcome] = {
    "allowed": "allowed",
    "approval_required": "approval",
    "blocked": "blocked",
    "indeterminate": "unknown",
}
#: Starts of a conditional rule's sentence: ``Needs approval when ...``.
_CONDITION_WORDS = {action: WORDS[key] for action, key in _BY_ACTION.items()}
NO_ROUTE = "No approval route is set, so these calls are blocked."

CallerRules = Mapping[str, Sequence[Mapping[str, Any]]]


@dataclass(frozen=True)
class ToolOutcome:
    """An outcome, its reason in one line, and how it can be changed."""

    outcome: Outcome
    reason: str
    control: Control = "none"
    rule_id: str | None = None

    def view(self) -> dict[str, Any]:
        """Return the fields a tool row shows."""
        return {
            "outcome": self.outcome,
            "outcome_reason": self.reason,
            "control": self.control,
            "rule_id": self.rule_id,
        }


def has_simple_rules(rules: Sequence[models.ToolAccessRule]) -> bool:
    """Whether one plain choice can replace the saved rules without losing any.

    That is a tool without rules, or with one enabled rule for every call that
    treats attended and unattended calls alike.
    """
    if not rules:
        return True
    return (
        len(rules) == 1
        and rules[0].is_enabled
        and every_call(rules[0].condition_expression)
        and rules[0].approval_behavior != "attended_only"
    )


def reads_for(db: Session, account_id: UUID, rows: Sequence[Any]) -> PolicyReads:
    """Read the rules of these inventory rows once."""
    return PolicyReads.for_tools(
        db,
        account_id,
        [
            (row["source_id"], row["upstream_name"], row["name"])
            for row in rows
            if not row["shared"]
        ],
    )


def _sentence(text: str | None, fallback: str) -> str:
    """Close a rule's own description, or use the plain words."""
    text = " ".join((text or "").split()) or fallback
    return text if text[-1] in ".!?…" else text + "."


def _unavailable(row: Mapping[str, Any]) -> ToolOutcome | None:
    """Name a tool that no caller reaches, whatever the rules say."""
    if row["shared"]:
        return ToolOutcome("unknown", "The parent account decides this tool’s rules.")
    if row["status"] == "disabled":
        return ToolOutcome("blocked", "The server is turned off.")
    if row["status"] != "active":
        return ToolOutcome("blocked", "The last scan of the server failed.")
    if row["shadowed"]:
        return ToolOutcome("blocked", "Another tool with this name is used instead.")
    if not row["is_enabled"]:
        return ToolOutcome("blocked", "The tool is turned off.")
    return None


def _route(
    db: Session,
    account_id: UUID,
    reads: PolicyReads,
    workflow_id: Any,
    show_routes: bool,
) -> str:
    """Name where a held call goes, or say that nobody would get it."""
    label = reads.once(
        ("route", str(workflow_id) if workflow_id else None),
        lambda: agent_access.workflow_label(
            db, account_id, UUID(str(workflow_id)) if workflow_id else None
        ),
    )
    if not label["workflow_id"]:
        return NO_ROUTE
    return f"Goes to {label['workflow_name']}." if show_routes else ""


def _plain_reason(decision: Any, show_rules: bool) -> str:
    """Say which saved setting decided a call that no condition affects.

    A rule's description is free text and can name people or agents, so only
    readers of rules get it.
    """
    source = getattr(decision, "source", None)
    outcome = _BY_ACTION[decision.action]
    if source == "unknown_tools_default":
        if decision.action == "deny" and "unavailable" in decision.rule_description:
            return "The account default asks for approval, but its route is missing."
        return {
            "allowed": "No rule stops it.",
            "approval": "The account asks for approval when no rule matches.",
            "blocked": "The account blocks tools without a rule.",
        }[outcome]
    if source == "registry":
        return {
            "allowed": "It was approved when it was first seen.",
            "approval": "New tools wait for a first approval.",
            "blocked": "It was refused when it was first seen.",
        }[outcome]
    if not decision.matched:
        return "No rule stops it."
    text = (decision.rule_description or "") if show_rules else ""
    if text.startswith("Rule matched:") or text.startswith("Tool has approval"):
        text = ""
    return _sentence(
        text,
        {
            "allowed": "A rule allows every call",
            "approval": "A rule asks for approval",
            "blocked": "A rule blocks every call",
        }[outcome],
    )


def _own_rules(account: models.Account | None) -> dict[str, list[dict[str, Any]]]:
    """Index every enabled caller rule by tool, for evaluation only."""
    store = normalize_subject_governance_store(account.meta_data if account else None)
    index: dict[str, list[dict[str, Any]]] = {}
    for bucket in SUBJECT_TYPES:
        for config in store[bucket].values():
            tools = config.get("tool_rules") if isinstance(config, dict) else None
            for name, rows in tools.items() if isinstance(tools, dict) else ():
                for row in rows if isinstance(rows, list) else ():
                    if (
                        isinstance(row, dict)
                        and row.get("is_enabled", True)
                        and row.get("source") in (None, "", "mcp")
                    ):
                        index.setdefault(name, []).append(row)
    return index


def _with_callers(
    base: ToolOutcome,
    decision: Any,
    rows: Sequence[Mapping[str, Any]],
    visible: Sequence[Mapping[str, Any]],
    show_conditions: bool,
) -> ToolOutcome:
    """Turn a plain outcome into ``depends`` when a caller has another one."""
    if decision.matched and decision.action == "deny":
        # An account refusal also refuses callers with a rule of their own.
        return base

    def differs(row: Mapping[str, Any]) -> bool:
        return base.outcome == "depends" or not (
            every_call(row.get("condition_expression"))
            and _BY_ACTION.get(str(row.get("action"))) == base.outcome
        )

    others = sum(1 for row in rows if differs(row))
    if not others:
        return base
    named = [row for row in visible if row.get("is_enabled") and differs(row)]
    parts = []
    for row in named[:2]:
        text = f"{row['caller']['label']}: {WORDS[_BY_ACTION[row['action']]]}"
        if not every_call(row.get("condition_expression")):
            text += (
                f" when {condition_phrase(str(row['condition_expression']))}"
                if show_conditions
                else " for some calls"
            )
        parts.append(text + ".")
    # Rules of callers this reader may not see are mentioned, never named.
    if others > len(parts):
        parts.append(
            "Other callers have their own rules."
            if named
            else "Some callers have their own rule."
        )
    parts.append(
        base.reason
        if base.outcome == "depends"
        else f"Everyone else: {WORDS[base.outcome]}."
    )
    return ToolOutcome(
        "depends",
        " ".join(parts),
        "rule",
        base.rule_id or (str(named[0]["id"]) if named else None),
    )


def account_outcomes(
    db: Session,
    account_id: UUID,
    rows: Sequence[Mapping[str, Any]],
    *,
    caller_rules: CallerRules | None = None,
    show_conditions: bool = False,
    show_routes: bool = False,
    reads: PolicyReads | None = None,
) -> dict[UUID, ToolOutcome]:
    """Decide these inventory rows for an agent that is not chosen yet.

    Args:
        db: Database session. Nothing is written.
        account_id: Account whose rules apply.
        rows: Rows of ``tool_inventory.inventory`` with ``tools=True``.
        caller_rules: Rules of single callers that the reader may see, by tool.
        show_conditions: Whether the reader may see rules: their conditions,
            descriptions and ids.
        show_routes: Whether the reader may see approval routes.
        reads: Rows already read for these tools.

    Returns:
        One outcome per row id.
    """
    from preloop.services.kill_switch import tools_halted

    reads = reads or reads_for(db, account_id, rows)
    halted = reads.once(("halt",), lambda: tools_halted(db, account_id))
    methods = crud_rest_api.published_methods(
        db, server_ids=list({row["source_id"] for row in rows if not row["shared"]})
    )
    account = reads.once(("account",), lambda: crud_account.get(db, id=account_id))
    own = _own_rules(account)
    found: dict[UUID, ToolOutcome] = {}
    for row in rows:
        refusal = rest_restriction(methods.get(row["source_id"]), row["upstream_name"])
        if halted or refusal:
            found[row["id"]] = ToolOutcome(
                "blocked",
                "Emergency stop blocks tool calls." if halted else str(refusal),
            )
            continue
        gone = _unavailable(row)
        if gone:
            found[row["id"]] = gone
            continue
        trace: list[dict[str, Any]] = []
        call = partial(
            evaluate_policy,
            db,
            tool_name=row["name"],
            tool_args={},
            account_id=account_id,
            server_name=row["source_name"],
            tool_source="mcp",
            mcp_server_id=row["source_id"],
            upstream_name=row["upstream_name"],
            record=False,
            reads=reads,
        )
        decision = call(trace=trace)
        config, saved = reads.tool_rules(row["source_id"], row["upstream_name"])
        control: Control = "choose" if has_simple_rules(saved) else "rule"
        rule_id = next(
            (str(r["id"]) for r in trace if r["matched"]),
            str(saved[0].id) if saved else None,
        )
        opened = open_policy_stage(
            trace,
            decision,
            show_conditions=show_conditions,
            caller_known=False,
            words=_CONDITION_WORDS,
        )
        attended = next(
            (
                r
                for r in saved
                if r.is_enabled and r.approval_behavior == "attended_only"
            ),
            None,
        )
        if opened:
            first = next(r for r in trace if not every_call(r["expression"]))
            text = _sentence(opened[0].detail, "")
            if first is trace[-1] and config is not None:
                # Without arguments this rule decided the sample call, so ask
                # what the rules after it would do.
                order = [str(rule.id) for rule in saved]
                rest = saved[order.index(str(first["id"])) + 1 :]
                after: list[dict[str, Any]] = []
                then = call(
                    trace=after,
                    preview_rules=(config, [rule for rule in rest if rule.is_enabled]),
                )
                text += (
                    " Other calls follow its next rule."
                    if any(not every_call(r["expression"]) for r in after)
                    else f" Otherwise {WORDS[_BY_ACTION[then.action]]}."
                )
            result = ToolOutcome("depends", text, "rule", str(first["id"]))
        elif attended and decision.action == "require_approval":
            result = ToolOutcome(
                "depends",
                "Needs approval when a person is there. Unattended runs are blocked.",
                "rule",
                str(attended.id),
            )
        else:
            reason = _plain_reason(decision, show_conditions)
            if decision.action == "require_approval":
                route = _route(
                    db,
                    account_id,
                    reads,
                    decision.approval_workflow_id,
                    show_routes,
                )
                reason = f"{reason} {route}".strip()
            result = ToolOutcome(_BY_ACTION[decision.action], reason, control, rule_id)
        if row["name"] in own:
            result = _with_callers(
                result,
                decision,
                own[row["name"]],
                (caller_rules or {}).get(row["name"], ()),
                show_conditions,
            )
        found[row["id"]] = result if show_conditions else replace(result, rule_id=None)
    return found


def _member_reason(stage: Stage | None, outcome: Outcome, hide_rule: bool) -> str:
    """Say why in words that need no knowledge of the checks.

    Args:
        stage: The check that decided.
        outcome: What the member gets.
        hide_rule: Whether the check carries a rule's own description, which
            can name people or agents, and the member may not read rules.
    """
    if stage is None:
        return "No rule stops it."
    if stage.key == "tool_set":
        name, _, rest = stage.detail.rpartition(": ")
        if stage.outcome == "unknown":
            return _sentence(rest, "")
        if rest.startswith("Outside selection"):
            return f"Your tool set {name} does not include it."
        if rest.startswith("Read-only"):
            return f"Your tool set {name} only allows reads."
        if rest.startswith("Tool set disabled"):
            return f"Your tool set {name} is turned off."
        if rest.startswith("Private agent"):
            return "This selection belongs to an agent."
        verb = "blocks it" if stage.outcome == "block" else "asks for approval"
        return f"Your tool set {name} {verb}."
    if stage.key == "enabled":
        return "The tool is turned off for you."
    if stage.key == "sensitive_data" and hide_rule and outcome != "unknown":
        return (
            "A sensitive-data rule asks for approval."
            if outcome == "approval"
            else "A sensitive-data rule blocks it."
        )
    if stage.key == "policy" and (
        stage.detail == "Access rule" or (hide_rule and outcome != "unknown")
    ):
        return (
            "An account rule asks for approval."
            if outcome == "approval"
            else "An account rule blocks it."
        )
    return _sentence(stage.detail, "A check decides this call")


def member_outcome(
    preview: Preview, *, show_rules: bool, show_routes: bool
) -> tuple[ToolOutcome, bool]:
    """Read a preview as this member's outcome once they have signed in.

    Args:
        preview: The preview of a call without arguments.
        show_rules: Whether the member may read rule descriptions.
        show_routes: Whether the member may see approval routes.

    Returns:
        The outcome, and whether it only holds after a sign-in of their own.
    """
    waiting = bool(preview.signin) and preview.if_signed_in is not None
    stages = [s for s in preview.stages if not (waiting and s.key == "credential")]
    raw, controlling = combine_stages(stages)
    outcome = _BY_PREVIEW[raw]
    if (
        preview.conditional
        and controlling
        and controlling.key
        in {
            "policy",
            "tool_set",
        }
    ):
        if controlling.key == "policy" or controlling.outcome == "unknown":
            outcome = "depends"
    # An open condition is already written for what the member may see.
    reason = _member_reason(
        controlling, outcome, not show_rules and outcome != "depends"
    )
    if outcome == "approval" and preview.approval_route is not None:
        name = preview.approval_route.get("workflow_name")
        if not name:
            reason += " " + NO_ROUTE
        elif show_routes:
            reason += f" Goes to {name}."
    return ToolOutcome(outcome, reason), waiting


def member_outcomes(
    db: Session,
    user: models.User,
    rows: Sequence[Mapping[str, Any]],
    *,
    show_conditions: bool = False,
    show_routes: bool = False,
) -> dict[UUID, tuple[ToolOutcome, bool]]:
    """Decide these inventory rows for one member, as a live call would.

    Args:
        db: Database session. Nothing is written.
        user: The member who would make the call.
        rows: Rows of ``tool_inventory.inventory`` with ``tools=True``.
        show_conditions: Whether the member may see rule conditions.
        show_routes: Whether the member may see approval routes.

    Returns:
        Per row id, the outcome and whether a sign-in is still missing.
    """
    reads = reads_for(db, user.account_id, rows)
    found: dict[UUID, tuple[ToolOutcome, bool]] = {}
    for row in rows:
        if row["shared"] or row["shadowed"]:
            gone = _unavailable(row)
            assert gone is not None
            found[row["id"]] = (gone, False)
            continue
        found[row["id"]] = member_outcome(
            preview_access(
                db,
                account_id=user.account_id,
                subject_kind="member",
                subject_id=str(user.id),
                tool_id=f"{row['source_id']}/{row['upstream_name']}",
                arguments={},
                arguments_known=False,
                show_conditions=show_conditions,
                condition_words=_CONDITION_WORDS,
                reads=reads,
            ),
            show_rules=show_conditions,
            show_routes=show_routes,
        )
    return found


def count_groups(
    rows: Sequence[Mapping[str, Any]], outcome: Callable[[Any], str]
) -> dict[str, dict[str, int]]:
    """Count outcomes per group of tools, leaving out empty ones."""
    groups: dict[str, Counter[str]] = {}
    for row in rows:
        groups.setdefault(row["kind"], Counter())[outcome(row["id"])] += 1
    return {kind: dict(counts) for kind, counts in groups.items()}
