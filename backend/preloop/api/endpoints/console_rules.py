"""Reviewed rule changes, workflow routing and native checks in the new console."""

from collections import Counter
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.api.auth import get_current_active_user
from preloop.api.endpoints.console_navigation import operator_id
from preloop.models import models
from preloop.models.crud import (
    access_request,
    approval_readiness,
    console_preference,
    console_rules as store,
    crud_account,
    crud_approval_workflow,
    crud_managed_agent,
    crud_user,
    oauth_mcp_connection,
    tool_sets,
    tool_inventory,
)
from preloop.models.crud.access_request import digest
from preloop.models.crud.approval_request import seeds_rule
from preloop.models.crud.approval_workflow import stage_member_route
from preloop.models.db.session import get_db_session
from preloop.models.schemas.tool_configuration import (
    ApprovalWorkflowCreate,
    ApprovalWorkflowUpdate,
)
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.route_fields import RouteFields
from preloop.services import console_rules as rules
from preloop.services.account_governance_cache import (
    invalidate_account_governance_cache,
)
from preloop.services.member_scope import can_view_others_work, ensure_can_manage_agent
from preloop.services.subject_governance import (
    SUBJECT_TYPE_MCP_CLIENTS,
    SUBJECT_TYPE_MEMBERS,
    SUBJECT_TYPE_MANAGED_AGENTS,
    normalize_subject_governance_store,
    get_account_governance_defaults,
    get_subject_governance,
    set_subject_governance,
    set_account_governance_defaults,
)
from preloop.utils.audit import log_config_change
from preloop.utils.permissions import user_holds_permission

Database = Annotated[Session, Depends(get_db_session)]
User = Annotated[models.User, Depends(get_current_active_user)]
# PostgreSQL text cannot hold NUL, so a filter containing it is invalid input.
SqlText = Annotated[str, Query(pattern=r"^[^\x00]*$")]


def enabled(
    db: Database, current_user: User, operator: UUID | None = Depends(operator_id)
) -> None:
    """Check the verified operator's choice, including during impersonation."""
    frame = console_preference.get(db, current_user, operator).frame
    if not frame or not frame.new_console:
        raise HTTPException(404, "Open the new console to use this editor.")


scoped_router = APIRouter(prefix="/scoped-rules")
router = APIRouter(prefix="/console/rules", dependencies=[Depends(enabled)])


def may(db: Session, user: models.User, permission: str) -> bool:
    """Intersect permission grants with the active account authorizer."""
    return bool(
        (user.is_superuser or user_holds_permission(db, user, permission))
        and authorize(
            AuthorizationContext(db=db, user=user, account_id=user.account_id),
            permission,
        ).allowed
    )


def require(db: Session, user: models.User, permission: str) -> None:
    """Check read and write authority independently on every request."""
    if not may(db, user, permission):
        raise HTTPException(403, "An account admin can review your access.")


def may_write_rules(db: Session, user: models.User) -> bool:
    """Check direct tool writes independently of reads and case suggestions."""
    return all(
        may(db, user, permission)
        for permission in ("manage_tools", "manage_policies", "view_approvals")
    )


def rule_access(db: Session, user: models.User) -> Literal["write", "propose"] | None:
    """Say whether the user saves tool rules, proposes them, or only reads."""
    if may_write_rules(db, user):
        return "write"
    if may(db, user, "view_policies") and may(db, user, "view_tools"):
        return "propose"
    return None


def check_agent(db: Session, user: models.User, agent_id: UUID) -> None:
    """Resolve the selected agent in the same scope for a case or editor."""
    ensure_can_manage_agent(db, user, agent_id)
    if not crud_managed_agent.get_for_account(
        db, account_id=str(user.account_id), agent_id=str(agent_id)
    ):
        raise HTTPException(404, "Agent unavailable.")


def may_write_case_rule(
    db: Session, user: models.User, case: models.ApprovalRequest
) -> bool:
    """A rule from an agent call starts as an override for that exact agent."""
    if not may_write_rules(db, user):
        return False
    if case.managed_agent_id:
        if not may(db, user, "manage_own_agents"):
            return False
        try:
            check_agent(db, user, case.managed_agent_id)
        except HTTPException:
            return False
    return True


def require_rule_write(db: Session, user: models.User) -> None:
    """Check the current grants again for each reviewed write."""
    if not may_write_rules(db, user):
        raise HTTPException(403, "An account admin can review your access.")


def account_for(db: Session, user: models.User, lock: bool = False) -> models.Account:
    """Read or lock the caller's current account."""
    account = (
        store.locked_account(db, user)
        if lock
        else crud_account.get(db, id=user.account_id)
    )
    if not account:
        raise HTTPException(404, "Account unavailable.")
    return account


def inventory(
    db: Session, user: models.User, *, lock: bool = False
) -> list[dict[str, Any]]:
    """Share the exact server and built-in catalog with Tools."""
    from preloop.api.endpoints.tools import BUILTIN_TOOLS

    return rules.catalogue(db, user, BUILTIN_TOOLS, lock=lock)


@router.get("/index")
def rule_index(
    db: Database,
    current_user: User,
    count: bool = False,
    q: SqlText = "",
    source: SqlText = "",
    scope: SqlText = "",
    state: str = "",
    action: SqlText = "",
    workflow: SqlText | None = None,
    route: SqlText | None = None,
    sort: str = "name",
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=50),
    grouped: bool = False,
    copies_of: UUID | None = None,
    defaults: bool | None = None,
) -> dict[str, Any]:
    """Read one filtered page or its independent count.

    ``grouped`` shows the identical rules of several tools as one row, and
    ``copies_of`` lists them for one such row. ``defaults`` false leaves out
    the routes set on a tool without any rule and counts them, true lists them.
    """
    if route is not None and workflow is not None and route != workflow:
        raise HTTPException(422, "Conflicting approval route filters")
    workflow = route or workflow or ""
    require(db, current_user, "view_policies")
    require(db, current_user, "view_tools")
    try:
        approvals = may(db, current_user, "view_approvals")
        result = store.rule_index(
            db,
            current_user,
            count=count,
            q=q,
            source=source,
            scope=scope,
            state=state,
            action=action,
            workflow=workflow,
            sort=sort,
            cursor=cursor,
            limit=limit,
            callers=caller_rules(db, current_user, account_for(db, current_user))
            if not defaults and not copies_of
            else {},
            cases=approvals,
            routing=approvals,
            grouped=grouped,
            copies_of=copies_of,
            defaults=defaults,
        )
        if result.get("items"):
            from preloop.models.crud import crud_rest_api
            from preloop.services.effective_access import rest_restriction
            from preloop.services.kill_switch import tools_halted

            items = result["items"]
            halted = tools_halted(db, current_user.account_id)
            server_ids: set[UUID] = set()
            for row in items:
                upstream = row.pop("upstream_name", None) or row["tool_name"]
                if row["mcp_server_id"] and row.get("copies", 1) == 1:
                    row["_routes"] = [(row["mcp_server_id"], upstream)]
                server_ids.update(server for server, _ in row.get("_routes", []))
            methods = crud_rest_api.published_methods(db, server_ids=list(server_ids))
            for row in items:
                routes = row.pop("_routes", [])
                copies = row.get("copies", 1)
                if halted:
                    blocked = copies
                    reason = "Emergency stop blocks tool calls."
                else:
                    refusals = [
                        refusal
                        for server, name in routes
                        if (refusal := rest_restriction(methods.get(server), name))
                    ]
                    blocked = len(refusals)
                    reason = " ".join(sorted(set(refusals)))
                if blocked:
                    row["gateway_block"] = reason
                    if copies > 1:
                        row["gateway_blocked_copies"] = blocked
                    if blocked == copies:
                        row.update(effect="refused", effect_reason=None)
        return result
    except ValueError as exc:
        raise HTTPException(422, "Check the rule order and page.") from exc


