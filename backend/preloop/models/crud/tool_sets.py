"""Tenant-scoped tool-set persistence and request-scoped membership snapshots."""

import hashlib
import json
import time
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import String, Uuid, cast, func, literal, or_, select, union_all
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_label
from preloop.models import models
from preloop.models.crud import crud_account, crud_role, oauth_mcp_connection
from preloop.models.crud.approval_workflow import MEMBER_RULE
from preloop.models.crud.tool_inventory import page
from preloop.plugins.account_hooks import AuthorizationContext, authorize

if TYPE_CHECKING:
    from preloop.services.policy.schema import PolicyToolSet
    from preloop.services.code_call_inspection import Profile

Member = tuple[UUID | None, str | None]


def can_manage(db: Session, user: models.User) -> bool:
    """Require a primary user, superuser or explicit account-management role.

    The account authorizer can refuse any of them.
    """
    context = AuthorizationContext(db=db, user=user, account_id=user.account_id)
    if not authorize(context, "manage_account").allowed:
        return False
    if user.is_superuser:
        return True
    account = crud_account.get(db, id=user.account_id)
    return bool(
        account
        and (
            account.primary_user_id == user.id
            or "manage_account"
            in crud_role.get_effective_permissions(
                db, user_id=user.id, account_id=user.account_id
            )
        )
    )


#: A person said that a tool its server does not mark only reads. The rule is
#: void as soon as the server marks the tool as a change.
TREAT_AS_READ = "treat_as_read"


@dataclass(frozen=True)
class ToolSurface:
    """Membership for one authenticated request, keyed by upstream identity."""

    enabled: bool
    include_builtins: bool
    members: frozenset[Member]

    name: str = ""
    read_only_tools: frozenset[Member] | None = None
    rules: dict[Member, str] = field(default_factory=dict)
    inherited: tuple["ToolSurface", ...] = ()

    approve_changes: bool = False
    presets: dict[Member, str] = field(default_factory=dict)
    profiles: dict[Member, "Profile"] = field(default_factory=dict)

    # A private agent rule is additive. A policy refusal or hold still wins.
    write_workflows: dict[Member, UUID] = field(default_factory=dict)

    def decision(
        self, server_id: UUID | None, name: str, arguments: dict[str, Any] | None = None
    ) -> tuple[str, str, str]:
        """Return the strictest decision, its set, and the matching rule."""
        identity = (server_id, name)
        # Polling is part of the original invocation. _can_poll_approval
        # verifies its owner before reading state, and replay checks the
        # original route again. Never exempt a same-named proxy or a disabled set.
        if identity == (None, "get_approval_status") and self.enabled:
            for other in self.inherited:
                match = other.decision(server_id, name, arguments)
                if match[0] == "deny":
                    return match
            return "allow", self.name, "Own approval status"
        selected = identity in self.members or (
            self.include_builtins
            if server_id is None
            else (server_id, None) in self.members
        )
        if not self.enabled or not selected:
            return (
                "deny",
                self.name,
                "Tool set disabled" if not self.enabled else "Outside selection",
            )
        from preloop.services.code_call_profiles import inspect_arguments

        action = self.rules.get(identity, "allow")
        preset = self.presets.get(identity)
        profile = self.profiles.get(identity)
        # Discovery has no arguments. Callers must supply the actual argument
        # map, including an empty one, before holding or executing a call.
        if profile and arguments is not None:
            reading = (
                inspect_arguments(profile, arguments)
                if set(arguments) == {profile.argument}
                else None
            )
            read = bool(reading and reading["read_only"])
            if (
                preset == "code_no_delete"
                and reading
                and any(
                    request["method"] == "DELETE" for request in reading["requests"]
                )
            ):
                return "deny", self.name, "Delete request"
        else:
            read = bool(profile) or (
                self.read_only_tools is not None and identity in self.read_only_tools
            )
        if self.read_only_tools is not None and not read:
            if not self.approve_changes:
                return "deny", self.name, "Read-only"
            if action != "deny":
                action = "require_approval"
        elif preset and profile and read and action == "require_approval":
            action = "allow"
        result = (action, self.name, name if identity in self.rules else "Selection")
        for other in self.inherited:
            match = other.decision(server_id, name, arguments)
            if match[0] == "deny":
                return match
            if match[0] == "require_approval" and result[0] == "allow":
                result = match
        return result

    def allows(self, server_id: UUID | None, name: str) -> bool:
        """Check a concrete dispatch identity."""
        return self.decision(server_id, name)[0] != "deny"


def snapshot(db: Session, row: models.ToolSet) -> ToolSurface:
    """Resolve positive read-only hints for the selected inventory."""
    return surface_from(
        db,
        account_id=row.account_id,
        name=row.name,
        enabled=row.enabled,
        include_builtins=row.include_builtins,
        read_only=row.read_only,
        approve_changes=row.approve_changes,
        presets=rule_presets(row),
        members={(m.mcp_server_id, m.tool_name) for m in row.members},
        rules={(r.mcp_server_id, r.tool_name): r.decision for r in row.rules},
    )


def is_read(hints: Any, preset: str | None = None) -> bool:
    """A read is what the server marks as one, or a person treats as one.

    A person decides only where the server says nothing. An explicit "this
    changes something" always wins.
    """
    hint = hints.get("readOnlyHint") if isinstance(hints, dict) else None
    return hint is True or (hint is None and preset == TREAT_AS_READ)


def rule_presets(row: models.ToolSet) -> dict[Member, str]:
    """Collect conditional decisions when previewing or copying a saved set."""
    return {(r.mcp_server_id, r.tool_name): r.preset for r in row.rules if r.preset}


