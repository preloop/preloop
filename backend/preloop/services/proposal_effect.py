"""Review evidence for the affected callers, rules and approval routes."""

import re
from collections import defaultdict
from typing import Any

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_managed_agent
from preloop.models.crud.access_request import digest
from preloop.services import console_rules as rules
from preloop.services.external_approval import uses_external_link
from preloop.services.policy.schema import (
    PolicyDocument,
    ToolDefinition,
    DefaultsDefinition,
)
from preloop.services.policy.defaults import POLICY_DEFAULTS_META_KEY, parse_defaults
from preloop.services.policy.loader import PolicyExportOrigins
from preloop.services.subject_governance import (
    SUBJECT_TYPE_MEMBERS,
    get_account_governance_defaults,
    get_subject_governance,
)

Json = dict[str, Any]
Approval = tuple[str, str | None]  # Route and approval behavior
ToolOutcome = tuple[str, str, Approval | None]
RANK = {"allowed": 0, "approval_required": 1, "blocked": 2}
DECISION = {"allow": "Allow", "deny": "Deny", "require_approval": "Ask"}


def _risk(before: int | None, after: int | None, approval_changed: bool) -> str:
    """Compare access first, then distinguish changes within Ask."""
    if before is None or after is None:
        return "unknown"
    if after < before:
        return "loosens"
    if after > before:
        return "tightens"
    if after == RANK["approval_required"] and approval_changed:
        return "reroutes"
    return "same"


def _overall_risk(risks: set[str]) -> str:
    """Keep warnings and access changes visible in mixed proposals."""
    for risk in ("loosens", "unknown", "tightens", "reroutes"):
        if risk in risks:
            return risk
    return "same"


def cadence(behavior: str | None) -> str:
    """Unset behavior permits remembered approvals under the route defaults."""
    return {"attended_only": "on attended calls only", "every_call": "every call"}.get(
        behavior or "", "using route defaults (remembered approvals may apply)"
    )


def recipient(route: Json, caller: str, personal: bool) -> str:
    """Render the destination without substituting the current reviewer."""
    if personal:
        return caller
    names = route.get("reviewers")
    return f"{names} via {route['name']}" if names else route["name"]


def outcome(result: Json, caller: str, personal_id: str, frequency: str) -> str:
    """Describe only a resolved effective decision."""
    if result["outcome"] == "allowed":
        return "Allowed" if result.get("rule_id") else "Allowed by default"
    if result["outcome"] == "blocked":
        return "Blocked"
    route = result.get("workflow")
    if result["outcome"] == "approval_required" and route:
        who = recipient(route, caller, route["id"] == personal_id)
        return f"Ask {who} {frequency}".strip()
    return "Impact unknown"