def _show_usage(
    db: Session,
    user: models.User,
    routing: rules.Routing,
    items: list[dict[str, Any]],
) -> None:
    """Distinguish visible routed rules from direct bindings needed for removal."""
    visible = may(db, user, "view_tools") and may(db, user, "view_policies")
    manage = may(db, user, "manage_approval_routes")
    usage = store.workflow_usage(db, user) if visible else {}
    can_rebind = manage and may_write_rules(db, user)
    can_replace_default = manage and may(db, user, "manage_tools")
    for item in items:
        if manage:
            # Even a tool with no visible holds can require a replacement.
            # Do not expose counts of references outside the visible index.
            item["requires_replacement"] = bool(item["used"] or item["default"])
            item["can_remove"] = (
                can_rebind
                if item["used"]
                else not item["default"] or can_replace_default
            )
        used, labels = usage.get(item["id"], (0, []))
        item.update(
            used=used if visible else None,
            rules=labels if routing.show_rules else [],
        )


@router.get("/directory")
def rule_directory(
    db: Database,
    current_user: User,
    kind: Literal["workflows", "native", "tools", "agents", "members", "overrides"],
    count: bool = False,
    q: str = "",
    state: str = "",
    scope: str = "",
    source: str = "",
    sort: str = "name",
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=50),
    states: str = Query("", max_length=256),
    sources: str = Query("", max_length=4096),
    generated: bool = False,
) -> dict[str, Any]:
    """Page the destination, native catalog or tool selector without private data.

    Routes made for one owner question each are left out and counted.
    ``generated`` lists those instead. One asked for by id always answers.

    ``states`` and ``sources`` are comma-separated alternatives kept from
    multi-select bookmarks: a row matches any listed value of one filter and
    must match every filter.
    """
    user = current_user
    account = account_for(db, user)
    items: list[dict[str, Any]] = []
    folded = 0
    if kind == "workflows":
        require(db, user, "view_approvals")
        routing = rules.Routing(db, user, account)
        items = [
            dict(routing.describe(w), source=w.approval_type)
            for w in routing.flows.values()
        ]
        _show_usage(db, user, routing, items)
        made = {str(route) for route in store.generated_routes(db, account.id)}
        if scope not in made:
            folded = len(made)
            items = [item for item in items if (item["id"] in made) == generated]
    elif kind == "members":
        require(db, user, "manage_tools")
        require(db, user, "view_users")
        if not tool_sets.can_manage(db, user) or not can_view_others_work(db, user):
            raise HTTPException(403, "Choose a permitted caller.")
        items = [
            dict(id=str(member.id), name=member_name(member))
            for member in approval_readiness.members(db, account_id=account.id)
            if member.id != user.id
        ]
    elif kind in ("agents", "overrides"):
        require(db, user, "manage_tools" if kind == "agents" else "view_policies")
        require(db, user, "view_agents")
        if kind == "overrides":
            from preloop.api.endpoints.account import _governance_defaults_response

            overrides = set(
                _governance_defaults_response(db, account).override_agent_ids
            )
        for key, label in store.agents(db, account.id):
            if kind == "overrides" and str(key) not in overrides:
                continue
            try:
                ensure_can_manage_agent(db, user, key)
            except HTTPException:
                continue
            items.append(dict(id=str(key), name=label))
    elif kind == "tools":
        require(db, user, "manage_tools")
        items = [rules.project(t) for t in inventory(db, user)]
    else:
        require(db, user, "view_tools")
        defaults = get_account_governance_defaults(account.meta_data)
        names = (
            {w.id: w.name for w in store.workflows(db, account.id)}
            if may(db, user, "view_approvals")
            else {}
        )
        for target in rules.catalogue(db, user, [], native=True):
            active = [r for r in target["rules"] if r.is_enabled]
            first = next(iter(active), None)
            config = target["config"]
            flow = (first and first.approval_workflow_id) or (
                config and config.approval_workflow_id
            )
            mode = (
                "off" if defaults.get("native_tool_approvals") == "off" else "enforce"
            )
            state_label = "With rules" if first else "No rules"
            if any(rule.action == "require_approval" for rule in active) or flow:
                state_label = "Needs approval"
            items.append(
                dict(
                    **rules.project(target),
                    state=state_label,
                    rule_labels=[r.description for r in active if r.description][:20],
                    mode=mode,
                    rule=first.description if first else None,
                    rule_id=first.id if first else None,
                    action=first.action if first else None,
                    workflow=names.get(flow) if flow else None,
                    enabled=config is None or config.is_enabled,
                    config_id=config.id if config else None,
                )
            )
    total = len(items)

    wanted_states = [v for v in states.split(",") if v] or [state] * bool(state)
    wanted_sources = [v for v in sources.split(",") if v] or [source] * bool(source)

    def state_matches(item: dict[str, Any], state: str) -> bool:
        return bool(
            state == item.get("state")
            or state == "With rules"
            and item.get("rule_id")
            or state == "Allowed"
            and item.get("enabled") is True
            or state == "Blocked"
            and item.get("enabled") is False
        )

    def source_matches(item: dict[str, Any], source: str) -> bool:
        return (
            source in (item.get("source"), item["id"].partition("/")[0])
            or source
            in [str(a).lower().replace(" ", "-") for a in item.get("adapters", [])]
            or (source == "seen" and not item.get("adapters") and kind == "native")
        )

    def matches(item: dict[str, Any]) -> bool:
        if wanted_states and not any(state_matches(item, v) for v in wanted_states):
            return False
        if wanted_sources and not any(source_matches(item, v) for v in wanted_sources):
            return False
        if (
            scope
            and scope.casefold() not in str(item.get("channel", "")).casefold()
            and scope != item["id"]
        ):
            return False
        if (
            q
            and account.prefix_builtin_tools
            and item.get("source") == "builtin"
            and not item["name"].startswith("preloop_")
            and q.casefold() in "preloop_" + item["name"].casefold()
        ):
            return True
        return not q or any(
            q.casefold() in str(item.get(key) or "").casefold()
            for key in (
                "name",
                "rule",
                "rule_labels",
                "rules",
                "source_name",
                "adapters",
                "reviewers",
                "channel",
            )
        )

    items = [item for item in items if matches(item)]
    if count:
        return dict(total=total, matched=len(items), generated=folded)
    try:
        result = rules.page(
            items,
            cursor=cursor,
            sort=sort,
            limit=limit,
            revision=digest(
                user.id, kind, q, states or state, sources or source, scope, items
            ),
        )
        if kind == "tools":
            items = result["items"]
            profiles = tool_inventory.executor_profiles(
                db, user, [item["id"] for item in items if item["source"] == "mcp"]
            )
            for item in items:
                if item["id"] in profiles:
                    item["inspection_profile"] = profiles[item["id"]]
        return result
    except ValueError as exc:
        raise HTTPException(409, "Refresh to see the current list.") from exc