def surface_from(
    db: Session,
    *,
    name: str,
    enabled: bool,
    include_builtins: bool,
    read_only: bool,
    members: set[Member],
    rules: dict[Member, str],
    account_id: UUID,
    approve_changes: bool = False,
    presets: dict[Member, str] | None = None,
) -> ToolSurface:
    """Build the runtime surface for saved or unsaved set settings.

    Args:
        db: Database session, read only.
        name: Set name reported as the controlling source.
        enabled: Whether the set is enabled.
        include_builtins: Whether built-in tools are selected.
        read_only: Whether only tools hinted read-only stay callable.
        members: Selected ``(server_id, tool_name)`` identities.
        rules: Set-specific decisions keyed by identity.
        account_id: Owner of the selected tools and inspection settings.
        approve_changes: Require approval for writes and unknown calls.
        presets: Conditional decisions for code tools.

    Returns:
        The surface the MCP endpoint would enforce for these settings.
    """
    from preloop.tools.builtin_defs import BUILTIN_TOOL_ANNOTATIONS

    selected = frozenset(members)
    reads: set[Member] | None = None
    presets = presets or {}
    profiles: dict[Member, Profile] = {}
    server_ids = {server_id for server_id, _ in members if server_id}
    if read_only or approve_changes:
        reads = {
            (None, tool_name)
            for tool_name, hints in BUILTIN_TOOL_ANNOTATIONS.items()
            if hints.get("readOnlyHint") is True
        }
        tool = models.MCPTool
        for server_id, tool_name, hints in db.execute(
            select(tool.mcp_server_id, tool.name, tool.annotations).where(
                tool.mcp_server_id.in_(server_ids)
            )
        ):
            if is_read(hints, presets.get((server_id, tool_name))):
                reads.add((server_id, tool_name))
    if reads is not None or presets:
        from preloop.services.code_call_profiles import EXECUTOR_NAMES, resolve_profile

        tool, server, config = (
            models.MCPTool,
            models.MCPServer,
            models.ToolConfiguration,
        )
        settings = {
            (sid, name): custom.get("code_inspection")
            for sid, name, custom in db.execute(
                select(
                    config.mcp_server_id, config.upstream_name, config.custom_config
                ).where(
                    config.account_id == account_id,
                    config.managed_agent_id.is_(None),
                    config.mcp_server_id.in_(server_ids),
                    config.upstream_name.in_(EXECUTOR_NAMES),
                )
            )
            if isinstance(custom, dict)
        }
        for sid, url, tool_name, schema in db.execute(
            select(server.id, server.url, tool.name, tool.input_schema)
            .join(tool, tool.mcp_server_id == server.id)
            .where(
                server.account_id == account_id,
                server.id.in_(server_ids),
                tool.name.in_(EXECUTOR_NAMES),
            )
        ):
            identity = (sid, tool_name)
            if reads is None and identity not in presets:
                continue
            profile = resolve_profile(url, tool_name, schema, settings.get(identity))
            if profile:
                profiles[identity] = profile
    return ToolSurface(
        enabled,
        include_builtins,
        selected,
        name,
        frozenset(reads) if reads is not None else None,
        dict(rules),
        approve_changes=approve_changes and not read_only,
        presets=presets,
        profiles=profiles,
    )


@dataclass(frozen=True)
class AssignmentSource:
    """One assignment that contributes a set to a caller's ceiling."""

    source: Literal["member", "team", "agent", "client"]
    label: str
    tool_set_id: UUID


def assignment_sources(
    db: Session,
    account_id: UUID,
    *,
    user_id: UUID | None = None,
    agent_id: UUID | None = None,
    bound_id: UUID | None = None,
) -> list[AssignmentSource]:
    """List the assignments ``resolve`` intersects, with where each comes from.

    Args:
        db: Database session, read only.
        account_id: Account that owns every returned row.
        user_id: Member whose direct and team assignments apply.
        agent_id: Managed agent whose assignment applies.
        bound_id: Set bound to the connected client or key, if any.

    Returns:
        Sources in a stable order: client binding, member, teams, agent.
    """
    sources: list[AssignmentSource] = []
    if bound_id:
        sources.append(AssignmentSource("client", "Client binding", bound_id))
    if user_id:
        member = db.execute(
            select(
                member_label(models.User).label("name"), models.User.tool_set_id
            ).where(models.User.account_id == account_id, models.User.id == user_id)
        ).first()
        if member and member.tool_set_id:
            sources.append(AssignmentSource("member", member.name, member.tool_set_id))
        team = models.Team
        for name, set_id in db.execute(
            select(team.name, team.tool_set_id)
            .join(models.TeamMembership, models.TeamMembership.team_id == team.id)
            .where(
                team.account_id == account_id,
                models.TeamMembership.user_id == user_id,
                team.tool_set_id.is_not(None),
            )
            .order_by(team.name, team.id)
        ):
            if set_id:
                sources.append(AssignmentSource("team", name, set_id))
    if agent_id:
        agent = db.execute(
            select(
                models.ManagedAgent.display_name, models.ManagedAgent.tool_set_id
            ).where(
                models.ManagedAgent.account_id == account_id,
                models.ManagedAgent.id == agent_id,
            )
        ).first()
        if agent and agent.tool_set_id:
            sources.append(
                AssignmentSource("agent", agent.display_name, agent.tool_set_id)
            )
    return sources


def member_assignment_sources(
    db: Session, account_id: UUID, user_ids: set[UUID]
) -> dict[UUID, list[AssignmentSource]]:
    """Member and team sources for many members in two queries.

    Args:
        db: Database session, read only.
        account_id: Account that owns every returned row.
        user_ids: Members to look up.

    Returns:
        Sources per member, in the order ``assignment_sources`` uses.
    """
    found: dict[UUID, list[AssignmentSource]] = {user: [] for user in user_ids}
    if not user_ids:
        return found
    user = models.User
    for user_id, name, set_id in db.execute(
        select(user.id, member_label(user), user.tool_set_id).where(
            user.account_id == account_id,
            user.id.in_(user_ids),
            user.tool_set_id.is_not(None),
        )
    ):
        if set_id is not None:
            found[user_id].append(AssignmentSource("member", name, set_id))
    team = models.Team
    membership = models.TeamMembership
    for user_id, name, set_id in db.execute(
        select(membership.user_id, team.name, team.tool_set_id)
        .join(membership, membership.team_id == team.id)
        .where(
            team.account_id == account_id,
            membership.user_id.in_(user_ids),
            team.tool_set_id.is_not(None),
        )
        .order_by(team.name, team.id)
    ):
        if set_id:
            found[user_id].append(AssignmentSource("team", name, set_id))
    return found


def get_set(db: Session, account_id: UUID, set_id: UUID) -> models.ToolSet | None:
    """Read one set without locking, only within the given account."""
    return db.scalar(
        select(models.ToolSet).where(
            models.ToolSet.account_id == account_id, models.ToolSet.id == set_id
        )
    )


