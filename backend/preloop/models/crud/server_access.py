"""Member binding, visibility and administration for external tools."""

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from preloop.models import models


def snapshot_available(db: Session, account_id: str, data: dict[str, Any]) -> bool:
    """Never replay or disclose a team version that now references a private route."""
    sources = data.get("mcp_servers") or []
    tools = data.get("tools") or []
    names = {row.get("name") for row in sources if not row.get("server_id")}
    names.update(row.get("source") for row in tools if not row.get("server_id"))
    ids = {str(row["server_id"]) for row in [*sources, *tools] if row.get("server_id")}
    for selection in data.get("tool_sets") or []:
        for field in ("members", "rules"):
            names.update(item.get("server") for item in selection.get(field) or [])
    if not names and not ids:
        return True
    s = models.MCPServer
    blocked: set[str] = set()
    team: set[str] = set()
    for sid, label, personal in db.execute(
        select(s.id, s.name, private_sql(s)).where(s.account_id == account_id)
    ):
        if personal and str(sid) in ids:
            return False
        (blocked if personal else team).add(label)
    return not names.intersection(blocked - team)


def account_assets(db: Session, account_id: UUID, *, tools: bool) -> list[Any]:
    """Project team assets for account-wide compliance exports."""
    server, config = models.MCPServer, models.ToolConfiguration
    if tools:
        hidden = select(server.id).where(
            server.account_id == account_id, private_sql(server)
        )
        return list(
            db.scalars(
                select(config)
                .where(
                    config.account_id == account_id,
                    or_(
                        config.mcp_server_id.is_(None),
                        config.mcp_server_id.not_in(hidden),
                    ),
                )
                .order_by(config.created_at, config.id)
            )
        )
    from sqlalchemy.orm import defer

    return list(
        db.scalars(
            select(server)
            .options(defer(server.auth_config))
            .where(server.account_id == account_id, ~private_sql(server))
            .order_by(server.created_at, server.id)
        )
    )


def private_sql(server: Any) -> Any:
    """Mirror runner_mcp.private for projections before paging and aggregation."""
    return or_(
        server.only_me, and_(server.transport == "runner", ~server.runner_shared)
    )


def visible_sql(server: Any, viewer: Any) -> Any:
    """Intersect the caller's existing resource scope with personal access."""
    from preloop.services.runner_mcp import personal_id

    same = server.account_id == viewer.account_id
    return or_(
        and_(server.transport != "runner", ~server.only_me),
        and_(
            same,
            server.owner_user_id.is_not(None),
            or_(
                and_(server.transport == "runner", server.runner_shared),
                server.owner_user_id == personal_id(viewer),
            ),
        ),
    )


def visible_rule_sql(viewer: Any = None) -> Any:
    """Scope rule pages and totals even when no extension authorizer is installed."""
    server, config, rule = (
        models.MCPServer,
        models.ToolConfiguration,
        models.ToolAccessRule,
    )
    hidden = private_sql(server) if viewer is None else ~visible_sql(server, viewer)
    return (
        ~select(config.id)
        .join(server, server.id == config.mcp_server_id)
        .where(config.id == rule.tool_configuration_id, hidden)
        .correlate(rule)
        .exists()
    )


def shared_externally(db: Session, server_id: UUID) -> bool:
    """Account shares require separate revocation before changing audience."""
    share = models.ResourceShare
    return (
        db.scalar(
            select(share.id)
            .where(
                share.resource_type == "mcp_server",
                share.resource_id == server_id,
                share.revoked_at.is_(None),
            )
            .limit(1)
        )
        is not None
    )


def key_member(db: Session, caller: Any) -> UUID | None:
    """Prove exclusive member use from current issuance data, never the key name."""
    from . import upstream_connections

    if (
        not caller.api_key_id
        or caller.flow_execution_id
        or caller.runtime_session_id
        or caller.builtin_agent
        or caller.credential_type != "legacy"
    ):
        return None
    try:
        account = UUID(str(caller.account_id))
        key = UUID(str(caller.api_key_id))
        agent_id = (
            UUID(str(caller.managed_agent_id)) if caller.managed_agent_id else None
        )
    except ValueError:
        return None
    if agent_id is None:
        if caller.runtime_principal_type is not None:
            return None
        try:
            _, owner, personal = upstream_connections.standalone_principal(
                db, account, key
            )
        except upstream_connections.ConnectionUnavailableError:
            return None
        if not personal or not owner or str(owner) != str(caller.user_id):
            return None
        return db.scalar(
            select(models.User.id).where(
                models.User.id == owner,
                models.User.account_id == account,
                models.User.is_active,
            )
        )
    if caller.runtime_principal_type != "managed_agent" or str(
        caller.runtime_principal_id
    ) != str(agent_id):
        return None
    return exclusive_agent_member(db, account, agent_id, key)