CallerKind = Literal["agent", "client", "member"]


@scoped_router.get("/proposal-callers/{kind}")
def proposal_callers(
    kind: CallerKind, db: Database, current_user: User
) -> list[dict[str, str]]:
    """Expose just the account-local identities needed to propose a restriction."""
    for permission in ("view_tools", "view_policies", "propose_rule_changes"):
        require(db, current_user, permission)
    account = current_user.account_id
    if kind == "agent":
        return [dict(id=str(key), name=name) for key, name in store.agents(db, account)]
    if kind == "client":
        return [
            dict(
                id=f"{row['user_id']}:{row['client_id']}",
                name=" · ".join(
                    (
                        row["client_name"] or "MCP client",
                        row["user_name"],
                        row["client_id"][-8:],
                    )
                ),
            )
            for row in oauth_mcp_connection.proposal_clients(db, account)
        ]
    return [
        dict(id=str(member.id), name=member_name(member))
        for member in approval_readiness.members(db, account_id=account)
    ]


def proposal_subject(
    db: Session, user: models.User, change: rules.RuleChange
) -> tuple[str, str]:
    """Bind the draft to one active caller without granting direct management."""
    kind: CallerKind
    if (
        change.member_only
        and change.member_id
        and not (change.agent_only or change.agent_id or change.client_id)
    ):
        kind = "member"
    elif (
        change.agent_only
        and change.agent_id
        and not (change.member_only or change.member_id or change.client_id)
    ):
        kind = "agent"
    elif change.client_id and not (
        change.member_id or change.member_only or change.agent_id or change.agent_only
    ):
        kind = "client"
    else:
        raise HTTPException(422, "Choose one caller.")
    choices = proposal_callers(kind, db, user)
    key = change.subject[1]
    for choice in choices:
        if choice["id"] == key:
            return kind, choice["name"]
    raise HTTPException(404, "Caller unavailable.")


def caller_rules(
    db: Session, user: models.User, account: models.Account
) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """Index visible overrides once per catalogue, independently of config IDs."""
    from preloop.services.harness_inventory import viewer_is_account_admin

    store_data = normalize_subject_governance_store(account.meta_data)
    index: dict[tuple[str, str], list[dict[str, Any]]] = {}
    if not any(
        store_data.get(k)
        for k in (
            SUBJECT_TYPE_MCP_CLIENTS,
            SUBJECT_TYPE_MANAGED_AGENTS,
            SUBJECT_TYPE_MEMBERS,
        )
    ):
        return index
    if not may(db, user, "view_policies") or not may(db, user, "view_tools"):
        return index
    write = may_write_rules(db, user)
    propose = not write
    approvals = write or may(db, user, "view_approvals")

    def include(bucket: str, kind: str, key: str, label: str) -> None:
        """Expose editable rule fields without other governance settings."""
        config = store_data[bucket].get(key) or {}
        for name, rows in config.get("tool_rules", {}).items():
            for row in rows:
                source = row.get("source")
                if source not in ("mcp", "builtin", "agent") or not row.get("id"):
                    continue
                entry = {
                    k: row.get(k)
                    for k in (
                        "id",
                        "action",
                        "condition_expression",
                        "condition_type",
                        "priority",
                        "description",
                        "is_enabled",
                        "approval_behavior",
                        "approval_workflow_id",
                    )
                }
                if row.get("member_decides"):
                    entry["member_decides"] = True
                    entry["approval_workflow_id"] = None
                entry["caller"] = dict(kind=kind, id=key, label=label)
                entry["rule_revision"] = digest(row)
                if not write:
                    entry["proposal_only"] = propose
                    if not approvals:
                        entry["approval_workflow_id"] = None
                index.setdefault((source, name), []).append(entry)

    if propose and may(db, user, "propose_rule_changes"):
        buckets: dict[str, CallerKind] = {
            SUBJECT_TYPE_MCP_CLIENTS: "client",
            SUBJECT_TYPE_MANAGED_AGENTS: "agent",
            SUBJECT_TYPE_MEMBERS: "member",
        }
        for bucket, kind in buckets.items():
            if store_data[bucket]:
                for choice in proposal_callers(kind, db, user):
                    include(bucket, kind, choice["id"], choice["name"])
        return index

    if write and store_data[SUBJECT_TYPE_MCP_CLIENTS]:
        own = None if viewer_is_account_admin(db, user) else user.id
        for client in oauth_mcp_connection.list_connections(
            db, account_id=user.account_id, user_id=own
        ):
            key = f"{client['user_id']}:{client['client_id']}"
            label = " · ".join(
                (
                    client["client_name"] or "MCP client",
                    client["user_name"],
                    client["client_id"][-8:],
                )
            )
            include(SUBJECT_TYPE_MCP_CLIENTS, "client", key, label)
    if (
        write
        and store_data[SUBJECT_TYPE_MANAGED_AGENTS]
        and may(db, user, "view_agents")
        and may(db, user, "manage_own_agents")
    ):
        for agent in scoped_agents(db, user):
            include(SUBJECT_TYPE_MANAGED_AGENTS, "agent", agent["id"], agent["name"])
    if store_data[SUBJECT_TYPE_MEMBERS]:
        for member in scoped_members(db, user):
            include(SUBJECT_TYPE_MEMBERS, "member", member["id"], member["name"])
    return index