def scoped_effect(
    db: Session,
    user: models.User,
    account: models.Account,
    chosen: list[Json],
    change: rules.RuleChange,
    routing: rules.Routing,
    caller: str,
    *,
    patch: Json,
    version: int,
) -> tuple[str, Json]:
    """Build the full preview and bind the inputs that must survive until apply.

    Exclude account timestamps, unrelated tool buckets and route usage counts.
    Empty samples mean unknown arguments, never a replay of a historical call.
    """
    # Unversioned reviews bound display strings and the inventory timestamp.
    # Preserve that exact comparison until those proposals leave the queue.
    if version not in (1, 2, 3):
        raise ValueError("Unknown scoped review version.")
    legacy = version == 1
    scopes = [change.subject]
    owner = change.member_id
    if change.agent_id:
        agent = crud_managed_agent.get_for_account(
            db, account_id=str(account.id), agent_id=str(change.agent_id)
        )
        if not agent:
            raise LookupError("Agent unavailable.")
        owner = agent.owner_user_id
    if change.client_id:
        owner, _ = rules.parse_client_id(change.client_id)
    if owner and not change.member_only:
        scopes.append((SUBJECT_TYPE_MEMBERS, str(owner)))
    configs = [
        get_subject_governance(account.meta_data, subject_type=kind, subject_id=key)
        for kind, key in scopes
    ]
    defaults = get_account_governance_defaults(account.meta_data)
    if not legacy:
        # Model availability and unrelated client preferences do not govern
        # the selected tools.
        fields = ["approval_workflow_id", "justification_mode"]
        if any(t["source"] == "agent" for t in chosen):
            fields.extend(("native_tool_approvals", "claude_code_prompts"))
        defaults = {key: defaults.get(key) for key in fields}
    if any(t["source"] == "mcp" for t in chosen):
        defaults["policy"] = parse_defaults(
            (account.meta_data or {}).get(POLICY_DEFAULTS_META_KEY)
        ).model_dump(mode="json")
    personal_id = str(rules.member_route_id(account.id, owner)) if owner else ""
    frequency = cadence(change.approval_behavior)
    asking = (
        change.action == "require_approval" and not change.remove and change.is_enabled
    )
    who = ""
    caller_approves = False
    routes: set[str] = set()
    if asking:
        if change.member_decides:
            who = caller
            caller_approves = True
            routes.add(personal_id)
        else:
            who = recipient(routing.require(change.workflow_id), caller, False)
            routes.add(str(change.workflow_id))
            if change.member_only and change.workflow_id:
                flow = routing.flows[change.workflow_id]
                caller_approves = (
                    flow.approver_user_ids == [change.member_id]
                    and not flow.approver_team_ids
                    and flow.approval_type != "ai_driven"
                    and flow.approval_mode != "ai_driven"
                    and not uses_external_link(flow)
                )
    groups: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    evidence = []
    risks = set()
    preview = change.model_copy(update={"samples": [{}]})
    # A preview sees the whole ordered list. Its empty sample can start
    # matching a sibling while this proposal waits, even though we append
    # a different condition or edit a different rule by ID.
    condition = (change.condition_expression or "true").strip()
    by_rule = version == 3 and (change.rule_id is not None or condition != "true")
    for target in sorted(chosen, key=lambda t: t["id"]):
        name = target["name"]
        scoped = [(c.get("tool_rules") or {}).get(name, []) for c in configs]
        bound = scoped
        if by_rule:
            if change.rule_id:
                selected = [r for r in scoped[0] if r.get("id") == str(change.rule_id)]
            else:
                selected = [
                    r
                    for r in scoped[0]
                    if (r.get("condition_expression") or "true").strip()
                    in ("true", condition)
                ]
            bound = [selected, *scoped[1:]]
        inputs = [
            (
                rows,
                (config.get("tool_enabled_overrides") or {}).get(name),
                config.get("approval_workflow_id"),
                config.get("native_tool_approvals")
                if legacy or target["source"] == "agent"
                else None,
            )
            for config, rows in zip(configs, bound, strict=True)
        ]
        for rows in bound:
            routes.update(
                str(r["approval_workflow_id"])
                for r in rows
                if r.get("approval_workflow_id")
            )
        routes.update(
            str(r.approval_workflow_id)
            for r in target["rules"]
            if r.approval_workflow_id
        )
        config = target["config"]
        if config and config.approval_workflow_id:
            routes.add(str(config.approval_workflow_id))
        try:
            pair = rules.compare(
                db, user, account, target, preview, routing, include_scoped_match=True
            )[0]
        except LookupError:
            pair = {
                side: {"outcome": "indeterminate"} for side in ("saved", "proposed")
            }
        before, after = pair["saved"], pair["proposed"]
        if by_rule:
            # Bind inherited destinations directly. A sibling Ask must not
            # add its destination to this proposal's revision via the preview.
            for source in [defaults, *configs]:
                if route_id := source.get("approval_workflow_id"):
                    routes.add(str(route_id))
            default_route = defaults.get("policy", {}).get("default_approval_workflow")
            routes.update(
                str(flow.id)
                for flow in routing.flows.values()
                if flow.is_default or flow.name == default_route
            )
        else:
            for result in (before, after):
                if flow := result.get("workflow"):
                    routes.add(flow["id"])
        behaviors = {str(r.id): r.approval_behavior for r in target["rules"]}
        behaviors.update(
            {
                str(r.get("id")): r.get("approval_behavior")
                for rows in scoped
                for r in rows
            }
        )
        behaviors["draft"] = change.approval_behavior
        old_behavior = behaviors.get(before.get("rule_id"))
        new_behavior = behaviors.get(after.get("rule_id"))
        old = outcome(before, caller, personal_id, cadence(old_behavior))
        new = outcome(after, caller, personal_id, cadence(new_behavior))
        if after["outcome"] == "allowed" and after.get("rule_id") == "draft":
            new = "Explicitly allowed"
        groups[target["source_name"], old, new].append(target["upstream"] or name)
        old_id = (before.get("workflow") or {}).get("id")
        new_id = (after.get("workflow") or {}).get("id")
        if after.get("rule_id") != "draft" or after["outcome"] != "approval_required":
            caller_approves = False
        risks.add(
            _risk(
                RANK.get(before["outcome"]),
                RANK.get(after["outcome"]),
                (old_id, old_behavior) != (new_id, new_behavior),
            )
        )
        item: tuple[Any, ...] = (
            rules.target_revision(target, scoped_proposal=not legacy),
            name,
            target["default_enabled"],
            inputs,
        )
        if not by_rule:
            item += (
                old if legacy else (before["outcome"], old_behavior),
                new if legacy else (after["outcome"], new_behavior),
                [(before.get("rule_id"), old_id), (after.get("rule_id"), new_id)],
            )
        evidence.append(item)
    revisions = {
        str(flow.id): routing.describe(flow, include_usage=False)["revision"]
        for flow in routing.flows.values()
        if str(flow.id) in routes
    }
    revision = digest(
        account.id,
        user.id,
        scopes,
        defaults,
        # Hash the submitted fields. Revalidating an old patch can populate
        # defaults for editor fields that did not exist when it was queued.
        {k: v for k, v in patch.items() if k not in ("samples", "sample_id")},
        evidence,
        revisions,
    )
    effect = dict(
        caller=caller,
        caller_approves=caller_approves,
        decision="Remove"
        if change.remove
        else "Disable"
        if not change.is_enabled
        else DECISION.get(change.action, "Edit"),
        recipient=who,
        cadence=frequency if asking else "",
        condition=change.condition_expression or "true",
        description=change.description,
        when=condition_words(condition) if condition != "true" else None,
        risk=_overall_risk(risks),
        groups=[
            dict(server=server, before=old, after=new, tools=tools)
            for (server, old, new), tools in groups.items()
        ],
    )
    return revision, effect