#: Key context field naming the member who was signed in when Preloop issued an
#: agent's key, or who later confirmed the agent. Only the server writes it.
SIGNED_IN_MEMBER = "signed_in_member_id"

#: Why an agent cannot use its owner's private servers, as its owner reads it.
AGENT_REFUSALS = {
    "unavailable": "This agent has no active owner, so it cannot use private servers.",
    "inactive": "This agent is not active, so it cannot use your private servers.",
    "shared": (
        "This agent is shared with other accounts, so it cannot use your private "
        "servers."
    ),
    "others_start": (
        "Other people may start sessions on this agent without asking you, so it "
        "cannot use your private servers."
    ),
    "no_key": "This agent has no active key, so it cannot use your private servers.",
    "many_keys": (
        "This agent has more than one active key, so Preloop cannot tell that only "
        "you use it. Revoke the keys it does not need."
    ),
    "key_by_other": (
        "Someone else created this agent's key, so it cannot use your private "
        "servers. Onboard the agent again from your own sign-in."
    ),
    "set_up_by_other": (
        "Someone else set up this agent, so it cannot use your private servers. "
        "Onboard the agent again from your own sign-in."
    ),
    "not_onboarded": (
        "This agent was not onboarded from your own sign-in, so it cannot use your "
        "private servers."
    ),
    "unconfirmed": (
        "Preloop has no record that you were signed in when this agent's key was "
        "created, so the agent cannot use your private servers until you confirm "
        "that it is yours."
    ),
}


@dataclass(frozen=True)
class AgentMember:
    """The member an agent counts as, or why it counts as nobody.

    Attributes:
        member_id: The agent's owner when exclusive use is proven.
        refusal: A key of ``AGENT_REFUSALS`` when it is not.
        key_id: The only active key, when there is exactly one.
    """

    member_id: UUID | None = None
    refusal: str | None = None
    key_id: UUID | None = None

    @property
    def reason(self) -> str | None:
        """The refusal as one sentence for the agent's owner."""
        return AGENT_REFUSALS[self.refusal] if self.refusal else None


def signed_in_context(user: Any) -> dict[str, str]:
    """Key context that records a person's own sign-in at issuance.

    Args:
        user: The authenticated caller of the issuing request.

    Returns:
        The marker for a console or CLI sign-in. Empty for an API key, an
        operator acting as the member, a chat button or an agent's change.
    """
    from preloop.utils import permissions

    auth = vars(user)
    token = auth.get("_auth_token_data")
    if (
        not auth.get("_auth_session_digest")
        or auth.get("_auth_api_key") is not None
        or auth.get("_auth_impersonated")
        or (token is not None and token.claims.get("impersonated_by"))
        or auth.get("_auth_bound_channel_action")
        or permissions.current_mutation.get() is not None
    ):
        return {}
    return {SIGNED_IN_MEMBER: str(user.id)}


def exclusive_agent_member(
    db: Session, account: UUID, agent_id: UUID, key: UUID | None
) -> UUID | None:
    """Check the sole live issuance for an agent preview or an exact dispatch key."""
    return agent_member(db, account, agent_id, key).member_id


