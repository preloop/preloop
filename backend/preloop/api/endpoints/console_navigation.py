"""Project permitted destinations before asking which of them have content."""

from hashlib import sha256
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.approval_credentials import is_pairing_key
from preloop.api.auth.permissions import get_user_permissions
from preloop.api.endpoints.features import policies_console_enabled
from preloop.models import models
from preloop.models.crud import (
    console_navigation,
    console_outcome,
    console_preference,
    console_search,
    tool_sets,
)
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.plugins.base import get_plugin_manager
from preloop.services.console_groups import build_run_filter
from preloop.services.member_scope import own_work_user_id
from preloop.utils.permissions import members_have_full_access

router = APIRouter()

# Permissions that let a person create what the outcomes need: agents, tools,
# rules, people and flows. Holding any of them makes the sidebar follow the
# account; otherwise it follows the person's own work.
SETS_UP = frozenset(
    (
        "manage_account",
        "manage_agents",
        "manage_tools",
        "manage_policies",
        "manage_users",
        "edit_flows",
    )
)


class ConsoleNavigation(BaseModel):
    """Children in display order. Missing entries are unavailable."""

    scope: str
    permission_revision: str
    preview_access: bool
    basis: console_navigation.Basis
    children: dict[str, list[str]]
    exists: dict[str, bool]
    sections: list[str]
    outcomes: list[str]


def operator_id(
    request: Request,
    response: Response,
    user: models.User = Depends(get_current_active_user),
) -> UUID | None:
    """Use only the verified delegation set by session authentication."""
    response.headers["Cache-Control"] = "private, no-store"
    if getattr(user, "_auth_api_key", None) is not None:
        raise HTTPException(403, "Sign in to use the console.")
    operator = getattr(request.state, "impersonated_by", None)
    return UUID(str(operator)) if operator is not None else None


def reader_id(
    request: Request,
    response: Response,
    user: models.User = Depends(get_current_active_user),
) -> UUID | None:
    """Admit a paired phone to a console read, besides a console sign-in.

    Only for the reads behind the phone's Inbox and Home. The phone reads as
    the person who paired it, with that person's permissions and own-work
    scope, and a key never carries a delegation. Every other API key is
    refused. Nothing that writes may depend on this.
    """
    if is_pairing_key(getattr(user, "_auth_api_key", None)):
        response.headers["Cache-Control"] = "private, no-store"
        return None
    return operator_id(request, response, user)


def permitted_children(db: Session, user: models.User) -> dict[str, list[str]]:
    """Intersect the active membership's permissions, authorizer and route flags."""
    features = get_plugin_manager().get_enabled_features()["features"]
    permissions = (
        None if members_have_full_access() else set(get_user_permissions(user, db))
    )
    context = AuthorizationContext(db=db, user=user, account_id=user.account_id)
    checked: dict[str, bool] = {}

    def can(action: str) -> bool:
        if action not in checked:
            checked[action] = (
                permissions is None or action in permissions
            ) and authorize(context, action).allowed
        return checked[action]

    users = features.get("user_management") is True
    teams = features.get("team_management") is True
    flows = can("view_flows")
    policies = can("view_policies")
    sessions = can("view_runtime_sessions")
    audit = can("view_audit_logs")
    cost = can("view_cost")
    agents = can("view_agents")
    invite = (users or teams) and can("invite_users")
    children: dict[str, list[str]] = {}

    def add(entry: str, child: str, allowed: bool = True) -> None:
        if allowed:
            children.setdefault(entry, []).append(child)

    add("home", "briefing")
    add("inbox", "attention")
    add("inbox", "approvals", can("view_approvals"))
    add("agents", "agents", agents)
    add("people", "members", users and can("view_users"))
    add("people", "roles", features.get("rbac") is True and can("view_users"))
    add("people", "teams", teams and can("view_teams"))
    add("people", "invitations", invite or ((users or teams) and can("view_users")))
    add(
        "people",
        "grants",
        (users and (can("manage_account") or can("view_users")))
        or (features.get("account_hierarchy") is True and can("manage_users")),
    )
    add(
        "devices",
        "devices",
        features.get("fleet_coverage") is True and can("view_device_fleet"),
    )
    add("tools", "tools", can("view_tools") or policies)
    add("models", "models", can("view_ai_models"))
    add(
        "rules",
        "rules",
        policies
        and (
            user.is_superuser
            or features.get("policies_console", policies_console_enabled())
        ),
    )
    add("flows", "flows", flows)
    add("flows", "trackers", can("view_trackers"))
    add("flows", "runners", flows)
    add("runs", "runs", flows)
    add("sessions", "sessions", sessions)
    add("audit", "events", audit)
    add("audit", "records", audit or policies)
    add("audit", "artifacts", sessions)
    add("spend", "spend", cost)
    add("reports", "delivery", flows)
    add(
        "reports",
        "weekly",
        features.get("governance_review") is True and (policies or cost),
    )
    add("reports", "compliance", agents)
    add("invite", "invite", invite)
    add("settings", "account", can("manage_account") or can("view_billing"))
    add("settings", "personal")
    add("emergency", "emergency", can("manage_kill_switch"))
    # Map is a tab of Home, shown only with at least one readable source.
    sources = ("agents", "people", "devices", "tools", "models", "rules", "flows")
    add("home", "map", any(entry in children for entry in sources))
    return children


