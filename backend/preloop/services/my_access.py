"""Personal access data for the current membership."""

from collections import Counter
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_account,
    my_access,
    tool_inventory,
    upstream_connections,
)
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.services.subject_governance import (
    SUBJECT_TYPE_MANAGED_AGENTS,
    SUBJECT_TYPE_MCP_CLIENTS,
    SUBJECT_TYPE_MEMBERS,
    normalize_subject_governance_store,
)
from preloop.services.tool_outcomes import ToolOutcome, member_outcomes
from preloop.utils import permissions


def personal_access(db: Session, user: models.User) -> dict[str, Any]:
    """Explain assigned roles and enabled caller rules without directory reads."""
    result = my_access.access_summary(
        db, user, permissions.user_permission_names(db, user)
    )
    result["unrestricted"] = permissions.members_have_full_access()
    account = crud_account.get(db, id=user.account_id)
    store = normalize_subject_governance_store(account.meta_data if account else None)
    callers = [(SUBJECT_TYPE_MEMBERS, str(user.id), "You")]
    if store[SUBJECT_TYPE_MANAGED_AGENTS]:
        callers.extend(
            (SUBJECT_TYPE_MANAGED_AGENTS, key, f"Agent · {name}")
            for key, name in my_access.own_agents(db, user)
        )
    if store[SUBJECT_TYPE_MCP_CLIENTS]:
        callers.extend(
            (SUBJECT_TYPE_MCP_CLIENTS, key, f"Client · {name}")
            for key, name in my_access.own_clients(db, user)
        )
    rules = []
    for bucket, key, label in callers:
        config = store[bucket].get(key)
        tools = config.get("tool_rules") if isinstance(config, dict) else None
        if not isinstance(tools, dict):
            continue
        for tool, rows in tools.items():
            if not isinstance(rows, list):
                continue
            for row in rows:
                if isinstance(row, dict) and row.get("is_enabled", True):
                    rules.append(
                        dict(
                            caller=label,
                            tool=tool,
                            source=row.get("source"),
                            action=row.get("action"),
                            condition=row.get("condition_expression") or "true",
                        )
                    )
    return {**result, "rules": rules}


#: A member may make these calls, even when somebody has to approve them first.
CALLABLE = ("allowed", "approval", "depends")


def _own_tools(
    db: Session, user: models.User, server_id: UUID | None = None
) -> tuple[list[dict[str, Any]], dict[UUID, tuple[ToolOutcome, bool]], bool]:
    """Decide every tool for this member, with what they may read about it.

    Returns:
        Tool rows in name order, their outcomes, and whether the member may
        also see tools and servers they cannot call.
    """

    context = AuthorizationContext(db=db, user=user, account_id=user.account_id)

    def may(name: str) -> bool:
        # A role grant counts only while the account authorizer agrees, as on
        # every other console page.
        return (
            user.is_superuser or permissions.user_holds_permission(db, user, name)
        ) and authorize(context, name).allowed

    rows = tool_inventory.inventory(
        db, user, tools=True, server_id=server_id, everything=True
    )["items"]
    rows.sort(key=lambda row: (row["name"].lower(), str(row["id"])))
    decided = member_outcomes(
        db,
        user,
        rows,
        show_conditions=may("view_policies"),
        show_routes=may("view_approvals"),
    )
    browse = may("view_mcp_servers") and may("view_tools")
    if not browse:
        rows = [row for row in rows if decided[row["id"]][0].outcome in CALLABLE]
    return rows, decided, browse


def personal_servers(db: Session, user: models.User) -> dict[str, Any]:
    """List the member's servers with their sign-in and what they can call.

    A server without a tool the member can call is only named to members who
    may view servers and tools anyway.
    """
    rows, decided, browse = _own_tools(db, user)
    counts: dict[UUID, Counter[str]] = {}
    for row in rows:
        counts.setdefault(row["source_id"], Counter())[
            decided[row["id"]][0].outcome
        ] += 1
    servers = tool_inventory.visible_servers(db, user)
    if not browse:
        servers = [server for server in servers if server["id"] in counts]
    states = upstream_connections.member_states(
        db,
        user,
        [
            server["id"]
            for server in servers
            if server["connection_mode"] == "per_member" and not server["shared"]
        ],
    )
    items = []
    for server in servers:
        found = counts.get(server["id"], Counter())
        state = states.get(server["id"])
        items.append(
            {
                **server,
                "sign_in": state._asdict() if state else None,
                "callable": sum(found[name] for name in CALLABLE),
                "outcomes": dict(found),
            }
        )
    return {"items": items, "can_browse": browse}


def personal_tools(
    db: Session,
    user: models.User,
    server_id: UUID,
    *,
    query: str,
    outcome: str,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    """Page one server's tools with the outcome for this member and why.

    Raises:
        LookupError: The member has no such server.
    """
    rows, decided, browse = _own_tools(db, user, server_id)
    server = next(
        (s for s in tool_inventory.visible_servers(db, user) if s["id"] == server_id),
        None,
    )
    if server is None or not (rows or browse):
        raise LookupError("Server unavailable")
    counts = Counter(decided[row["id"]][0].outcome for row in rows)
    text = query.strip().lower()
    chosen = {value for value in outcome.split(",") if value}
    rows = [
        row
        for row in rows
        if (not text or text in row["name"].lower())
        and (not chosen or decided[row["id"]][0].outcome in chosen)
    ]
    page = rows[offset : offset + limit]
    about = tool_inventory.descriptions(db, [row["id"] for row in page])
    items = []
    for row in page:
        found, waiting = decided[row["id"]]
        items.append(
            {
                "id": row["id"],
                "name": row["name"],
                "kind": row["kind"],
                "description": about.get(row["id"], ""),
                "outcome": found.outcome,
                "outcome_reason": found.reason,
                "after_sign_in": waiting,
            }
        )
    after = offset + len(page)
    return {
        "server": server,
        "items": items,
        "matched": len(rows),
        "outcomes": dict(counts),
        "nextCursor": str(after) if after < len(rows) else None,
    }