def validate_proposal(
    db: Session, account_id: UUID, members: set[Member], rules: dict[Member, str]
) -> None:
    """Apply ``save``'s ownership and inventory checks without writing or locking.

    Args:
        db: Database session, read only.
        account_id: Account that must own every referenced server.
        members: Proposed selection.
        rules: Proposed set-specific decisions.

    Raises:
        LookupError: A server belongs to another account or does not exist,
            or a selected tool is not in the discovered inventory.
    """
    servers = {server for server, _ in members.union(rules) if server is not None}
    owned = set(
        db.scalars(
            select(models.MCPServer.id).where(
                models.MCPServer.account_id == account_id,
                models.MCPServer.id.in_(servers),
            )
        )
    )
    if servers != owned:
        raise LookupError("Server unavailable")
    inventory = set(
        db.execute(
            select(models.MCPTool.mcp_server_id, models.MCPTool.name).where(
                models.MCPTool.mcp_server_id.in_(owned)
            )
        ).tuples()
    )
    if any(
        server and tool and (server, tool) not in inventory for server, tool in members
    ):
        raise LookupError("Upstream tool unavailable")


def agent_limit(
    db: Session,
    account_id: UUID,
    agent_id: UUID | str,
    *,
    owner_id: UUID | None = None,
) -> ToolSurface | None:
    """Apply a private allow list and the current owner's limits to a machine.

    A managed principal does not carry a user id. Never authenticate the
    owner or the issuer as the caller to obtain these additional limits.
    """
    access, agent = models.AgentAccess, models.ManagedAgent
    pair = db.execute(
        select(access, agent.owner_user_id, agent.tool_set_id)
        .join(agent, agent.id == access.agent_id)
        .where(
            access.account_id == account_id,
            access.agent_id == agent_id,
            agent.account_id == account_id,
        )
    ).first()
    if not pair:
        return None
    receipt, current_owner, set_id = pair
    owner_id = owner_id or current_owner
    selection = receipt.selection or {}
    if not owner_id or not selection or not set_id or set_id != receipt.tool_set_id:
        raise LookupError("Agent selection unavailable")
    if not db.scalar(
        select(models.User.id).where(
            models.User.account_id == account_id,
            models.User.id == owner_id,
            models.User.is_active,
        )
    ):
        raise LookupError("Agent owner unavailable")
    reads = {(UUID(s), t) for s, t in selection["reads"]}
    writes = {(UUID(s), t) for s, t in selection["writes"]}
    trusted = {(UUID(s), t) for s, t in selection.get("treat_as_read", [])}
    workflows: dict[Member, UUID] = {}
    if writes:
        workflow_id = UUID(selection["workflow_id"])
        workflow = models.ApprovalWorkflow
        if not db.scalar(
            select(workflow.id).where(
                workflow.account_id == account_id,
                workflow.id == workflow_id,
                workflow.workflow_type != MEMBER_RULE,
                workflow.timeout_decision == "decline",
            )
        ):
            raise LookupError("Approval route unavailable")
        workflows = {identity: workflow_id for identity in writes}
    # A disappearing hint can never turn a reviewed read into a write.
    tool = models.MCPTool
    known = {
        (server_id, name): hints
        for server_id, name, hints in db.execute(
            select(tool.mcp_server_id, tool.name, tool.annotations)
            .join(models.MCPServer, models.MCPServer.id == tool.mcp_server_id)
            .where(
                models.MCPServer.account_id == account_id,
                tool.mcp_server_id.in_({s for s, _ in reads | trusted}),
                ~tool.shadowed,
            )
        )
    }
    allowed = {item for item in reads if is_read(known.get(item))}
    allowed |= {
        item
        for item in trusted
        if item in known and is_read(known[item], TREAT_AS_READ)
    }
    inherited = resolve(db, account_id, None, None, user_id=owner_id)
    return ToolSurface(
        True,
        False,
        frozenset(allowed | writes),
        "Agent selection",
        rules={identity: "require_approval" for identity in writes},
        write_workflows=workflows,
        inherited=(inherited,) if inherited else (),
    )


def resolve(
    db: Session,
    account_id: UUID,
    bound_id: UUID | None,
    slug: str | None,
    *,
    user_id: UUID | None = None,
    agent_id: UUID | str | None = None,
) -> ToolSurface | None:
    """Intersect the credential, endpoint, member, teams and agent assignments."""
    ids = {bound_id} if bound_id else set()
    if user_id:
        sources = member_assignment_sources(db, account_id, {user_id})
        ids.update(source.tool_set_id for source in sources[user_id])
    limit = agent_limit(db, account_id, agent_id) if agent_id else None
    if agent_id:
        value = db.scalar(
            select(models.ManagedAgent.tool_set_id).where(
                models.ManagedAgent.account_id == account_id,
                models.ManagedAgent.id == agent_id,
            )
        )
        if value:
            ids.add(value)
    query = select(models.ToolSet).where(models.ToolSet.account_id == account_id)
    if slug is not None:
        selected = db.scalar(query.where(models.ToolSet.slug == slug))
        if selected is None or (bound_id and bound_id != selected.id):
            raise LookupError("Tool set unavailable")
        ids.add(selected.id)
    if not ids:
        return None
    rows = list(
        db.scalars(query.where(models.ToolSet.id.in_(ids)).order_by(models.ToolSet.id))
    )
    if len(rows) != len(ids):
        raise LookupError("Tool set unavailable")
    access = models.AgentAccess
    private = db.scalars(
        select(access.agent_id).where(
            access.account_id == account_id, access.tool_set_id.in_(ids)
        )
    )
    if any(str(owner) != str(agent_id) for owner in private):
        raise LookupError("Private tool set unavailable")
    first, *others = [snapshot(db, row) for row in rows]
    if limit:
        return replace(limit, inherited=(*limit.inherited, first, *others))
    return replace(first, inherited=tuple(others))


def client_binding(
    db: Session, account_id: UUID, user_id: UUID, client_id: str
) -> UUID | None:
    """Look up one membership's binding across OAuth token rotations."""
    usage = models.OAuthMCPUsage
    return db.scalar(
        select(usage.tool_set_id).where(
            usage.account_id == account_id,
            usage.user_id == user_id,
            usage.client_id == client_id,
        )
    )