@router.get("/detail")
def rule_detail(
    db: Database,
    current_user: User,
    tool: str = "",
    rule_id: UUID | None = None,
    source: str = "",
    tool_of: UUID | None = None,
) -> dict[str, Any]:
    """Resolve a saved rule against its source and show the actual first hold.

    ``tool_of`` names a held call instead of a tool, for a blank rule about the
    tool of a call that can no longer seed one.
    """
    require(db, current_user, "manage_tools")
    if tool_of:
        require(db, current_user, "view_approvals")
        held = store.routed_case(db, current_user, tool_of)
        if held is None:
            raise HTTPException(404, "This call is unavailable.")
        tool = _case_tool(held, inventory(db, current_user))["id"]
    overrides = caller_rules(db, current_user, account_for(db, current_user))
    for t in inventory(db, current_user):
        scoped = overrides.get((t["source"], t["name"]), [])
        if rule_id:
            if not any(r.id == rule_id for r in t["rules"]) and not any(
                r["id"] == str(rule_id) for r in scoped
            ):
                continue
        elif t["id"] != tool and (
            t["name"] != tool or source != t["id"].partition("/")[0]
        ):
            continue
        approvals = may(db, current_user, "view_approvals")
        first = (
            store.case_links(db, current_user, [str(rule_id)], first=True)
            if rule_id and approvals
            else {}
        )
        entries = [rules.serialize(r) for r in t["rules"]] + scoped
        if not approvals:
            for entry in entries:
                entry.pop("approval_workflow_id", None)
        selected = rules.project(t)
        if t["source"] == "mcp" and not t["unavailable"]:
            selected["inspection_profile"] = tool_inventory.executor_profiles(
                db, current_user, [t["id"]]
            ).get(t["id"])
        return dict(
            tool=selected,
            rules=entries,
            case=first.get(str(rule_id)),
        )
    raise HTTPException(404, "The original tool is unavailable or read-only.")


def _case_tool(
    case: models.ApprovalRequest, targets: list[dict[str, Any]]
) -> dict[str, Any]:
    """Find the one tool a held call was for."""
    matches = [
        t
        for t in targets
        if not t["unavailable"]
        and t["name"] == case.tool_name
        and (
            (t["config"] and t["config"].id == case.tool_configuration_id)
            if case.tool_configuration_id
            else (
                t["source_name"] == case.server_name
                if case.server_name
                else t["source"] in ("builtin", "agent")
            )
        )
    ]
    if len(matches) != 1:
        raise HTTPException(409, "The original tool is unavailable or ambiguous.")
    return matches[0]


def from_case(
    db: Session,
    user: models.User,
    case_id: UUID,
    targets: list[dict[str, Any]],
    proposal_id: UUID | None = None,
) -> tuple[models.ApprovalRequest, dict[str, Any]]:
    """Resolve one authorized route. Never use payload values as defaults."""
    require(db, user, "view_approvals")
    reviewer = False
    if proposal_id:
        require(db, user, "manage_tools")
        try:
            proposal = access_request.lookup(db, user.account_id, proposal_id)
        except LookupError as exc:
            raise HTTPException(404, "Proposal unavailable.") from exc
        reviewer = bool(
            proposal.case_id == case_id
            and proposal.state == "proposed"
            and proposal.requester_id != user.id
            and tool_sets.can_manage(db, user)
            and can_view_others_work(db, user)
        )
        if not reviewer:
            raise HTTPException(404, "Proposal unavailable.")
    case = store.routed_case(db, user, case_id, reviewer=reviewer)
    if case is None:
        raise HTTPException(404, "This call is unavailable.")
    if not seeds_rule(case):
        raise HTTPException(
            404,
            "Nobody answered this call in time, so no rule can be made from it."
            if case.status != "cancelled"
            else "This call was cancelled, so no rule can be made from it.",
        )
    return case, _case_tool(case, targets)


@router.get("/case/{case_id}")
def rule_source(
    case_id: UUID, db: Database, current_user: User, proposal_id: UUID | None = None
) -> dict[str, Any]:
    """Return a redacted proposal only. The original decision cannot be replayed."""
    case, target = from_case(
        db, current_user, case_id, inventory(db, current_user), proposal_id
    )
    # A tools manager can still inspect or acknowledge a suggestion.
    suggest = may(db, current_user, "decide_approvals")
    if not suggest:
        require(db, current_user, "manage_tools")
    pending = store.proposal(db, current_user, case_id)
    context = case.rule_context or {}
    anchor = (
        context.get("rule_id")
        if context.get("source") in ("tool_access_rule", "rule_evaluation_error")
        else None
    )
    return dict(
        tool=rules.project(target),
        outcome=case.status,
        can_save=may_write_case_rule(db, current_user, case),
        can_propose=suggest,
        agent_id=case.managed_agent_id,
        workflow_id=case.approval_workflow_id,
        rule_id=anchor,
        proposal_id=pending.id if pending else None,
    )


@router.post("/case/{case_id}/proposal")
def propose_rule(case_id: UUID, db: Database, current_user: User) -> dict[str, Any]:
    """Deliver an argument-free suggestion through the shared transactional Inbox."""
    require(db, current_user, "decide_approvals")
    case, target = from_case(db, current_user, case_id, inventory(db, current_user))
    proposal = store.proposal(db, current_user, case.id, submit=target["name"])
    if proposal is None:
        raise HTTPException(409, "Refresh this case.")
    db.commit()
    return dict(id=proposal.id, state=proposal.state)


@router.post("/proposal/{request_id}/close")
def close_proposal(
    request_id: UUID, db: Database, current_user: User, withdraw: bool = False
) -> dict[str, Any]:
    """Withdraw or acknowledge a suggestion. Never change a grant."""
    if not withdraw:
        require(db, current_user, "manage_tools")
        if not tool_sets.can_manage(db, current_user) or not can_view_others_work(
            db, current_user
        ):
            raise HTTPException(403, "Ask an account admin to review this request.")
    try:
        row = access_request.lookup(db, current_user.account_id, request_id, lock=True)
        store.close_proposal(db, row, current_user, withdraw=withdraw)
        db.commit()
        return dict(state=row.state)
    except (LookupError, ValueError) as exc:
        raise HTTPException(409, "Proposal unavailable.") from exc


def check_client(db: Session, user: models.User, client_id: str) -> None:
    """Check registration ownership and active sign-in on every write."""
    from preloop.services.effective_access import parse_client_id
    from preloop.services.harness_inventory import viewer_is_account_admin

    try:
        member, registration = parse_client_id(client_id)
    except ValueError as exc:
        raise HTTPException(422, "Choose a connected client.") from exc
    if (
        client_id != f"{member}:{registration}"
        or (member != user.id and not viewer_is_account_admin(db, user))
        or not oauth_mcp_connection.has_usable_grant(
            db, account_id=user.account_id, user_id=member, client_id=registration
        )
    ):
        raise HTTPException(404, "Client unavailable.")


