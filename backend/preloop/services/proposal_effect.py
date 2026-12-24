"""Review evidence for the affected callers, rules and approval routes."""

from collections import defaultdict
from typing import Any

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_managed_agent
from preloop.models.crud.access_request import digest
from preloop.services import console_rules as rules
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
RANK = {"allowed": 0, "approval_required": 1, "blocked": 2}
DECISION = {"allow": "Allow", "deny": "Deny", "require_approval": "Ask"}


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
) -> tuple[str, Json]:
    """Bind the same evaluator results and ordered inputs at submission and apply.

    Exclude account timestamps, unrelated tool buckets and route usage counts.
    Empty samples mean unknown arguments, never a replay of a historical call.
    """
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
    if asking:
        if change.member_decides:
            who = caller
        else:
            who = recipient(routing.require(change.workflow_id), caller, False)
    groups: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    evidence = []
    ranks = set()
    routes: set[str] = set()
    if asking:
        routes.add(personal_id if change.member_decides else str(change.workflow_id))
    preview = change.model_copy(update={"samples": [{}]})
    for target in sorted(chosen, key=lambda t: t["id"]):
        name = target["name"]
        scoped = [(c.get("tool_rules") or {}).get(name, []) for c in configs]
        inputs = [
            (
                rows,
                (config.get("tool_enabled_overrides") or {}).get(name),
                config.get("approval_workflow_id"),
                config.get("native_tool_approvals"),
            )
            for config, rows in zip(configs, scoped, strict=True)
        ]
        for rows in scoped:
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
        old = outcome(
            before, caller, personal_id, cadence(behaviors.get(before.get("rule_id")))
        )
        new = outcome(
            after, caller, personal_id, cadence(behaviors.get(after.get("rule_id")))
        )
        if after["outcome"] == "allowed" and after.get("rule_id") == "draft":
            new = "Explicitly allowed"
        groups[target["source_name"], old, new].append(target["upstream"] or name)
        a, b = RANK.get(before["outcome"]), RANK.get(after["outcome"])
        ranks.add(
            "unknown"
            if a is None or b is None
            else "loosens"
            if b < a
            else "tightens"
            if b > a
            else "unknown"
            if b == 1 and old != new
            else "same"
        )
        evidence.append(
            (
                rules.target_revision(target),
                name,
                target["default_enabled"],
                inputs,
                old,
                new,
                [
                    (r.get("rule_id"), (r.get("workflow") or {}).get("id"))
                    for r in (before, after)
                ],
            )
        )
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
        change.model_dump(exclude={"samples", "sample_id"}),
        evidence,
        revisions,
    )
    effect = dict(
        caller=caller,
        decision="Remove"
        if change.remove
        else "Disable"
        if not change.is_enabled
        else DECISION.get(change.action, "Edit"),
        recipient=who,
        cadence=frequency if asking else "",
        condition=change.condition_expression or "true",
        risk=next(
            key for key in ("loosens", "unknown", "tightens", "same") if key in ranks
        ),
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


def tool_outcome(
    tool: ToolDefinition | None, defaults: DefaultsDefinition | None
) -> tuple[str, str, str]:
    """Describe unconditional account rules without guessing missing defaults."""
    if tool is None:
        return "Unknown", "Impact unknown", ""
    if not tool.enabled:
        return "Deny", "Blocked", ""
    for rule in tool.conditions or []:
        if not rule.enabled:
            continue
        if rule.expression.strip() != "true":
            return "Conditional", "Depends on arguments", ""
        if rule.action == "deny":
            return "Deny", "Blocked", ""
        if rule.action == "allow":
            return "Allow", "Explicitly allowed", ""
        route = (
            rule.approval_workflow or tool.approval_workflow or "default approval route"
        )
        return "Ask", f"Ask {route} {cadence(rule.approval_behavior)}", route
    if tool.approval_workflow:
        return (
            "Ask",
            f"Ask {tool.approval_workflow} using route defaults",
            tool.approval_workflow,
        )
    if tool.source not in ("builtin", "agent") and defaults:
        if defaults.unknown_tools == "deny":
            return "Deny", "Blocked by default", ""
        if defaults.unknown_tools == "require_approval":
            default_route = defaults.default_approval_workflow
            if not default_route:
                return "Unknown", "Impact unknown", ""
            return "Ask", f"Ask {default_route} using route defaults", default_route
    return "Allow", "Allowed by default", ""


def tool_effect(live: PolicyDocument, patch: PolicyDocument) -> Json:
    """Group account-level changes separately from caller-specific reviews."""
    prior = {(t.source, t.name): t for t in live.tools or []}
    groups: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    actions, routes, risks = set(), set(), set()
    ranks = {"Allow": 0, "Ask": 1, "Deny": 2}
    for tool in patch.tools or []:
        before, old, _ = tool_outcome(
            prior.get((tool.source, tool.name)), live.defaults
        )
        decision, new, route = tool_outcome(tool, live.defaults)
        actions.add(decision)
        if route:
            routes.add(route)
        if before not in ranks or decision not in ranks:
            risks.add("unknown")
        elif ranks[before] > ranks[decision]:
            risks.add("loosens")
        elif ranks[before] < ranks[decision]:
            risks.add("tightens")
        elif old != new and decision == "Ask":
            risks.add("unknown")
        server = {"agent": "Native tools", "builtin": "Preloop"}.get(
            tool.source, tool.source
        )
        groups[server, old, new].append(tool.upstream_name or tool.name)
    return dict(
        caller="All callers",
        decision=next(iter(actions)) if len(actions) == 1 else "Mixed",
        recipient=", ".join(sorted(routes)),
        cadence="",
        risk=next(
            (k for k in ("loosens", "unknown", "tightens") if k in risks), "same"
        ),
        groups=[
            dict(server=s, before=b, after=a, tools=ts)
            for (s, b, a), ts in groups.items()
        ],
    )
