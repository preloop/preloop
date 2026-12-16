"""Tenant-scoped tool-set persistence and request-scoped membership snapshots."""

import time
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_role, oauth_mcp_connection

if TYPE_CHECKING:
    from preloop.services.policy.schema import PolicyToolSet
    from preloop.services.code_call_inspection import Profile

Member = tuple[UUID | None, str | None]


def can_manage(db: Session, user: models.User) -> bool:
    """Require a primary user, superuser or explicit account-management role."""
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
        name=row.name,
        enabled=row.enabled,
        include_builtins=row.include_builtins,
        read_only=row.read_only,
        members={(m.mcp_server_id, m.tool_name) for m in row.members},
        rules={(r.mcp_server_id, r.tool_name): r.decision for r in row.rules},
    )


def surface_from(
    db: Session,
    *,
    name: str,
    enabled: bool,
    include_builtins: bool,
    read_only: bool,
    members: set[Member],
    rules: dict[Member, str],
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

    Returns:
        The surface the MCP endpoint would enforce for these settings.
    """
    from preloop.tools.builtin_defs import BUILTIN_TOOL_ANNOTATIONS

    selected = frozenset(members)
    reads: set[Member] | None = None
    if read_only:
        reads = {
            (None, tool_name)
            for tool_name, hints in BUILTIN_TOOL_ANNOTATIONS.items()
            if hints.get("readOnlyHint") is True
        }
        tool = models.MCPTool
        for server, tool_name, hints in db.execute(
            select(tool.mcp_server_id, tool.name, tool.annotations).where(
                tool.mcp_server_id.in_({server for server, _ in selected if server})
            )
        ):
            if isinstance(hints, dict) and hints.get("readOnlyHint") is True:
                reads.add((server, tool_name))
    return ToolSurface(
        enabled,
        include_builtins,
        selected,
        name,
        frozenset(reads) if reads is not None else None,
        dict(rules),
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
            select(models.User.username, models.User.tool_set_id).where(
                models.User.account_id == account_id, models.User.id == user_id
            )
        ).first()
        if member and member.tool_set_id:
            sources.append(
                AssignmentSource("member", member.username, member.tool_set_id)
            )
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
        select(user.id, user.username, user.tool_set_id).where(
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
    first, *others = [snapshot(db, row) for row in rows]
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
            usage.tool_set_id, client.client_name, usage.client_id, models.User.username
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
        (models.User, models.User.username),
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
        "keys": (models.ApiKey, models.ApiKey.name),
    }
    for kind, (model, label) in callers.items():
        query = select(model.id, label, model.tool_set_id).where(
            model.account_id == account_id
        )
        if kind == "keys":
            key = models.ApiKey
            query = query.where(
                or_(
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
            )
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


def export_policy_sets(db: Session, account_id: UUID) -> list[dict[str, Any]]:
    """Serialize portable names and exclude all assignments."""
    # The internal revocation ceiling cannot be edited or restored by policy import.
    rows = [row for row in list_sets(db, account_id) if not row.protected_empty]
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
    db: Session, account_id: UUID, actor: UUID | None, sets: list["PolicyToolSet"]
) -> None:
    """Upsert sets in the containing policy transaction, including pre-scan names."""
    ids = {row.slug: row.id for row in list_sets(db, account_id)}
    servers = dict(
        db.execute(
            select(models.MCPServer.name, models.MCPServer.id).where(
                models.MCPServer.account_id == account_id
            )
        ).all()
    )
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