def check_caller(db: Session, user: models.User, change: rules.RuleChange) -> None:
    """Keep caller previews within the same authorized account."""
    if change.member_only and (
        not change.member_id or change.agent_only or change.agent_id or change.client_id
    ):
        raise HTTPException(422, "Choose a single member.")
    if change.client_id:
        if change.agent_id or change.agent_only or change.member_id:
            raise HTTPException(422, "Choose a single caller.")
        check_client(db, user, change.client_id)
    if change.agent_id:
        if change.member_id:
            raise HTTPException(422, "Choose a single caller.")
        check_agent(db, user, change.agent_id)
    if change.member_id and change.member_id != user.id:
        require(db, user, "view_users")
        if not tool_sets.can_manage(db, user) or not can_view_others_work(db, user):
            raise HTTPException(403, "Choose a permitted caller.")
        member = crud_user.get(db, id=change.member_id)
        if not member or member.account_id != user.account_id or not member.is_active:
            raise HTTPException(404, "Caller unavailable.")


def review(
    db: Session,
    user: models.User,
    change: rules.RuleChange,
    *,
    lock: bool = False,
    proposal: Literal["personal", "scoped"] | None = None,
) -> tuple[models.Account, list[dict[str, Any]], rules.Routing, str]:
    """Re-resolve the full proposed scope and route at both review and save."""
    if change.copies and (
        proposal
        or not change.rule_id
        or change.scoped
        or change.case_id
        or change.pattern
        or change.position is not None
    ):
        raise HTTPException(422, "Choose one general rule to change with its copies.")
    if change.member_decides and (
        not change.member_only
        or not change.member_id
        or change.agent_only
        or change.agent_id
        or change.client_id
        or change.workflow_id
        or change.action != "require_approval"
    ):
        raise HTTPException(422, "Only a member Ask can route directly to that member.")
    if proposal:
        require(db, user, "view_policies")
        require(db, user, "view_tools")
        if (
            (
                proposal == "personal"
                and (not change.member_only or change.member_id != user.id)
            )
            or not change.ids
            or change.pattern
            or change.case_id
            or change.before
            or (change.remove and not change.rule_id)
            or change.exclude
        ):
            raise HTTPException(403, "Choose a permitted caller and explicit tools.")
        if change.workflow_id and not change.remove:
            require(db, user, "view_approvals")
    else:
        require_rule_write(db, user)
    account = account_for(db, user, lock)
    if proposal == "scoped":
        proposal_subject(db, user, change)
    else:
        check_caller(db, user, change)
    if change.agent_only and proposal != "scoped":
        require(db, user, "manage_own_agents")
        if not change.agent_id:
            raise HTTPException(422, "Choose an agent for this override.")
    routing = rules.Routing(db, user, account, lock=lock)
    targets = inventory(db, user, lock=lock)
    if change.copies:
        # The set is always read again here, never taken from the caller. Every
        # rule keeps its own place on its tool.
        rules.bind_copies(targets, change)
    chosen = [t for t in targets if rules.match(t, change) == "Matched"]
    missing = set(change.ids) - set(change.exclude) - {t["id"] for t in chosen}
    if proposal and missing:
        raise HTTPException(409, "Unavailable tools: " + ", ".join(sorted(missing)))
    if not chosen or missing:
        raise HTTPException(
            409, "Choose available tools and check their matches again."
        )
    if (
        change.original_revision
        and not change.widen
        and not change.copies
        and (
            len(chosen) != 1
            or rules.target_revision(chosen[0]) != change.original_revision
        )
    ):
        raise HTTPException(
            409, "The tool or rule changed. Reopen the editor before saving."
        )
    if (
        not change.remove
        and change.workflow_id
        and change.workflow_id not in routing.flows
    ):
        raise HTTPException(409, "The selected route is no longer available.")
    if change.rule_id and len(chosen) != 1 and not change.copies:
        raise HTTPException(409, "Edit a single rule on its original tool.")
    if change.case_id:
        case, original = from_case(
            db, user, change.case_id, targets, change.proposal_id
        )
        if not change.widen and (
            chosen != [original]
            or (
                case.managed_agent_id
                and (not change.agent_only or change.agent_id != case.managed_agent_id)
            )
        ):
            raise HTTPException(409, "Confirm the wider scope for future calls.")
        if not change.widen and change.condition_expression:
            from preloop.services.approval_rule_context import referenced_args

            if any(
                field.split(".")[0] not in original["fields"]
                for field in referenced_args(change.condition_expression)
            ):
                raise HTTPException(
                    409, "Choose available fields on the original tool."
                )
        if change.action == "allow" and not change.widen:
            raise HTTPException(409, "Confirm the wider permission for future calls.")
    reviewing_tool = ""
    try:
        route = None
        if (
            change.action == "require_approval"
            and change.is_enabled
            and not change.remove
        ):
            route = (
                routing.member_destination(change.member_id)
                if change.member_decides and change.member_id
                else routing.require(change.workflow_id)
            )
        if change.condition_expression and not change.remove:
            from celpy import Environment
            from celpy.celparser import CELParseError
            from preloop.services.policy.loader import _detect_condition_type

            if _detect_condition_type(change.condition_expression) == "cel":
                try:
                    Environment().compile(change.condition_expression)
                except CELParseError as exc:
                    raise ValueError("Check the condition expression.") from exc
        for t in chosen:
            if proposal:
                reviewing_tool = f"{t['id']}. "
            ordered, draft, existing = rules.ordered(t, change, user)
            if change.scoped:
                if len([item for item in targets if item["name"] == t["name"]]) > 1:
                    raise ValueError(
                        "This tool name is ambiguous for a caller override."
                    )
                rules.scoped_rules(account, t, change, draft)
            if (
                not change.remove
                and draft.is_enabled
                and any(
                    r is not draft
                    and r.is_enabled
                    and r.action == draft.action
                    and r.condition_expression == draft.condition_expression
                    and r.approval_workflow_id == draft.approval_workflow_id
                    for r in ordered
                )
            ):
                raise ValueError(
                    "An active rule already has this condition and decision."
                )
    except ValueError as exc:
        raise HTTPException(409, reviewing_tool + str(exc)) from exc
    return (
        account,
        targets,
        routing,
        rules.snapshot(targets, change, route, account, user),
    )