def active_client_binding(
    db: Session,
    account_id: UUID,
    user_id: UUID | None,
    client_id: str,
    token_id: UUID | None,
) -> UUID | None:
    """Reload a signed-in caller's binding only while its access token is valid."""
    token = models.OAuthMCPAccessToken
    if (
        user_id is None
        or token_id is None
        or not db.scalar(
            select(token.id)
            .join(models.User, models.User.id == token.user_id)
            .where(
                token.id == token_id,
                token.account_id == account_id,
                token.user_id == user_id,
                token.client_id == client_id,
                token.is_revoked.is_(False),
                models.User.is_active.is_(True),
                token.auth_generation >= models.User.auth_generation,
                or_(token.expires_at.is_(None), token.expires_at > int(time.time())),
            )
        )
    ):
        raise LookupError("Connection unavailable")
    return client_binding(db, account_id, user_id, client_id)


def list_sets(db: Session, account_id: UUID) -> list[models.ToolSet]:
    """List all sets belonging to the caller's account."""
    return list(
        db.scalars(
            select(models.ToolSet)
            .where(models.ToolSet.account_id == account_id)
            .order_by(models.ToolSet.name, models.ToolSet.id)
        )
    )


def bound_callers(db: Session, account_id: UUID) -> dict[UUID, list[str]]:
    """Collect display names for bindings, including inactive credentials."""
    callers: dict[UUID, list[str]] = {}
    key = models.ApiKey
    usage = models.OAuthMCPUsage
    client = models.OAuthMCPClient
    keys = db.execute(
        select(key.tool_set_id, key.name).where(
            key.account_id == account_id, key.tool_set_id.is_not(None)
        )
    )
    for set_id, name in keys:
        if set_id is not None:
            callers.setdefault(set_id, []).append(name)
    clients = db.execute(
        select(
            usage.tool_set_id,
            client.client_name,
            usage.client_id,
            member_label(models.User),
        )
        .join(models.User, models.User.id == usage.user_id)
        .outerjoin(client, client.client_id == usage.client_id)
        .where(usage.account_id == account_id, usage.tool_set_id.is_not(None))
    )
    for set_id, client_name, client_id, username in clients:
        if set_id is not None:
            callers.setdefault(set_id, []).append(
                f"{client_name or client_id} ({username})"
            )
    for model, label in (
        (models.User, member_label(models.User)),
        (models.Team, models.Team.name),
        (models.ManagedAgent, models.ManagedAgent.display_name),
    ):
        for set_id, name in db.execute(
            select(model.tool_set_id, label).where(
                model.account_id == account_id, model.tool_set_id.is_not(None)
            )
        ):
            if set_id is not None:
                callers.setdefault(set_id, []).append(name)
    return callers


def locked_set(db: Session, account_id: UUID, set_id: UUID) -> models.ToolSet:
    """Serialize edits, deletions and new bindings to the same set."""
    row = db.scalar(
        select(models.ToolSet)
        .where(models.ToolSet.account_id == account_id, models.ToolSet.id == set_id)
        .with_for_update()
    )
    if row is None:
        raise LookupError("Tool set unavailable")
    return row


def save(
    db: Session,
    account_id: UUID,
    user_id: UUID | None,
    set_id: UUID | None,
    *,
    name: str,
    slug: str,
    description: str,
    enabled: bool,
    include_builtins: bool,
    members: set[Member],
    read_only: bool = False,
    approve_changes: bool = False,
    presets: dict[Member, str] | None = None,
    rules: dict[Member, str] | None = None,
    commit: bool = True,
    validate_inventory: bool = True,
) -> models.ToolSet:
    """Validate owned inventory, then atomically replace metadata and members."""
    row = (
        locked_set(db, account_id, set_id)
        if set_id
        else models.ToolSet(account_id=account_id, created_by=user_id)
    )
    if row.protected_empty:
        raise ValueError("No tools is a protected selection")
    rules = rules or {}
    servers = {server for server, _ in members.union(rules) if server is not None}
    owned = set(
        db.scalars(
            select(models.MCPServer.id)
            .where(
                models.MCPServer.account_id == account_id,
                models.MCPServer.id.in_(servers),
            )
            .order_by(models.MCPServer.id)
            .with_for_update()
        )
    )
    if servers != owned:
        raise LookupError("Server unavailable")
    inventory = set(
        db.execute(
            select(models.MCPTool.mcp_server_id, models.MCPTool.name).where(
                models.MCPTool.mcp_server_id.in_(owned)
            )
        ).tuples()
    )
    if validate_inventory and any(
        server and tool and (server, tool) not in inventory for server, tool in members
    ):
        raise LookupError("Upstream tool unavailable")
    row.name, row.slug, row.description = name, slug, description
    row.enabled, row.include_builtins = enabled, include_builtins
    row.approve_changes = approve_changes and not read_only
    row.read_only = read_only
    row.rules = [
        models.ToolSetRule(
            mcp_server_id=s, tool_name=t, decision=d, preset=(presets or {}).get((s, t))
        )
        for (s, t), d in rules.items()
    ]
    row.members = [
        models.ToolSetMember(mcp_server_id=server, tool_name=tool)
        for server, tool in members
    ]
    db.add(row)
    if commit:
        db.commit()
    else:
        db.flush()
    return row


def protected_empty(db: Session, actor: models.User) -> models.ToolSet:
    """Return a dedicated immutable deny-all set within the outer transaction."""
    db.scalar(
        select(models.Account.id)
        .where(models.Account.id == actor.account_id)
        .with_for_update()
    )
    row = db.scalar(
        select(models.ToolSet).where(
            models.ToolSet.account_id == actor.account_id,
            models.ToolSet.protected_empty.is_(True),
        )
    )
    if row is None:
        row = models.ToolSet(
            account_id=actor.account_id,
            created_by=actor.id,
            name="No tools",
            slug=f"no-tools-{uuid4().hex}",
            enabled=True,
            include_builtins=False,
            protected_empty=True,
        )
        db.add(row)
        db.flush()
    if row.include_builtins or row.members or row.rules:
        raise ValueError("No tools selection changed")
    return row


def remove(db: Session, account_id: UUID, set_id: UUID) -> None:
    """Refuse removal while a key or sign-in connection references the set."""
    from preloop.models.crud import crud_user_invitation

    crud_user_invitation.release_expired_set(db, account_id=account_id, set_id=set_id)
    row = locked_set(db, account_id, set_id)
    if row.protected_empty:
        raise ValueError("No tools is a protected selection")
    callers = bound_callers(db, account_id).get(set_id)
    if callers:
        raise ValueError("Unbind these callers first: " + ", ".join(sorted(callers)))
    db.delete(row)
    db.commit()


