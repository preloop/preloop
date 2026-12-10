"""Tenant-scoped tool-set persistence and request-scoped membership snapshots."""

import time
from dataclasses import dataclass
from datetime import datetime, UTC
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_role, oauth_mcp_connection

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

    def allows(self, server_id: UUID | None, name: str) -> bool:
        """Check a concrete dispatch identity."""
        return self.enabled and (
            (server_id, name) in self.members
            or (
                self.include_builtins
                if server_id is None
                else (server_id, None) in self.members
            )
        )


def resolve(
    db: Session, account_id: UUID, bound_id: UUID | None, slug: str | None
) -> ToolSurface | None:
    """Intersect the credential and endpoint, refusing unavailable references."""
    if bound_id is None and slug is None:
        return None
    query = select(models.ToolSet).where(models.ToolSet.account_id == account_id)
    if bound_id is not None:
        query = query.where(models.ToolSet.id == bound_id)
    if slug is not None:
        query = query.where(models.ToolSet.slug == slug)
    row = db.scalar(query)
    if row is None:
        raise LookupError("Tool set unavailable")
    return ToolSurface(
        row.enabled,
        row.include_builtins,
        frozenset((member.mcp_server_id, member.tool_name) for member in row.members),
    )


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


def current_surface(
    db: Session,
    account_id: UUID,
    key_id: UUID | None,
    user_id: UUID | None,
    client_id: str | None,
    token_id: UUID | None,
    slug: str | None,
) -> ToolSurface | None:
    """Reload a caller's limit after waiting for a human or upstream approval."""
    bound_id = None
    if key_id:
        row = db.execute(
            select(models.ApiKey.tool_set_id).where(
                models.ApiKey.id == key_id,
                models.ApiKey.account_id == account_id,
                models.ApiKey.is_active.is_(True),
                or_(
                    models.ApiKey.expires_at.is_(None),
                    models.ApiKey.expires_at > datetime.now(UTC).replace(tzinfo=None),
                ),
            )
        ).one_or_none()
        if row is None:
            raise LookupError("Credential unavailable")
        bound_id = row.tool_set_id
    elif client_id:
        token = models.OAuthMCPAccessToken
        if token_id is None or not db.scalar(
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
        ):
            raise LookupError("Connection unavailable")
        bound_id = client_binding(db, account_id, user_id, client_id)
    return resolve(db, account_id, bound_id, slug)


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
        callers.setdefault(set_id, []).append(name)
    clients = db.execute(
        select(
            usage.tool_set_id, client.client_name, usage.client_id, models.User.username
        )
        .join(models.User, models.User.id == usage.user_id)
        .outerjoin(client, client.client_id == usage.client_id)
        .where(usage.account_id == account_id, usage.tool_set_id.is_not(None))
    )
    for set_id, name, client_id, username in clients:
        callers.setdefault(set_id, []).append(f"{name or client_id} ({username})")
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
    user_id: UUID,
    set_id: UUID | None,
    *,
    name: str,
    slug: str,
    description: str,
    enabled: bool,
    include_builtins: bool,
    members: set[Member],
) -> models.ToolSet:
    """Validate owned inventory, then atomically replace metadata and members."""
    row = (
        locked_set(db, account_id, set_id)
        if set_id
        else models.ToolSet(account_id=account_id, created_by=user_id)
    )
    servers = {server for server, _ in members if server is not None}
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
    if any(
        server and tool and (server, tool) not in inventory for server, tool in members
    ):
        raise LookupError("Upstream tool unavailable")
    row.name, row.slug, row.description = name, slug, description
    row.enabled, row.include_builtins = enabled, include_builtins
    row.members = [
        models.ToolSetMember(mcp_server_id=server, tool_name=tool)
        for server, tool in members
    ]
    db.add(row)
    db.commit()
    return row


def remove(db: Session, account_id: UUID, set_id: UUID) -> None:
    """Refuse removal while a key or sign-in connection references the set."""
    row = locked_set(db, account_id, set_id)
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