@router.post("/review")
def review_rule(
    change: rules.RuleChange,
    db: Database,
    current_user: User,
    count: bool = False,
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=50),
    q: str = "",
    status: str = "",
) -> dict[str, Any]:
    """Compare saved and proposed outcomes without dispatch, audit or notices."""
    account, targets, routing, revision = review(db, current_user, change)
    items = []
    selected = None
    totals: Counter[str] = Counter()
    for target in targets:
        match = rules.match(target, change)
        totals[match] += 1
        if match == "Matched" and (not selected or target["id"] == change.sample_id):
            selected = target
        if (status and match != status) or (
            q
            and q.casefold()
            not in (target["source_name"] + " " + target["name"]).casefold()
        ):
            continue
        items.append(
            dict(
                id=target["id"],
                name=target["name"],
                source_name=target["source_name"],
                match=match,
                reason={
                    "Matched": "Selected for this change",
                    "Excluded": "Outside the selected scope",
                    "Unresolved": "Unavailable or shadowed",
                }[match],
            )
        )
    if count:
        return dict(
            total=len(targets), matched=len(items), totals=totals, revision=revision
        )
    try:
        result = rules.page(
            items,
            cursor=cursor,
            sort="match",
            limit=limit,
            revision=digest(revision, status, q),
        )
        if not cursor and selected:
            result["sample_id"] = selected["id"]
            result["sample"] = selected["name"]
            result["comparison"] = rules.compare(
                db,
                current_user,
                account,
                selected,
                change,
                routing,
                show_conditions=may(db, current_user, "view_policies"),
            )
            sequence, draft, _ = rules.ordered(selected, change, current_user)
            if draft.approval_workflow_id and not change.remove and draft.is_enabled:
                result["route"] = routing.describe(
                    routing.flows[draft.approval_workflow_id], tool=selected["name"]
                )
            result["order"] = [
                r.description or r.action for r in sequence if r.is_enabled
            ]
            result.update(
                rules.precedence(account, targets, selected, change, current_user)
            )
            if change.scoped:
                result["order"] = [
                    r.get("description") or r["action"]
                    for r in rules.scoped_rules(account, selected, change, draft)
                    if r.get("is_enabled", True)
                ]
    except (ValueError, LookupError) as exc:
        raise HTTPException(
            409, "Check the caller, fields and current matches."
        ) from exc
    return dict(**result, revision=revision)


@router.post("/verify")
def verify_rule(
    change: rules.RuleChange, db: Database, current_user: User
) -> dict[str, Any]:
    """Reread saved outcomes for the selected sample, independent of the draft."""
    require(db, current_user, "manage_tools")
    require(db, current_user, "view_approvals")
    check_caller(db, current_user, change)
    target = next(
        (
            t
            for t in inventory(db, current_user)
            if t["id"] == change.sample_id and not t["unavailable"]
        ),
        None,
    )
    if not target:
        raise HTTPException(404, "The sampled tool is unavailable.")
    account = account_for(db, current_user)
    routing = rules.Routing(db, current_user, account)
    try:
        # Never pass draft rules to the evaluator on readback.
        saved = change.model_copy(
            update={"before": None, "remove": False, "rule_id": None}
        )
        results = rules.compare(
            db,
            current_user,
            account,
            target,
            saved,
            routing,
            saved_only=True,
            show_conditions=may(db, current_user, "view_policies"),
        )
    except (ValueError, LookupError) as exc:
        raise HTTPException(409, "The saved check could not be verified.") from exc
    return dict(results=results)


def stage_scoped(
    db: Session,
    account: models.Account,
    target: dict[str, Any],
    change: rules.RuleChange,
    draft: models.ToolAccessRule,
) -> None:
    """Stage an override alongside the caller's other atomic changes."""
    kind, key = change.subject
    config = get_subject_governance(
        account.meta_data,
        subject_type=kind,
        subject_id=key,
    ).copy()
    tools = config.setdefault("tool_rules", {})
    remaining = rules.scoped_rules(account, target, change, draft)
    if change.member_decides and change.member_id and not change.remove:
        stage_member_route(db, account.id, change.member_id)
    if remaining:
        tools[target["name"]] = remaining
    else:
        tools.pop(target["name"], None)
    crud_account.save_metadata(
        db,
        account=account,
        meta_data=set_subject_governance(
            account.meta_data,
            subject_type=kind,
            subject_id=key,
            config=config if any(config.values()) else None,
        ),
    )


@router.post("/apply")
def apply_rules(
    change: rules.Confirm, db: Database, current_user: User
) -> dict[str, Any]:
    """Apply the exact reviewed targets together or reject the entire change."""
    account, targets, _, revision = review(db, current_user, change, lock=True)
    chosen = [t for t in targets if rules.match(t, change) == "Matched"]
    if revision != change.revision:
        raise HTTPException(
            409, f"Scope, rules or routing changed. Review {len(chosen)} matches again."
        )
    ids = []
    try:
        for target in chosen:
            ordered, draft, existing = rules.ordered(target, change, current_user)
            if change.scoped:
                stage_scoped(db, account, target, change, draft)
                ids.append(draft.id)
            else:
                ids.append(
                    store.stage_rule(
                        db,
                        account.id,
                        target,
                        ordered,
                        draft,
                        existing,
                        remove=change.remove,
                    )
                )
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    invalidate_account_governance_cache(str(account.id))
    log_config_change(
        db,
        user=current_user,
        config_type="tool_rule",
        action="deleted"
        if change.remove
        else "updated"
        if change.rule_id
        else "created",
        new_value={
            "ids": list(map(str, ids)),
            **(
                {"subject_type": change.subject[0], "subject_id": change.subject[1]}
                if change.scoped
                else {}
            ),
        },
    )
    return dict(ids=ids, revision=revision)


def change_caller_rule(
    db: Session, user: models.User, rule_id: UUID, updates: dict[str, Any] | None
) -> dict[str, Any]:
    """Route a direct PUT or DELETE through the same review and locked apply."""
    require_rule_write(db, user)
    account = account_for(db, user)
    index = caller_rules(db, user, account)
    matches = [
        (target, row)
        for target in inventory(db, user)
        for row in index.get((target["source"], target["name"]), [])
        if row["id"] == str(rule_id)
    ]
    if len(matches) != 1:
        raise HTTPException(404, "Access rule not found")
    target, row = matches[0]
    caller = row["caller"]
    values = {**row, **(updates or {})}
    if values["priority"] != row["priority"]:
        raise HTTPException(422, "Caller rules keep their original position.")
    try:
        change = rules.RuleChange(
            ids=[target["id"]],
            rule_id=rule_id,
            rule_revision=row["rule_revision"],
            member_only=caller["kind"] == "member",
            member_id=caller["id"] if caller["kind"] == "member" else None,
            agent_only=caller["kind"] == "agent",
            agent_id=caller["id"] if caller["kind"] == "agent" else None,
            client_id=caller["id"] if caller["kind"] == "client" else None,
            remove=updates is None,
            action=values["action"],
            is_enabled=values["is_enabled"],
            description=values["description"],
            condition_expression=values["condition_expression"],
            member_decides=bool(
                row.get("member_decides")
                and values["action"] == "require_approval"
                and not values["approval_workflow_id"]
            ),
            workflow_id=values["approval_workflow_id"]
            if values["action"] == "require_approval" and updates is not None
            else None,
            approval_behavior=values["approval_behavior"],
        )
    except ValidationError as exc:
        raise HTTPException(422, "Check the caller rule fields.") from exc
    revision = review(db, user, change)[3]
    apply_rules(rules.Confirm(**change.model_dump(), revision=revision), db, user)
    if change.remove:
        return {}
    kind, key = change.subject
    saved = get_subject_governance(account.meta_data, subject_type=kind, subject_id=key)
    updated = next(
        r for r in saved["tool_rules"][target["name"]] if r.get("id") == str(rule_id)
    )
    config = target["config"]
    return {
        **updated,
        "account_id": str(account.id),
        "tool_configuration_id": str(config.id) if config else None,
        "caller": caller,
    }