def bind_key(db: Session, account_id: UUID, key_id: UUID, set_id: UUID | None) -> None:
    """Set or clear a binding only on an owned key."""
    if set_id:
        locked_set(db, account_id, set_id)
    key = db.scalar(
        select(models.ApiKey)
        .where(models.ApiKey.account_id == account_id, models.ApiKey.id == key_id)
        .with_for_update()
    )
    if key is None:
        raise LookupError("Key unavailable")
    if (
        set_id
        and key.requires_machine_authorization
        and key.credential_type != "restricted_runtime"
    ):
        raise ValueError("This credential type cannot use the MCP endpoint")
    key.tool_set_id = set_id
    db.commit()


def bind_client(
    db: Session, account_id: UUID, user_id: UUID, client_id: str, set_id: UUID | None
) -> None:
    """Bind the connected membership, including connections predating usage rows."""
    if set_id:
        locked_set(db, account_id, set_id)
    if not any(
        row["client_id"] == client_id
        for row in oauth_mcp_connection.list_connections(
            db, account_id=account_id, user_id=user_id
        )
    ):
        raise LookupError("Connection unavailable")
    usage = models.OAuthMCPUsage
    stmt = insert(usage).values(
        account_id=account_id,
        user_id=user_id,
        client_id=client_id,
        tool_calls=0,
        tool_set_id=set_id,
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[usage.account_id, usage.user_id, usage.client_id],
            set_={"tool_set_id": set_id},
        )
    )
    db.commit()


PrincipalKind = Literal["users", "teams", "agents"]
Principal = models.User | models.Team | models.ManagedAgent
PRINCIPALS: dict[str, tuple[type[Principal], Any]] = {
    "users": (models.User, models.User.username),
    "teams": (models.Team, models.Team.name),
    "agents": (models.ManagedAgent, models.ManagedAgent.display_name),
}


def bind_principal(
    db: Session,
    account_id: UUID,
    kind: PrincipalKind,
    subject_id: UUID,
    set_id: UUID | None,
) -> None:
    """Assign one owned principal, including future credentials and memberships."""
    if set_id:
        locked_set(db, account_id, set_id)
    model, _ = PRINCIPALS[kind]
    subject = db.scalar(
        select(model)
        .where(model.account_id == account_id, model.id == subject_id)
        .with_for_update()
    )
    if not isinstance(subject, Principal):
        raise LookupError("Caller unavailable")
    subject.tool_set_id = set_id
    db.commit()


def assignment_choices(db: Session, account_id: UUID) -> list[dict[str, Any]]:
    """List non-secret account caller labels and their direct assignment."""
    choices = []
    callers: dict[str, tuple[type[Principal | models.ApiKey], Any]] = {
        **PRINCIPALS,
        "users": (models.User, member_label(models.User)),
        "keys": (models.ApiKey, models.ApiKey.name),
    }
    for kind, (model, label) in callers.items():
        query = select(model.id, label, model.tool_set_id).where(
            model.account_id == account_id
        )
        if kind == "keys":
            query = query.where(_assignable_key())
        for subject_id, name, set_id in db.execute(query.order_by(label, model.id)):
            choices.append(
                dict(kind=kind, id=str(subject_id), name=name, tool_set_id=set_id)
            )
    for client in oauth_mcp_connection.list_connections(
        db, account_id=account_id, user_id=None
    ):
        choices.append(
            dict(
                kind="clients",
                id=client["client_id"],
                user_id=client["user_id"],
                name=f"{client['client_name'] or client['client_id']} ({client['user_name']})",
                tool_set_id=client["tool_set_id"],
            )
        )
    return choices


def _assignable_key() -> Any:
    """Include eligible runtime keys and keep old bindings available for removal."""
    key = models.ApiKey
    return or_(
        key.tool_set_id.is_not(None),
        key.is_active.is_(True)
        & (
            (key.credential_type == "restricted_runtime")
            | (
                (key.credential_type == "legacy")
                & key.credential_version.is_(None)
                & key.ci_principal_id.is_(None)
                & key.ci_actions.is_(None)
            )
        ),
    )


def _callers(account_id: UUID) -> Any:
    """Keep inactive bindings visible until they are explicitly cleared."""
    queries = []
    model: Any
    for kind, (model, label) in {
        **PRINCIPALS,
        "users": (models.User, member_label(models.User)),
        "keys": (models.ApiKey, models.ApiKey.name),
    }.items():
        owner = {
            "users": models.User.id,
            "agents": models.ManagedAgent.owner_user_id,
            "keys": models.ApiKey.user_id,
        }.get(kind, cast(literal(None), Uuid))
        query = select(
            literal(kind).label("kind"),
            cast(model.id, String).label("subject_id"),
            label.label("name"),
            model.tool_set_id,
            owner.label("owner"),
        ).where(model.account_id == account_id)
        if kind == "keys":
            query = query.where(_assignable_key())
        queries.append(query)
    clients = (
        oauth_mcp_connection.connection_query(account_id=account_id, user_id=None)
        .order_by(None)
        .subquery()
        .c
    )
    queries.append(
        select(
            literal("clients"),
            clients.client_id,
            func.coalesce(clients.client_name, clients.client_id)
            + " ("
            + clients.user_name
            + ")",
            clients.tool_set_id,
            clients.user_id,
        )
    )
    return union_all(*queries).subquery()


def export_policy_sets(
    db: Session, account_id: UUID, *, hidden: set[UUID] | None = None
) -> list[dict[str, Any]]:
    """Serialize portable names and exclude all assignments."""
    # The internal revocation ceiling cannot be edited or restored by policy import.
    rows = [
        row
        for row in list_sets(db, account_id)
        if not row.protected_empty
        and not (
            hidden
            and any(item.mcp_server_id in hidden for item in [*row.members, *row.rules])
        )
    ]
    if not rows:
        return []
    names = dict(
        db.execute(
            select(models.MCPServer.id, models.MCPServer.name).where(
                models.MCPServer.account_id == account_id
            )
        ).all()
    )
    return [
        dict(
            name=row.name,
            slug=row.slug,
            description=row.description,
            enabled=row.enabled,
            include_builtins=row.include_builtins,
            read_only=row.read_only,
            approve_changes=row.approve_changes,
            members=[
                dict(
                    server=names.get(m.mcp_server_id) if m.mcp_server_id else None,
                    tool_name=m.tool_name,
                )
                for m in row.members
            ],
            rules=[
                dict(
                    server=names.get(r.mcp_server_id) if r.mcp_server_id else None,
                    tool_name=r.tool_name,
                    decision=r.decision,
                    **({"preset": r.preset} if r.preset else {}),
                )
                for r in row.rules
            ],
        )
        for row in rows
    ]