def agent_member(
    db: Session, account: UUID, agent_id: UUID, key: UUID | None
) -> AgentMember:
    """Decide whether an agent is used by its owner alone, from current data.

    Two kinds of agent qualify: one issued through Agent Access by its owner,
    and one its owner onboarded from their own sign-in. Either way the owner
    must have created its only active key. A share, a second key, a key made by
    anyone else, or consent for others to start sessions ends exclusive use.

    Args:
        db: Active session.
        account: The account the agent must belong to.
        agent_id: The agent.
        key: The key a live call presented, or None to ask about the agent.

    Returns:
        The owner, or the first reason the agent does not count as its owner.
    """
    a, c, k = models.ManagedAgent, models.ManagedAgentCredential, models.ApiKey
    issued, share, member = models.AgentAccess, models.ResourceShare, models.User
    enrolled = models.ManagedAgentEnrollment
    agent = db.execute(
        select(
            a.lifecycle_state,
            a.others_may_start_sessions,
            a.tool_set_id,
            a.enrolled_via,
            member.id.label("owner"),
            issued.user_id.label("issued_by"),
            issued.credential_id.label("issued_credential"),
            issued.tool_set_id.label("issued_set"),
            select(share.id)
            .where(
                share.resource_type == "managed_agent",
                share.resource_id == a.id,
                share.revoked_at.is_(None),
            )
            .exists()
            .label("shared"),
            select(enrolled.created_by_user_id)
            .where(
                enrolled.account_id == account,
                enrolled.managed_agent_id == a.id,
                enrolled.enrollment_type == "runtime_session_bootstrap",
            )
            .order_by(enrolled.created_at.desc(), enrolled.id.desc())
            .limit(1)
            .scalar_subquery()
            .label("set_up_by"),
        )
        .outerjoin(
            member,
            and_(
                member.id == a.owner_user_id,
                member.account_id == account,
                member.is_active,
            ),
        )
        .outerjoin(issued, and_(issued.agent_id == a.id, issued.account_id == account))
        .where(a.id == agent_id, a.account_id == account)
    ).one_or_none()
    if agent is None or agent.owner is None:
        return AgentMember(refusal="unavailable")
    if agent.lifecycle_state != "active":
        return AgentMember(refusal="inactive")
    if agent.shared:
        return AgentMember(refusal="shared")
    if agent.others_may_start_sessions == "allow":
        # Anyone in the account could drive the owner's tools through it. With
        # "ask me", the owner approves each session another person starts.
        return AgentMember(refusal="others_start")
    # An expired or half-revoked credential still counts as a second one.
    keys = db.execute(
        select(c, k)
        .join(k, k.id == c.api_key_id)
        .where(c.managed_agent_id == agent_id, c.status == "active")
        .limit(2)
        .execution_options(populate_existing=True)
    ).all()
    if len(keys) > 1:
        return AgentMember(refusal="many_keys")
    if not keys:
        return AgentMember(refusal="no_key")
    credential, api_key = keys[0]
    if (
        credential.account_id != account
        or credential.revoked_at is not None
        or api_key.account_id != account
        or not api_key.is_valid()
        or api_key.requires_machine_authorization
        or (key is not None and api_key.id != key)
    ):
        return AgentMember(refusal="no_key")
    if credential.created_by_user_id != agent.owner or api_key.user_id != agent.owner:
        return AgentMember(refusal="key_by_other", key_id=api_key.id)
    if agent.issued_credential is not None:
        # A private selection issued by its owner, still bound to that exact key.
        if (
            agent.issued_by == agent.owner
            and agent.issued_credential == credential.id
            and agent.issued_set is not None
            and agent.issued_set == agent.tool_set_id == api_key.tool_set_id
        ):
            return AgentMember(member_id=agent.owner, key_id=api_key.id)
        return AgentMember(refusal="not_onboarded", key_id=api_key.id)
    context = api_key.context_data if isinstance(api_key.context_data, dict) else {}
    if (
        agent.enrolled_via != "runtime_session_token"
        or context.get("credential_kind") != "managed_agent_durable"
        or str(context.get("managed_agent_id")) != str(agent_id)
        or "unattended_enrollment" in context
    ):
        # Enrollment tokens, device rollouts and agents registered by hand run
        # as a service, whoever holds the key that created them.
        return AgentMember(refusal="not_onboarded", key_id=api_key.id)
    if agent.set_up_by != agent.owner:
        return AgentMember(refusal="set_up_by_other", key_id=api_key.id)
    if context.get(SIGNED_IN_MEMBER) != str(agent.owner):
        return AgentMember(refusal="unconfirmed", key_id=api_key.id)
    return AgentMember(member_id=agent.owner, key_id=api_key.id)