@scoped_router.get("/members")
def scoped_members(db: Database, current_user: User) -> list[dict[str, str]]:
    """Offer the requester and only those peers they may manage."""
    require(db, current_user, "view_policies")
    require(db, current_user, "view_tools")
    choices = [{"id": str(current_user.id), "name": "Me"}]
    if (
        may_write_rules(db, current_user)
        and may(db, current_user, "view_users")
        and tool_sets.can_manage(db, current_user)
        and can_view_others_work(db, current_user)
    ):
        choices.extend(
            {"id": str(member.id), "name": member_name(member)}
            for member in approval_readiness.members(
                db, account_id=current_user.account_id
            )
            if member.id != current_user.id and member.is_active
        )
    return choices


@scoped_router.get("/agents")
def scoped_agents(db: Database, current_user: User) -> list[dict[str, str]]:
    """Offer only agents whose governance the caller can manage."""
    require_rule_write(db, current_user)
    require(db, current_user, "view_agents")
    require(db, current_user, "manage_own_agents")
    items = []
    for key, label in store.agents(db, current_user.account_id):
        try:
            ensure_can_manage_agent(db, current_user, key)
        except HTTPException:
            continue
        items.append({"id": str(key), "name": label})
    return items


@scoped_router.post("/review")
def review_scoped(
    change: rules.RuleChange, db: Database, current_user: User
) -> dict[str, str]:
    """Bind the Classic check step to the selected caller and tool revisions."""
    if not change.scoped:
        raise HTTPException(422, "Choose a caller.")
    return {"revision": review(db, current_user, change)[3]}


@scoped_router.post("/apply")
def apply_scoped(
    change: rules.Confirm, db: Database, current_user: User
) -> dict[str, Any]:
    """Use the same locked write and audit as the full editor."""
    if not change.scoped:
        raise HTTPException(422, "Choose a caller.")
    return apply_rules(change, db, current_user)


@scoped_router.delete("/clients/{rule_id}")
def delete_client_rule(
    rule_id: UUID, client_id: str, db: Database, current_user: User
) -> dict[str, UUID]:
    """Remove only the selected restriction under the account governance lock."""
    require_rule_write(db, current_user)
    require(db, current_user, "view_policies")
    account = account_for(db, current_user, lock=True)
    check_client(db, current_user, client_id)
    config = get_subject_governance(
        account.meta_data, subject_type=SUBJECT_TYPE_MCP_CLIENTS, subject_id=client_id
    )
    tools = config.get("tool_rules", {})
    for name, rules_for_tool in list(tools.items()):
        remaining = [r for r in rules_for_tool if r["id"] != str(rule_id)]
        if len(remaining) == len(rules_for_tool):
            continue
        if remaining:
            tools[name] = remaining
        else:
            del tools[name]
        break
    else:
        raise HTTPException(404, "Rule unavailable.")
    meta = set_subject_governance(
        account.meta_data,
        subject_type=SUBJECT_TYPE_MCP_CLIENTS,
        subject_id=client_id,
        config=config if any(config.values()) else None,
    )
    crud_account.update(db, db_obj=account, obj_in={"meta_data": meta})
    invalidate_account_governance_cache(str(account.id))
    log_config_change(
        db,
        user=current_user,
        config_type="tool_rule",
        action="deleted",
        new_value={
            "ids": [str(rule_id)],
            "subject_type": SUBJECT_TYPE_MCP_CLIENTS,
            "subject_id": client_id,
        },
    )
    return {"id": rule_id}


class NativeChange(RouteFields):
    """The selected mode, explicit workflow and optional review receipt."""

    mode: Literal["off", "enforce", "preset"]
    workflow_id: UUID | None = None
    revision: str | None = None