def tool_revision(
    db: Session,
    user: models.User,
    live: PolicyDocument,
    patch: PolicyDocument,
    origins: PolicyExportOrigins,
) -> str:
    """Bind minimal tool upserts to the existing identities and referenced routes."""
    from preloop.api.endpoints.tools import BUILTIN_TOOLS
    from preloop.models.crud import crud_account

    account = crud_account.get(db, id=user.account_id)
    if not account:
        raise ValueError("Account unavailable")
    keys = {(tool.source, tool.name) for tool in patch.tools or []}
    sources = {source for source, _ in keys}
    before = [t for t in live.tools or [] if (t.source, t.name) in keys]
    names = {t.approval_workflow for t in before + list(patch.tools or [])}
    names.update(
        c.approval_workflow
        for t in before + list(patch.tools or [])
        for c in t.conditions or []
    )
    if live.defaults:
        names.add(live.defaults.default_approval_workflow)
    routing = rules.Routing(db, user, account)
    routes = {
        w.name: routing.describe(w, include_usage=False)["revision"]
        for w in routing.flows.values()
        if w.name in names or w.is_default
    }
    inventory = rules.catalogue(db, user, BUILTIN_TOOLS)
    targets = sorted(
        (t["id"], rules.target_revision(t))
        for t in inventory
        if (t["source_name"] if t["source"] == "mcp" else t["source"], t["name"])
        in keys
    )
    return digest(
        sorted((t.source, t.name, t.model_dump(mode="json")) for t in before),
        [
            (
                key,
                origins.tools[key][0],
                [rules.serialize(r) for r in origins.tools[key][1]],
            )
            for key in sorted(keys)
            if key in origins.tools
        ],
        targets,
        sorted(
            (s.name, s.model_dump(mode="json"))
            for s in live.mcp_servers or []
            if s.name in sources
        ),
        live.defaults,
        routes,
        get_account_governance_defaults(account.meta_data),
        [
            s.model_dump(mode="json")
            for s in live.tool_sets or []
            if any((r.server or "builtin", r.tool_name) in keys for r in s.rules)
        ],
    )


def _ask(route: str | None, behavior: str | None = None) -> ToolOutcome:
    """Describe inherited and explicit approvals with the same cadence."""
    if not route:
        return "Unknown", "Impact unknown", None
    return "Ask", f"Ask {route} {cadence(behavior)}", (route, behavior)


def tool_outcome(
    tool: ToolDefinition | None,
    defaults: DefaultsDefinition | None,
    default_route: str | None = None,
) -> ToolOutcome:
    """Describe unconditional account rules without guessing missing defaults."""
    if tool is None:
        return "Unknown", "Impact unknown", None
    if not tool.enabled:
        return "Deny", "Blocked", None
    for rule in tool.conditions or []:
        if not rule.enabled:
            continue
        if rule.expression.strip() != "true":
            return "Conditional", "Depends on arguments", None
        if rule.action == "deny":
            return "Deny", "Blocked", None
        if rule.action == "allow":
            return "Allow", "Explicitly allowed", None
        route = rule.approval_workflow or tool.approval_workflow or default_route
        return _ask(route, rule.approval_behavior)
    if tool.approval_workflow:
        return _ask(tool.approval_workflow)
    if tool.source not in ("builtin", "agent") and defaults:
        if defaults.unknown_tools == "deny":
            return "Deny", "Blocked by default", None
        if defaults.unknown_tools == "require_approval":
            return _ask(defaults.default_approval_workflow)
    return "Allow", "Allowed by default", None