def apply_policy_sets(
    db: Session,
    account_id: UUID,
    actor: UUID | None,
    sets: list["PolicyToolSet"],
    *,
    private_owner: UUID | None = None,
) -> None:
    """Upsert sets in the containing policy transaction, including pre-scan names."""
    from .server_access import private_sql

    rows = list_sets(db, account_id)
    ids = {row.slug: row.id for row in rows}
    s = models.MCPServer
    hidden = private_sql(s)
    if private_owner:
        hidden = hidden & (s.owner_user_id.is_distinct_from(private_owner))
    unavailable = set(
        db.scalars(select(s.id).where(s.account_id == account_id, hidden))
    )
    for row in rows:
        if row.slug in {item.slug for item in sets} and any(
            item.mcp_server_id in unavailable for item in [*row.members, *row.rules]
        ):
            raise ValueError("Tool set unavailable")
    # Portable references follow the same team-first order as get_by_name.
    servers: dict[str, UUID] = {}
    for name, sid in db.execute(
        select(s.name, s.id)
        .where(~hidden, s.account_id == account_id)
        .order_by(private_sql(s), s.id)
    ):
        servers.setdefault(name, sid)
    for item in sets:
        save(
            db,
            account_id,
            actor,
            ids.get(item.slug),
            **item.model_dump(exclude={"rules", "members"}),
            members={
                (servers[m.server] if m.server else None, m.tool_name)
                for m in item.members
            },
            presets={
                (servers[r.server] if r.server else None, r.tool_name): r.preset
                for r in item.rules
                if r.preset
            },
            rules={
                (servers[r.server] if r.server else None, r.tool_name): r.decision
                for r in item.rules
            },
            validate_inventory=False,
            commit=False,
        )


def assignment_counts(db: Session, account_id: UUID, ids: set[UUID]) -> dict[UUID, int]:
    """Count bindings to affected selections without reading caller names."""
    if not ids:
        return {}
    callers = _callers(account_id)
    return dict(
        db.execute(
            select(callers.c.tool_set_id, func.count())
            .where(callers.c.tool_set_id.in_(ids))
            .group_by(callers.c.tool_set_id)
        ).all()
    )


def set_names(db: Session, account_id: UUID, ids: set[UUID]) -> dict[UUID, str]:
    """Fetch only the labels referenced by this page of account callers."""
    if not ids:
        return {}
    return dict(
        db.execute(
            select(models.ToolSet.id, models.ToolSet.name).where(
                models.ToolSet.account_id == account_id, models.ToolSet.id.in_(ids)
            )
        ).all()
    )


def directory(
    db: Session,
    account_id: UUID,
    *,
    callers: bool,
    hidden: set[UUID] | None = None,
    set_id: UUID | None,
    query: str,
    state: str,
    sort: str,
    cursor: str | None,
    limit: int,
    count: bool,
) -> dict[str, Any]:
    """Page sets or assignments independently, without loading member collections."""
    ts, member = models.ToolSet, models.ToolSetMember
    caller = _callers(account_id)
    if callers:
        c = caller.c
        key = func.concat(c.kind, ":", c.owner, ":", c.subject_id).cast(String)
        stmt = select(caller, key.label("id"), ts.name.label("assigned")).outerjoin(
            ts, (ts.id == c.tool_set_id) & (ts.account_id == account_id)
        )
        if hidden:
            stmt = stmt.where(
                or_(c.tool_set_id.is_(None), c.tool_set_id.not_in(hidden))
            )
        if set_id:
            stmt = stmt.where(c.tool_set_id == set_id)
        base = stmt.subquery()
        if state:
            stmt = stmt.where(c.kind == state)
        if query:
            stmt = stmt.where(c.name.icontains(query, autoescape=True))
    else:
        bindings = (
            select(caller.c.tool_set_id, func.count().label("assigned"))
            .group_by(caller.c.tool_set_id)
            .subquery()
        )
        selection = (
            select(
                member.tool_set_id,
                func.count().label("selected"),
                func.count().filter(member.tool_name.is_(None)).label("whole"),
            )
            .group_by(member.tool_set_id)
            .subquery()
        )
        stmt = (
            select(
                ts.id,
                ts.name,
                ts.slug,
                ts.enabled,
                ts.read_only,
                ts.approve_changes,
                ts.include_builtins,
                func.coalesce(bindings.c.assigned, 0).label("assigned"),
                func.coalesce(selection.c.selected, 0).label("selected"),
                func.coalesce(selection.c.whole, 0).label("whole"),
            )
            .outerjoin(bindings, bindings.c.tool_set_id == ts.id)
            .outerjoin(selection, selection.c.tool_set_id == ts.id)
            .where(ts.account_id == account_id)
        )
        scope = ts.account_id == account_id
        if hidden:
            scope = scope & ts.id.not_in(hidden)
            stmt = stmt.where(scope)
        base = select(ts.id).where(scope).subquery()
        if set_id:
            stmt = stmt.where(ts.id == set_id)
        if state:
            stmt = stmt.where(ts.enabled.is_(state == "active"))
        if query:
            stmt = stmt.where(
                or_(
                    ts.name.icontains(query, autoescape=True),
                    ts.slug.icontains(query, autoescape=True),
                )
            )
    rows = stmt.subquery()
    if count:
        return {
            "matched": db.scalar(select(func.count()).select_from(rows)),
            "total": db.scalar(select(func.count()).select_from(base)),
        }
    columns: dict[str, Any] = {"name": func.lower(rows.c.name).cast(String)}
    if not callers:
        columns.update(
            assigned=rows.c.assigned, slug=rows.c.slug, selected=rows.c.selected
        )
    result = page(db, rows, sort=sort, columns=columns, cursor=cursor, limit=limit)
    if callers:
        owners = {r["owner"] for r in result["items"] if r["owner"]}
        inherited = member_assignment_sources(db, account_id, owners)
        names = set_names(
            db,
            account_id,
            {s.tool_set_id for group in inherited.values() for s in group},
        )
        for row in result["items"]:
            row["limits"] = [
                {"source": s.source, "label": s.label, "name": names.get(s.tool_set_id)}
                for s in inherited.get(row["owner"], [])
                if s.source != "member" or row["kind"] != "users"
            ]
            row["user_id"] = row.pop("owner") if row["kind"] == "clients" else None
            row.pop("owner", None)
    return result