def confirm_agent(db: Session, user: models.User, agent_id: UUID) -> AgentMember:
    """Record that the signed-in owner vouches for an agent's only key.

    Keys issued before Preloop recorded the sign-in cannot prove it. Everything
    else is checked again here, and on every later call.

    Args:
        db: Active session. The caller commits.
        user: The agent's owner, in their own console session.
        agent_id: The agent.

    Returns:
        The decision after the change. Unchanged when confirming cannot help.
    """
    a, k = models.ManagedAgent, models.ApiKey
    owned = db.scalar(
        select(a.id)
        .where(
            a.id == agent_id,
            a.account_id == user.account_id,
            a.owner_user_id == user.id,
        )
        .with_for_update()
    )
    if owned is None:
        return AgentMember(refusal="unavailable")
    current = agent_member(db, user.account_id, agent_id, None)
    marker = signed_in_context(user)
    if current.refusal != "unconfirmed" or not marker:
        return current
    api_key = db.scalars(
        select(k).where(k.id == current.key_id).with_for_update()
    ).one()
    api_key.context_data = {**(api_key.context_data or {}), **marker}
    db.flush()
    return agent_member(db, user.account_id, agent_id, None)


def owns_private(db: Session, user: models.User) -> bool:
    """Whether the member has a server that only they can use."""
    s = models.MCPServer
    return (
        db.scalar(
            select(s.id)
            .where(
                s.account_id == user.account_id,
                s.owner_user_id == user.id,
                private_sql(s),
            )
            .limit(1)
        )
        is not None
    )


def allowed(db: Session, user: models.User) -> bool:
    """Account administrators can still manage personal servers when restricted."""
    from .tool_sets import can_manage

    return bool(
        db.scalar(
            select(models.Account.member_private_servers).where(
                models.Account.id == user.account_id
            )
        )
        or can_manage(db, user)
    )


def check_creation(db: Session, user: models.User) -> bool:
    """Serialize private registration with offboarding and account settings."""
    from .membership_lifecycle import require_active_membership

    if getattr(user, "_auth_api_key", None) is not None:
        return False
    try:
        require_active_membership(db, account_id=user.account_id, user_id=user.id)
    except ValueError:
        return False
    return allowed(db, user)


def admin_rows(db: Session, account_id: UUID) -> list[dict[str, Any]]:
    """Project metadata without opening the provider secret or returning a URL."""
    from .member_display import member_label

    from .tool_inventory import recent_call_ids

    s, u = models.MCPServer, models.User
    rows = db.execute(
        select(s.id, s.name, s.url, s.transport, member_label(u))
        .outerjoin(u, and_(s.owner_user_id == u.id, s.account_id == u.account_id))
        .where(s.account_id == account_id, private_sql(s))
        .order_by(s.name, s.id)
    )
    result = []
    for sid, name, url, transport, owner in rows:
        try:
            host = urlsplit(url).hostname if transport != "runner" else "Local runner"
        except ValueError:
            host = None
        found = recent_call_ids(account_id, sid, 1)
        last = db.scalar(
            select(found.c.timestamp).order_by(found.c.timestamp.desc()).limit(1)
        )
        result.append(dict(id=sid, name=name, host=host, owner=owner, last_use=last))
    return result


def change(db: Session, server: models.MCPServer, only_me: bool) -> None:
    """Retain server and rule identities and invalidate stale dispatch reviews."""
    if server.transport == "runner":
        server.runner_shared = not only_me
    else:
        server.only_me = only_me
    server.grant_revision = uuid4()
    db.commit()


def revoke_private(db: Session, account_id: UUID, user_id: UUID) -> None:
    """Remove secrets and bindings in the membership revocation transaction."""
    from .upstream_mcp_oauth import crud_upstream_mcp_oauth

    s = models.MCPServer
    for server in db.scalars(
        select(s)
        .where(s.account_id == account_id, s.owner_user_id == user_id, private_sql(s))
        .with_for_update()
    ):
        crud_upstream_mcp_oauth.invalidate(db, server.id)
        db.delete(server)


def dispatch_allowed(db: Session, server: models.MCPServer, caller: Any) -> bool:
    """Revalidate the live credential and owner, including after approval waits."""
    from preloop.services.runner_mcp import personal_id

    owner = personal_id(caller)
    if (
        not owner
        or owner != server.owner_user_id
        or str(caller.account_id) != str(server.account_id)
        or (getattr(caller, "api_key_id", None) and key_member(db, caller) != owner)
    ):
        return False
    user = db.scalar(
        select(models.User).where(
            models.User.id == owner,
            models.User.account_id == server.account_id,
            models.User.is_active,
        )
    )
    return bool(user and allowed(db, user))