@router.post("/native")
def native_change(
    change: NativeChange, db: Database, current_user: User
) -> dict[str, Any]:
    """Preview inheritance and exact preset changes. Save only after review."""
    from preloop.services.native_shell_preset import (
        install_destructive_shell_rules,
        preview_shell_rules,
    )
    from preloop.api.endpoints.account import _governance_defaults_response

    preset = change.mode == "preset"
    if preset:
        require_rule_write(db, current_user)
    else:
        require(db, current_user, "manage_policies")
    account = account_for(db, current_user, bool(change.revision))
    defaults = _governance_defaults_response(db, account)
    route = None
    items = []
    if change.mode != "off":
        if not preset:
            require(db, current_user, "view_approvals")
        routing = rules.Routing(db, current_user, account, lock=bool(change.revision))
        try:
            route = routing.require(change.workflow_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    if preset and change.workflow_id:
        if change.revision:
            store.configuration_rows(db, account.id, lock=True)
        items = preview_shell_rules(
            db, account_id=str(account.id), workflow_id=change.workflow_id
        )
    agents = store.agents(db, account.id)
    inherited = sum(str(key) not in defaults.override_agent_ids for key, _ in agents)
    warnings = []
    if route and change.workflow_id:
        from preloop.services.approval_readiness import describe_readiness

        readiness = describe_readiness(
            db, account=account, workflow=routing.flows[change.workflow_id]
        )
        warnings = readiness.issues
    revision = digest(
        account.id,
        current_user.id,
        change.mode,
        defaults.model_dump(),
        route,
        items,
        agents,
        warnings,
    )
    if not change.revision:
        return dict(
            revision=revision,
            items=items,
            overrides=len(defaults.override_agent_ids),
            inherited=inherited,
            warnings=warnings,
            route=route,
        )
    if revision != change.revision:
        raise HTTPException(409, "The rules or routing changed. Review them again.")
    if preset and change.workflow_id:
        install_destructive_shell_rules(
            db, account_id=str(account.id), workflow_id=change.workflow_id
        )
    else:
        account.meta_data = set_account_governance_defaults(
            account.meta_data,
            defaults=dict(
                get_account_governance_defaults(account.meta_data),
                native_tool_approvals=change.mode,
                approval_workflow_id=str(change.workflow_id)
                if route
                else defaults.defaults.approval_workflow_id,
            ),
        )
    db.commit()
    invalidate_account_governance_cache(str(account.id))
    log_config_change(
        db,
        user=current_user,
        config_type="tool_rule",
        action="updated",
        new_value={"mode": change.mode, "workflow": str(change.workflow_id or "")},
    )
    return dict(
        saved=True,
        defaults=_governance_defaults_response(db, account)
        if may(db, current_user, "view_policies")
        else None,
        items=preview_shell_rules(
            db, account_id=str(account.id), workflow_id=change.workflow_id
        )
        if preset and change.workflow_id
        else [],
    )


class Removal(BaseModel):
    """Rebind dependent holds only to an explicitly chosen workflow."""

    revision: str
    replacement: UUID | None = None


@router.post("/workflows/{workflow_id}/remove")
def remove_workflow(
    workflow_id: UUID, change: Removal, db: Database, current_user: User
) -> dict[str, bool]:
    """Recheck dependents and move bindings in the deletion transaction."""
    require(db, current_user, "manage_approval_routes")
    require(db, current_user, "view_approvals")
    account = account_for(db, current_user, True)
    routing = rules.Routing(db, current_user, account, lock=True)
    workflow = routing.flows.get(workflow_id)
    if not workflow or routing.describe(workflow)["revision"] != change.revision:
        raise HTTPException(409, "Routing changed. Review the route again.")
    if any(
        w.escalation_workflow_id == workflow_id for w in routing.flows.values()
    ) or str(workflow_id) in str(
        (account.meta_data or {}).get("subject_governance", {})
    ):
        raise HTTPException(
            409,
            "Choose another route on the dependent agent, default or escalation first.",
        )
    bindings = routing.dependencies.get(workflow_id)
    if bindings or workflow.is_default:
        if bindings:
            require_rule_write(db, current_user)
        else:
            require(db, current_user, "manage_tools")
        if not change.replacement or change.replacement == workflow_id:
            raise HTTPException(409, "Choose a replacement for dependent calls.")
        try:
            replacement = routing.require(change.replacement)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if replacement["unanswered"] == "Approve":
            raise HTTPException(409, "Choose a route that refuses unanswered calls.")
        if bindings:
            store.replace_bindings(db, account.id, workflow_id, change.replacement)
        if workflow.is_default:
            workflow.is_default = False
            routing.flows[change.replacement].is_default = True
    crud_approval_workflow.remove(db, id=workflow_id, account_id=str(account.id))
    log_config_change(
        db,
        user=current_user,
        config_type="approval_workflow",
        action="deleted",
        old_value={"id": str(workflow_id)},
    )
    return {"deleted": True}


class RoutingChange(RouteFields):
    """One human-reviewed workflow edit or creation."""

    workflow_id: UUID | None = None
    settings: ApprovalWorkflowUpdate
    revision: str | None = None


def check_routing(
    db: Session, user: models.User, change: RoutingChange
) -> tuple[models.Account, dict[str, Any]]:
    """Check recipients, destination and dependency drift before invoking CRUD."""
    from preloop.api.endpoints.tools import (
        _empty_human_approver_default,
        _restore_route_credentials,
    )
    from preloop.services.approval_window import (
        validate_timeout_decision,
        PROTECTED_TIMEOUT_TOOLS,
    )

    require(db, user, "manage_approval_routes")
    require(db, user, "view_approvals")
    account = account_for(db, user, bool(change.revision))
    routing = rules.Routing(db, user, account, lock=bool(change.revision))
    old = routing.flows.get(change.workflow_id) if change.workflow_id else None
    if change.workflow_id and old is None:
        raise HTTPException(404, "Approval route unavailable.")
    data = change.settings.model_dump(exclude_unset=True)
    if not (data.get("name") or "").strip():
        raise HTTPException(422, "Enter a route name.")
    # Review the destination the save will store, not its placeholder.
    _restore_route_credentials(data, old)
    try:
        change.settings.validate_window(old.timeout_seconds if old else None)
        validate_timeout_decision(
            data,
            previous=old,
            account=account,
            sensitive_binding=bool(
                old
                and data.get("timeout_decision") == "approve"
                and crud_approval_workflow.has_protected_tool_binding(
                    db,
                    workflow_id=old.id,
                    account_id=str(account.id),
                    protected_tools=PROTECTED_TIMEOUT_TOOLS,
                )
            ),
        )
        crud_approval_workflow.validate_configuration_references(
            db, account_id=str(account.id), data=data
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    props = (
        {
            key: getattr(old, key, None)
            for key in ApprovalWorkflowUpdate.model_fields
            if hasattr(models.ApprovalWorkflow, key)
        }
        if old
        else {}
    )
    props.update(data)
    props.pop("close_on_decline", None)
    props.pop("question_defaults_on_timeout", None)
    if not props.get("approval_type"):
        props["approval_type"] = "standard"
    default = _empty_human_approver_default(
        approval_mode=props.get("approval_mode"),
        approval_type=props.get("approval_type"),
        approver_user_ids=props.get("approver_user_ids"),
        approver_team_ids=props.get("approver_team_ids"),
        actor_id=user.id,
    )
    if default:
        props["approver_user_ids"] = default
    proposed = models.ApprovalWorkflow(
        id=change.workflow_id,
        account_id=account.id,
        updated_at=old.updated_at if old else None,
        **props,
    )
    route = routing.describe(proposed)
    _show_usage(db, user, routing, [route])
    if not route["ready"]:
        raise HTTPException(
            409, "Choose eligible reviewers and an available destination."
        )
    route["revision"] = digest(
        user.id,
        account.id,
        route["revision"],
        data,
        {k: getattr(old, k, None) for k in ApprovalWorkflowUpdate.model_fields}
        if old
        else None,
    )
    return account, route


@router.post("/routing")
def review_routing(
    change: RoutingChange, db: Database, current_user: User
) -> dict[str, Any]:
    """Preview without delivery, then recheck and use the standard workflow APIs."""
    from preloop.api.endpoints.tools import (
        create_approval_workflow,
        update_approval_workflow,
    )
    from preloop.tools.utils import run_async

    # Keep both the review and the synchronous workflow writes on the worker.
    account, route = check_routing(db, current_user, change)
    if not change.revision:
        return route
    if change.revision != route["revision"]:
        raise HTTPException(
            409, "Reviewers, routing or dependent rules changed. Review again."
        )
    if change.workflow_id:
        saved = run_async(
            update_approval_workflow(
                workflow_id=change.workflow_id,
                workflow_update=change.settings,
                account=account,
                current_user=current_user,
                db=db,
            )
        )
    else:
        saved = run_async(
            create_approval_workflow(
                workflow_data=ApprovalWorkflowCreate.model_validate(
                    {
                        "approval_type": "standard",
                        **change.settings.model_dump(exclude_unset=True),
                    }
                ),
                account=account,
                current_user=current_user,
                db=db,
            )
        )
    return dict(saved.model_dump())