def review_digest(value: Any) -> str:
    """Fingerprint reviewed data independently of dictionary order."""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str).encode()
    ).hexdigest()


def revision(row: models.ToolSet) -> str:
    """Include child-only edits which do not advance the parent's updated_at."""
    return review_digest(
        [
            row.id,
            row.updated_at,
            row.slug,
            row.name,
            row.description,
            row.enabled,
            row.read_only,
            row.approve_changes,
            row.include_builtins,
            sorted((str(m.mcp_server_id), m.tool_name or "") for m in row.members),
            sorted(
                (str(r.mcp_server_id), r.tool_name, r.decision, r.preset)
                for r in row.rules
            ),
        ]
    )


def review_selection(
    db: Session,
    account_id: UUID,
    set_id: UUID | None,
    draft: dict[str, Any],
    *,
    expected: str | None = None,
    saving: bool = False,
    approval_mode: bool = False,
) -> dict[str, Any]:
    """Rebuild the runtime ceiling and bind confirmation to this inventory."""
    from preloop.models.crud import crud_approval_workflow
    from preloop.tools.builtin_defs import BUILTIN_TOOL_ANNOTATIONS

    if saving:
        crud_account.lock_for_update(db, account_id=account_id)
    current = None
    if set_id:
        row = (
            locked_set(db, account_id, set_id)
            if saving
            else get_set(db, account_id, set_id)
        )
        if not row:
            raise LookupError("Tool set unavailable")
        current = revision(row)
        if expected and expected != current:
            raise ValueError("This tool set changed. Reopen it before editing.")
    ts = models.ToolSet
    if db.scalar(
        select(ts.id).where(
            ts.account_id == account_id,
            ts.id != set_id,
            or_(ts.slug == draft["slug"], func.lower(ts.name) == draft["name"].lower()),
        )
    ):
        raise ValueError("Choose a unique tool set name and endpoint.")
    members = {(m["mcp_server_id"], m["tool_name"]) for m in draft["members"]}
    if len(members) != len(draft["members"]):
        raise ValueError("Choose each tool only once.")
    rules = {
        (r["mcp_server_id"], r["tool_name"]): r["decision"] for r in draft["rules"]
    }
    for server_id, tool_name in rules:
        included = (server_id, tool_name) in members or (
            (server_id, None) in members if server_id else draft["include_builtins"]
        )
        if not included:
            raise ValueError("Remove decisions for tools outside this selection.")
    servers = {s for s, _ in members.union(rules) if s}
    s, t = models.MCPServer, models.MCPTool
    sources = (
        select(s.id, s.status, s.tool_prefix, s.grant_revision)
        .where(s.account_id == account_id, s.id.in_(servers))
        .order_by(s.id)
    )
    snapshot = db.execute(sources.with_for_update() if saving else sources).all()
    validate_proposal(db, account_id, members, rules)
    inventory = db.execute(
        select(t.mcp_server_id, t.name, t.annotations, t.shadowed)
        .where(t.mcp_server_id.in_(servers))
        .order_by(t.mcp_server_id, t.name, t.id)
    ).all()
    if approval_mode:
        if (
            draft["read_only"]
            or draft["include_builtins"]
            or any(not name for _, name in members)
        ):
            raise ValueError("Choose individual tools for approved changes.")
        chosen = {
            (r["mcp_server_id"], r["tool_name"]): r.get("preset")
            for r in draft["rules"]
        }
        hints = {
            (server, name)
            for server, name, annotations, _ in inventory
            if is_read(annotations, chosen.get((server, name)))
        }
        hints.update(
            (None, name)
            for name, annotations in BUILTIN_TOOL_ANNOTATIONS.items()
            if annotations.get("readOnlyHint") is True
        )
        for key in sorted(members, key=lambda member: (str(member[0]), str(member[1]))):
            if key in hints or rules.get(key) in {"deny", "require_approval"}:
                continue
            if key in rules:
                raise ValueError(
                    "Remove explicit allow rules for writes before requiring approval."
                )
            rules[key] = "require_approval"
            draft["rules"].append(
                dict(
                    mcp_server_id=key[0], tool_name=key[1], decision="require_approval"
                )
            )
    surface = surface_from(
        db,
        name=draft["name"],
        enabled=draft["enabled"],
        include_builtins=draft["include_builtins"],
        read_only=draft["read_only"],
        account_id=account_id,
        approve_changes=draft.get("approve_changes", False),
        presets={
            (r["mcp_server_id"], r["tool_name"]): r["preset"]
            for r in draft["rules"]
            if r.get("preset")
        },
        members=members,
        rules=rules,
    )
    decisions = [surface.decision(server, name)[0] for server, name, _, _ in inventory]
    # Checking a pending approval is part of the call, never a selected tool.
    decisions.extend(
        surface.decision(None, name)[0]
        for name in BUILTIN_TOOL_ANNOTATIONS
        if name != "get_approval_status"
    )
    workflow = crud_approval_workflow.get_default(db, str(account_id))
    if (
        surface.approve_changes or "require_approval" in rules.values()
    ) and not workflow:
        raise ValueError("Set a default approval route before requiring approval.")
    assignments = []
    if set_id:
        callers = _callers(account_id)
        assignments = list(
            db.execute(
                select(callers)
                .where(callers.c.tool_set_id == set_id)
                .order_by(callers.c.kind, callers.c.owner, callers.c.subject_id)
            )
        )
    return {
        "review": review_digest(
            [
                current,
                draft,
                [tuple(source) for source in snapshot],
                [tuple(route) for route in inventory],
                [tuple(item) for item in assignments],
                workflow.id if workflow else None,
            ]
        ),
        "selected": len(decisions) - decisions.count("deny"),
        "rules": draft["rules"],
        "held": decisions.count("require_approval"),
        "workflow": workflow.name if workflow else None,
        "assigned": len(assignments),
        "future": any(tool is None for _, tool in members),
    }