def navigation_basis(db: Session, user: models.User) -> console_navigation.Basis:
    """Whether this membership sets the account up or uses what others set up.

    Args:
        db: Request session.
        user: Effective membership, including during delegation.

    Returns:
        ``account`` without roles or for a person holding any permission in
        ``SETS_UP``; ``personal`` otherwise. Only presentation follows from
        it: what the person may open does not change.
    """
    if members_have_full_access() or user.is_superuser:
        return "account"
    held = set(get_user_permissions(user, db))
    return "account" if held & SETS_UP else "personal"


def plan_readable(db: Session, user: models.User) -> bool:
    """Whether the account has a rollout plan this person can read.

    An editor reads the whole plan; anyone else only once they own a step.

    Args:
        db: Active session.
        user: The caller.

    Returns:
        True when Find should list "Rollout plan".
    """
    from preloop.api.endpoints.console_outcomes import can_edit_outcomes
    from preloop.models.crud import console_outcome, console_plan

    chosen = console_outcome.list_outcomes(db, user.account_id)
    if not console_plan.plan_active(db, user.account_id, chosen):
        return False
    return can_edit_outcomes(db, user) or bool(console_plan.owned_by(db, user))


@router.get("/navigation")
def read_navigation(
    user: models.User = Depends(get_current_active_user),
    operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> ConsoleNavigation:
    """Return one scoped navigation mask without mutating presentation."""
    children = permitted_children(db, user)
    if plan_readable(db, user):
        children.setdefault("home", []).append("plan")
    scope = console_preference.scope_key(user, operator)
    owner = own_work_user_id(db, user)
    preview = "tools" in children and tool_sets.can_manage(db, user)
    basis = navigation_basis(db, user)
    revision = sha256(
        f"{scope}:{owner}:{children}:{preview}:{basis}".encode()
    ).hexdigest()
    bits, sections = console_navigation.existence(db, user, children, owner, basis)
    return ConsoleNavigation(
        scope=scope,
        permission_revision=revision,
        preview_access=preview,
        basis=basis,
        children=children,
        exists=bits,
        sections=sections,
        outcomes=[
            row.choice for row in console_outcome.list_outcomes(db, user.account_id)
        ],
    )


class ConsoleNameQuery(BaseModel):
    """Keep typed words in the request body and bind them to the active scope."""

    scope: str = Field(min_length=64, max_length=64)
    # PostgreSQL text cannot hold NUL, so a question with it is invalid input.
    query: str = Field(min_length=1, max_length=256, pattern=r"^[^\x00]*$")
    kinds: set[console_search.Kind] = Field(
        default_factory=lambda: set[console_search.Kind](
            ("agent", "flow", "server", "model", "person", "run", "pull_request")
        )
    )


@router.post("/search", response_model_exclude_none=True)
def search_names(
    query: ConsoleNameQuery,
    user: models.User = Depends(get_current_active_user),
    operator: UUID | None = Depends(operator_id),
    db: Session = Depends(get_db_session),
) -> list[console_search.NameMatch]:
    """Read only permitted names in the effective membership's current account."""
    if query.scope != console_preference.scope_key(user, operator):
        raise HTTPException(403, "The active account changed.")
    children = permitted_children(db, user)
    kinds: set[console_search.Kind] = set()
    if "agents" in children.get("agents", []):
        kinds.add("agent")
    if "flows" in children.get("flows", []):
        kinds.add("flow")
    if "models" in children.get("models", []):
        kinds.add("model")
    if "runs" in children.get("runs", []):
        kinds.update(("run", "pull_request"))
    if "members" in children.get("people", []):
        kinds.add("person")
    if "tools" in children and "server" in query.kinds:
        context = AuthorizationContext(db=db, user=user, account_id=user.account_id)
        if (
            members_have_full_access()
            or "view_mcp_servers" in get_user_permissions(user, db)
        ) and authorize(context, "view_mcp_servers").allowed:
            kinds.add("server")
    asked = query.kinds & kinds
    found = console_search.find_names(db, user, asked, query.query)
    if asked & {"run", "pull_request"}:
        # The same rows the person may open in Runs.
        scope = build_run_filter(db, user, as_of=None)
        found += console_search.find_runs(db, scope, asked, query.query)
    return found