def set_hidden(db: Session, user: models.User, server_id: UUID, hidden: bool) -> None:
    """Update just this membership, preserving other simultaneous preferences."""
    current = db.scalars(
        select(models.User)
        .where(models.User.account_id == user.account_id, models.User.id == user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()
    ids = set(current.hidden_mcp_servers)
    if hidden:
        ids.add(server_id)
    else:
        ids.discard(server_id)
    current.hidden_mcp_servers = sorted(ids)
    db.commit()


def set_policy(db: Session, account_id: UUID, enabled: bool) -> None:
    """Serialize changes with private registration."""
    from . import crud_account

    account = crud_account.lock_for_update(db, account_id=account_id)
    account.member_private_servers = enabled
    db.commit()


def dependencies(
    db: Session, server: models.MCPServer, user: models.User
) -> dict[str, Any]:
    """Bind the audience review to the current route identities and dependencies."""
    from preloop.services.mcp_config_service import (
        DEFAULT_TOOL_SERVER,
        _normalize_tool_entry,
    )
    from preloop.services.mcp_tool_collisions import exposed_tool_name
    from preloop.services.runner_mcp import private
    from . import tool_sets

    sid, account = server.id, server.account_id
    c, r = models.ToolConfiguration, models.ToolAccessRule
    sets, members, overrides = models.ToolSet, models.ToolSetMember, models.ToolSetRule
    flow, agent = models.Flow, models.ManagedAgent
    assignment = models.UpstreamAssignment
    names = {exposed_tool_name(server.tool_prefix, tool.name) for tool in server.tools}
    rules = db.execute(
        select(r.id, c.tool_name, r.action, c.managed_agent_id)
        .join(c, c.id == r.tool_configuration_id)
        .where(c.account_id == account, c.mcp_server_id == sid)
        .order_by(r.id)
    ).all()
    affected = db.execute(
        select(sets.id, sets.name)
        .where(
            sets.account_id == account,
            sets.id.in_(
                select(members.tool_set_id)
                .where(members.mcp_server_id == sid)
                .union(
                    select(overrides.tool_set_id).where(overrides.mcp_server_id == sid)
                )
            ),
        )
        .order_by(sets.id)
    ).all()
    flows = []
    for fid, label, sources, tools in db.execute(
        select(flow.id, flow.name, flow.allowed_mcp_servers, flow.allowed_mcp_tools)
        .where(flow.account_id == account)
        .order_by(flow.id)
    ):
        if server.name in (sources or []) or any(
            ref
            and (
                ref[0] == server.name
                or (ref[0] == DEFAULT_TOOL_SERVER and ref[1] in names)
            )
            for ref in map(_normalize_tool_entry, tools or [])
        ):
            flows.append((fid, label))
    linked = {rule.managed_agent_id for rule in rules}
    linked.update(
        db.scalars(
            select(assignment.agent_id).where(
                assignment.server_id == sid, assignment.agent_id.is_not(None)
            )
        )
    )
    selected_sets = {row.id for row in affected}
    agents = [
        (aid, label)
        for aid, label, sources, selected in db.execute(
            select(
                agent.id,
                agent.display_name,
                agent.managed_mcp_servers,
                agent.tool_set_id,
            )
            .where(agent.account_id == account)
            .order_by(agent.id)
        )
        if selected in selected_sets
        or server.name in (sources or [])
        or str(sid) in (sources or [])
        or aid in linked
    ]
    from preloop.plugins import account_hooks
    from preloop.utils.permissions import user_holds_permission

    admin = tool_sets.can_manage(db, user)

    def labels(rows: list[Any], model: Any, kind: str, permission: str) -> list[str]:
        """Name readable dependencies and count the rest without revealing labels."""
        if not rows:
            return []
        if not admin and not user_holds_permission(db, user, permission):
            return [f"{len(rows)} affected"]
        if account_hooks.get_authorizer() is None:
            return sorted(label for _, label in rows)
        records = db.scalars(
            select(model).where(
                model.account_id == account, model.id.in_([key for key, _ in rows])
            )
        ).all()
        allowed = {
            row.id
            for row in account_hooks.filter_viewable(db, user, kind, list(records))
        }
        result = sorted(label for key, label in rows if key in allowed)
        if len(result) < len(rows):
            result.append(f"{len(rows) - len(result)} more affected")
        return result

    inaccessible = hidden_sets(db, user) if admin and affected else selected_sets
    selections = sorted(row.name for row in affected if row.id not in inaccessible)
    if len(selections) < len(affected):
        selections.append(f"{len(affected) - len(selections)} affected")

    return dict(
        only_me=private(server),
        connection_mode=server.connection_mode,
        rules=[f"{rule.tool_name} ({rule.action})" for rule in rules],
        sets=selections,
        flows=labels(flows, flow, account_hooks.VISIBLE_FLOW, "view_flows"),
        agents=labels(
            agents, agent, account_hooks.VISIBLE_MANAGED_AGENT, "manage_agents"
        ),
        revision=tool_sets.review_digest(
            [
                sid,
                server.grant_revision,
                server.name,
                private(server),
                sorted(names),
                [tuple(row) for row in rules],
                [tuple(row) for row in affected],
                flows,
                agents,
            ]
        ),
    )


def lock_private(db: Session, account_id: UUID, server_id: UUID) -> bool:
    """Recheck visibility under lock before an administrator removes a server."""
    s = models.MCPServer
    return (
        db.scalar(
            select(s.id)
            .where(s.id == server_id, s.account_id == account_id, private_sql(s))
            .with_for_update()
        )
        is not None
    )


def hidden_sets(db: Session, user: models.User) -> set[UUID]:
    """Withhold whole selections, so an editor can never save a partial rule set."""
    server, ts = models.MCPServer, models.ToolSet

    def selections(item: Any) -> Any:
        """Find selections or decision overrides referring to an unavailable route."""
        return (
            select(item.tool_set_id)
            .join(server, server.id == item.mcp_server_id)
            .join(ts, ts.id == item.tool_set_id)
            .where(ts.account_id == user.account_id, ~visible_sql(server, user))
        )

    return set(
        db.scalars(
            selections(models.ToolSetMember).union(selections(models.ToolSetRule))
        )
    )


def check_selection(
    db: Session, user: models.User, set_id: UUID | None, entries: list[Any]
) -> None:
    """Check proposed and stored references before review, replacement or removal."""
    if set_id is not None and set_id in hidden_sets(db, user):
        raise LookupError("Tool set unavailable")
    ids = {row.mcp_server_id for row in entries if row.mcp_server_id}
    if ids:
        s = models.MCPServer
        if ids != set(
            db.scalars(
                select(s.id).where(
                    s.account_id == user.account_id, s.id.in_(ids), visible_sql(s, user)
                )
            )
        ):
            raise LookupError("Server unavailable")


def flow_views(db: Session, user: models.User, rows: list[Any]) -> list[Any]:
    """Remove inaccessible route labels on copies, leaving stored ceilings intact."""
    from copy import copy
    from preloop.services.mcp_config_service import (
        _normalize_tool_entry,
        DEFAULT_TOOL_SERVER,
    )
    from preloop.services.mcp_tool_collisions import exposed_tool_name

    if not rows or not any(
        getattr(row, "allowed_mcp_servers", None)
        or getattr(row, "allowed_mcp_tools", None)
        for row in rows
    ):
        return rows
    s, t = models.MCPServer, models.MCPTool
    if (
        db.scalar(
            select(s.id)
            .where(s.account_id == user.account_id, ~visible_sql(s, user))
            .limit(1)
        )
        is None
    ):
        return rows
    names: set[str] = set()
    tools: set[str] = set()
    public: set[str] = set()
    team: set[str] = set()
    for name, prefix, upstream, visible in db.execute(
        select(s.name, s.tool_prefix, t.name, visible_sql(s, user))
        .outerjoin(t, t.mcp_server_id == s.id)
        .where(s.account_id == user.account_id)
    ):
        (team if visible else names).add(name)
        if upstream:
            (public if visible else tools).add(exposed_tool_name(prefix, upstream))
    names -= team
    if not names and not tools:
        return rows

    def keep(entry: Any) -> bool:
        """Prefer public tools where a name is shared by independent routes."""
        ref = _normalize_tool_entry(entry)
        return not ref or (
            ref[0] not in names
            and not (ref[0] == DEFAULT_TOOL_SERVER and ref[1] in tools - public)
        )

    output = []
    for row in rows:
        if not (row.allowed_mcp_servers or row.allowed_mcp_tools):
            output.append(row)
            continue
        view = copy(row)
        view.__dict__["allowed_mcp_servers"] = (
            [name for name in row.allowed_mcp_servers or [] if name not in names]
            if row.allowed_mcp_servers
            else row.allowed_mcp_servers
        )
        view.__dict__["allowed_mcp_tools"] = (
            [item for item in row.allowed_mcp_tools or [] if keep(item)]
            if row.allowed_mcp_tools
            else row.allowed_mcp_tools
        )
        output.append(view)
    return output