def condition_words(expression: str) -> str:
    """Explain only recognized complete predicates. Leave arbitrary CEL opaque."""
    from preloop.services.policy_references import describe_condition

    text = expression.strip()
    if re.fullmatch(
        r"args\.\w+\s*(?:==|!=|>=?|<=?)\s*(?:-?\d+(?:\.\d+)?|true|false)", text
    ):
        return describe_condition(text)
    # This CEL shape tests substrings anywhere, not a parsed project argument.
    prefix = r'args.command.matches("^\\s*(call\\s+)?'
    suffix = r'\\b")'
    head, sep, tail = text.partition("&&")
    if sep and head.strip().startswith(prefix) and head.strip().endswith(suffix):
        command = head.strip()[len(prefix) : -len(suffix)]
        values = tail.strip()
        if (
            re.fullmatch(r"[a-zA-Z0-9_-]+", command)
            and values.startswith("(")
            and values.endswith(")")
        ):
            parts = values[1:-1].split("||")
            literal = re.compile(r'args\.command\.contains\("([\w.-]+)"\)')
            if all(literal.fullmatch(part.strip()) for part in parts):
                return (
                    f"when the command starts with {command} or call {command} "
                    f"and contains any of the {len(parts)} listed strings"
                )
    return "when the condition matches"


def tool_effect(live: PolicyDocument, patch: PolicyDocument) -> Json:
    """Group account-level changes separately from caller-specific reviews."""
    prior = {(t.source, t.name): t for t in live.tools or []}
    groups: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    actions, routes, risks = set(), set(), set()
    branches = []
    ranks = {"Allow": 0, "Ask": 1, "Deny": 2}
    default_route = next(
        (w.name for w in live.approval_workflows or [] if w.is_default), None
    )
    for tool in patch.tools or []:
        previous = prior.get((tool.source, tool.name))
        # An absent override inherits the default. A one-time MCP approval
        # depends on discovery state that the policy document cannot show.
        if previous is None and (
            tool.source in ("builtin", "agent")
            or not (live.defaults and live.defaults.require_approval_for_new_tools)
        ):
            previous = ToolDefinition(name=tool.name, source=tool.source)
        before, old, old_approval = tool_outcome(previous, live.defaults, default_route)
        decision, new, approval = tool_outcome(tool, live.defaults, default_route)
        actions.add(decision)
        if approval:
            routes.add(approval[0])
        risks.add(
            _risk(ranks.get(before), ranks.get(decision), old_approval != approval)
        )
        server = {"agent": "Native tools", "builtin": "Preloop"}.get(
            tool.source, tool.source
        )
        name = tool.upstream_name or tool.name
        if decision == "Conditional":
            enabled = [rule for rule in tool.conditions or [] if rule.enabled]
            first = enabled[0]
            # A tool route supplies a destination for an Ask rule. With
            # no matching rule the account default governs the call.
            fallback = tool.model_copy(
                update={
                    "conditions": enabled[1:],
                    "approval_workflow": tool.approval_workflow
                    if len(enabled) > 1
                    else None,
                }
            )
            other, otherwise, other_approval = tool_outcome(
                fallback, live.defaults, default_route
            )
            if (
                len(enabled) == 1
                and tool.source not in ("builtin", "agent")
                and (
                    live.defaults is None
                    or live.defaults.require_approval_for_new_tools
                )
            ):
                other, otherwise, other_approval = "Unknown", "Impact unknown", None
            action = DECISION.get(first.action, "Unknown")
            branches.append(
                dict(
                    server=server,
                    tool=name,
                    before=old,
                    action=action,
                    description=first.description or tool.description,
                    condition=first.expression,
                    when=condition_words(first.expression),
                    otherwise=otherwise,
                    other_route=other_approval[0] if other_approval else None,
                )
            )
            risks.add(_risk(ranks.get(before), ranks.get(action), False))
            risks.add(
                _risk(
                    ranks.get(before), ranks.get(other), old_approval != other_approval
                )
            )
        groups[server, old, new].append(name)
    return dict(
        caller="All callers",
        **({"branches": branches} if branches else {}),
        decision=next(iter(actions)) if len(actions) == 1 else "Mixed",
        recipient=", ".join(sorted(routes)),
        cadence="",
        risk=_overall_risk(risks),
        groups=[
            dict(server=s, before=b, after=a, tools=ts)
            for (s, b, a), ts in groups.items()
        ],
    )