def check_binding(
    db: Session,
    account_id: UUID,
    target: UUID | None,
    previous: UUID | None,
    expected: str,
    kind: str,
    subject_id: str,
    user_id: UUID | None,
) -> None:
    """Lock the reviewed assignment and check its previous and proposed state."""
    selected = target or previous
    if not selected or revision(locked_set(db, account_id, selected)) != expected:
        raise ValueError("This selection changed. Review access again.")
    if kind == "clients":
        model = models.OAuthMCPUsage
        current = db.scalar(
            select(model.tool_set_id)
            .where(
                model.account_id == account_id,
                model.user_id == user_id,
                model.client_id == subject_id,
            )
            .with_for_update()
        )
    else:
        principal: Any = {**PRINCIPALS, "keys": (models.ApiKey, models.ApiKey.name)}[
            kind
        ][0]
        current = db.scalar(
            select(principal.tool_set_id)
            .where(principal.account_id == account_id, principal.id == UUID(subject_id))
            .with_for_update()
        )
    if previous != current:
        raise ValueError("This assignment changed. Review access again.")


def selection_sources(db: Session, row: models.ToolSet) -> dict[UUID, str]:
    """Resolve labels for the selected routes even when the picker is filtered."""
    server = models.MCPServer
    return dict(
        db.execute(
            select(server.id, server.name).where(
                server.account_id == row.account_id,
                server.id.in_(
                    {m.mcp_server_id for m in row.members if m.mcp_server_id}
                ),
            )
        ).all()
    )


def project_assignment(
    db: Session,
    account_id: UUID,
    *,
    kind: str,
    subject_id: str,
    user_id: UUID | None,
    target: UUID | None,
    previous: UUID | None,
    proposed: dict[str, Any] | None = None,
    endpoint: str | None = None,
) -> dict[str, Any]:
    """Intersect one proposed binding with the caller's other runtime limits.

    This checks the selection ceiling only. Provider consent and argument-dependent
    rules are evaluated separately for a concrete sample call.
    """
    from preloop.tools.builtin_defs import BUILTIN_TOOL_ANNOTATIONS

    callers = _callers(account_id)
    stmt = select(callers).where(
        callers.c.kind == kind, callers.c.subject_id == subject_id
    )
    if kind == "clients":
        stmt = stmt.where(callers.c.owner == user_id)
    caller = db.execute(stmt).one_or_none()
    if not caller:
        raise LookupError("Caller unavailable")
    if previous != caller.tool_set_id:
        raise ValueError("This assignment changed. Review access again.")
    sources = assignment_sources(db, account_id, user_id=caller.owner)
    ids = {s.tool_set_id for s in sources if kind != "users" or s.source != "member"}
    if target:
        ids.add(target)
    ts = models.ToolSet
    if endpoint:
        selected = db.scalar(
            select(ts.id).where(ts.account_id == account_id, ts.slug == endpoint)
        )
        if not selected or (
            kind in ("keys", "clients") and target and selected != target
        ):
            raise LookupError("This endpoint is unavailable to this credential")
        ids.add(selected)
    rows = list(
        db.scalars(
            select(ts)
            .where(ts.account_id == account_id, ts.id.in_(ids))
            .order_by(ts.id)
        )
    )
    if len(rows) != len(ids):
        raise LookupError("Tool set unavailable")
    surfaces = []
    for row in rows:
        if proposed is None or row.id != target:
            surfaces.append(snapshot(db, row))
            continue
        members = {(m["mcp_server_id"], m["tool_name"]) for m in proposed["members"]}
        rules = {
            (r["mcp_server_id"], r["tool_name"]): r["decision"]
            for r in proposed["rules"]
        }
        validate_proposal(db, account_id, members, rules)
        surfaces.append(
            surface_from(
                db,
                name=proposed["name"],
                enabled=proposed["enabled"],
                include_builtins=proposed["include_builtins"],
                read_only=proposed["read_only"],
                account_id=account_id,
                approve_changes=proposed.get("approve_changes", False),
                presets={
                    (r["mcp_server_id"], r["tool_name"]): r["preset"]
                    for r in proposed["rules"]
                    if r.get("preset")
                },
                members=members,
                rules=rules,
            )
        )
    # A missing ceiling leaves the account's rules in charge. A disabled or
    # empty ceiling denies every tool, including on the default endpoint.
    ceiling = replace(surfaces[0], inherited=tuple(surfaces[1:])) if surfaces else None
    server, tool = models.MCPServer, models.MCPTool
    inventory = db.execute(
        select(server.id, server.name, tool.name, tool.annotations)
        .join(tool, tool.mcp_server_id == server.id)
        .where(
            server.account_id == account_id,
            server.status == "active",
            # An account administrator previewing another caller's ceiling
            # must not receive a private route as the blocked example.
            or_((server.transport != "runner") & ~server.only_me, server.runner_shared),
            tool.shadowed.is_(False),
        )
        .order_by(server.id, tool.name, tool.id)
    ).all()
    routes: list[tuple[UUID | None, str, str]] = [
        (s, label, name) for s, label, name, _ in inventory
    ]
    routes.extend(
        (None, "Built-in", name)
        for name in BUILTIN_TOOL_ANNOTATIONS
        if name != "get_approval_status"
    )
    passing = held = 0
    blocked = None
    for source, label, name in routes:
        if not ceiling:
            break
        decision, reason_set, reason = ceiling.decision(source, name)
        if decision == "deny":
            if blocked is None or (
                not blocked["overlap"]
                and any(other.allows(source, name) for other in surfaces)
            ):
                blocked = dict(
                    server=label,
                    name=name,
                    limit=reason_set,
                    reason=reason,
                    overlap=any(other.allows(source, name) for other in surfaces),
                )
        else:
            passing += 1
            held += int(decision == "require_approval")
    return {
        "review": review_digest(
            [
                kind,
                subject_id,
                caller.owner,
                previous,
                target,
                endpoint,
                [revision(row) for row in rows],
                [tuple(item) for item in inventory],
                proposed,
            ]
        ),
        "selected": passing if ceiling else None,
        "held": held,
        "blocked": blocked,
        "limits": [s.name for s in surfaces],
    }
