"""Scoped projections for the Rules directories and write previews."""

from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import String, and_, cast, delete, func, or_, select, true, tuple_
from sqlalchemy.orm import Session, defer

from preloop.models import models
from .server_access import visible_sql, private_sql
from preloop.schemas.access_rule import AccessRuleDefinition
from preloop.models.crud.access_rule import _managed_ids
from preloop.models.crud.tool_sets import _callers


def directory(
    db: Session,
    account: models.Account,
    kind: str,
    *,
    viewer: models.User | None = None,
    q: str = "",
    state: str = "",
    sort: str = "",
    cursor: UUID | None = None,
    limit: int = 50,
    count: bool = False,
    resource_type: str = "",
    resource_id: str = "",
    item: str = "",
    server: str = "",
    tool: str = "",
) -> dict[str, Any]:
    """Count or keyset-page the same predicate. Never load snapshot bodies."""
    conditions: list[Any] = []
    table: Any
    keys: dict[str, Any]
    if kind == "registry":
        table = models.ToolRegistryEntry
        owner = models.MCPServer
        source = func.coalesce(owner.name, table.server_label, "")
        base = (
            select(table)
            .outerjoin(
                owner,
                and_(owner.id == table.mcp_server_id, owner.account_id == account.id),
            )
            .where(
                table.account_id == account.id,
                # On the base, so totals never count a route the viewer cannot list.
                or_(
                    owner.id.is_(None),
                    visible_sql(owner, viewer)
                    if viewer is not None
                    else ~private_sql(owner),
                ),
            )
        )
        keys = {
            "name": func.lower(table.tool_name),
            "source": func.lower(source),
            "state": table.state,
            "first": table.first_seen_at,
            "last": table.last_seen_at,
            "count": table.seen_count,
        }
        fields = [table.tool_name, source, table.tool_source]
        if state:
            conditions.append(table.state == state)
        if server:
            conditions.append(
                or_(cast(table.mcp_server_id, String) == server, source == server)
            )
        if tool:
            conditions.append(table.tool_name == tool)
    elif kind == "history":
        table = models.PolicySnapshot
        base = select(table).where(table.account_id == account.id)
        keys = {
            "name": table.version_number,
            "time": table.created_at,
            "tag": func.lower(func.coalesce(table.tag, "")),
            "state": table.is_active,
        }
        fields = [
            cast(table.version_number, String),
            table.tag,
            table.description,
            cast(table.created_by_user_id, String),
        ]
        if state:
            conditions.append(table.is_active.is_(state == "active"))
    else:
        table = models.AccessRule
        parents = list(account.hierarchy_path or [account.id])[:-1]
        base = select(table).where(
            or_(
                table.account_id == account.id,
                and_(
                    table.account_id.in_(parents),
                    table.scope.in_(["subaccounts", "self_and_subaccounts"]),
                ),
            )
        )
        keys = {
            "name": func.lower(table.name),
            "state": table.effect,
            "source": table.account_id,
            "priority": table.priority,
        }
        fields = [
            table.name,
            table.resource_type,
            cast(table.resource_selector, String),
            cast(table.subject_selector, String),
        ]
        if state:
            conditions.append(table.effect == state)
        if resource_type:
            conditions.append(
                or_(table.resource_type.is_(None), table.resource_type == resource_type)
            )
        if resource_id:
            ids = table.resource_selector["ids"]
            conditions.append(
                or_(ids.is_(None), ids == [], ids.contains([resource_id]))
            )
    if q:
        conditions.append(
            or_(*(field.icontains(q, autoescape=True) for field in fields))
        )
    if item:
        conditions.append(cast(table.id, String) == item)
    matches = and_(*conditions) if conditions else true()
    if count:
        counts = [
            func.count().filter(matches).label("matched"),
            func.count().label("total"),
        ]
        if kind == "registry":
            # Review next opens the oldest pending route across all filters.
            counts.append(
                func.count().filter(table.state == "pending").label("pending")
            )
        query = base.with_only_columns(*counts, maintain_column_froms=True)
        return dict(db.execute(query).mappings().one())
    key = keys.get(sort.removeprefix("-"), keys["name"])
    descending = sort.startswith("-")
    stmt = base.where(matches)
    if cursor:
        boundary = (
            stmt.with_only_columns(key, table.id)
            .where(table.id == cursor)
            .correlate(None)
            .scalar_subquery()
        )
        pair = tuple_(key, table.id)
        stmt = stmt.where(pair < boundary if descending else pair > boundary)
    if kind == "history":
        stmt = stmt.options(defer(models.PolicySnapshot.snapshot_data))
    order = [k.desc() if descending else k for k in (key, table.id)]
    rows = list(db.scalars(stmt.order_by(*order).limit(limit + 1)))
    next_id = str(rows[limit - 1].id) if len(rows) > limit else None
    rows = rows[:limit]
    if kind == "access":
        managed = _managed_ids(account)
        rows = [
            {
                **r.to_dict(),
                "inherited": r.account_id != account.id,
                "editable": r.account_id == account.id and r.id not in managed,
            }
            for r in rows
        ]
    return {"items": rows, "nextCursor": next_id}


def principal_scope(db: Session, account_id: UUID) -> dict[str, list[Any]]:
    """Bind the preview to current assignments, including indirect team grants."""
    callers = _callers(account_id).c
    scope: dict[str, list[Any]] = {}
    for kind, subject, slug, owner in db.execute(
        select(callers.kind, callers.subject_id, models.ToolSet.slug, callers.owner)
        .outerjoin(
            models.ToolSet,
            and_(
                models.ToolSet.id == callers.tool_set_id,
                models.ToolSet.account_id == account_id,
            ),
        )
        .order_by(callers.kind, callers.subject_id, callers.owner)
    ):
        scope.setdefault(kind, []).append((subject, slug, owner))
    membership = models.TeamMembership
    scope["memberships"] = [
        tuple(row)
        for row in db.execute(
            select(membership.team_id, membership.user_id)
            .join(models.Team)
            .where(models.Team.account_id == account_id)
            .order_by(membership.team_id, membership.user_id)
        )
    ]
    return scope


def prune_plan(
    db: Session,
    account_id: UUID,
    days: int,
    keep: int,
    tagged: bool,
    expected: list[int] | None = None,
) -> list[int]:
    """Lock and remove only the reviewed, still eligible version numbers."""
    table = models.PolicySnapshot
    owned = table.account_id == account_id
    latest = (
        select(table.id).where(owned).order_by(table.version_number.desc()).limit(keep)
    )
    candidates = (
        select(table.version_number)
        .where(
            owned,
            table.is_active.is_(False),
            table.id.not_in(latest),
            table.created_at < datetime.now(timezone.utc) - timedelta(days=days),
        )
        .order_by(table.version_number.desc())
    )
    if tagged:
        candidates = candidates.where(table.tag.is_(None))
    if expected is not None:
        candidates = candidates.with_for_update()
    versions = list(db.scalars(candidates))
    if expected is not None:
        if versions != expected:
            raise ValueError("Versions changed")
        db.execute(delete(table).where(owned, table.version_number.in_(versions)))
    return versions


def access_context(
    db: Session, account: models.Account, draft: AccessRuleDefinition
) -> dict[str, Any]:
    """Validate visible references and collect applicable ancestor limits.

    Tag and runtime conditions are left to the plugin's evaluator. Only name
    possible ceilings, never infer an effective grant from a selector.
    """
    from preloop.models.crud.access_rule import _references

    definition = _references(db, draft, account)
    path = list(account.hierarchy_path or [account.id])
    table = models.AccessRule
    candidates = (
        select(table)
        .where(
            table.account_id.in_(path[:-1]),
            table.scope.in_(["subaccounts", "self_and_subaccounts"]),
            table.is_enabled.is_(True),
            table.actions.overlap(list(definition.actions)),
        )
        .order_by(table.id)
    )
    if definition.resource_type:
        candidates = candidates.where(
            or_(
                table.resource_type.is_(None),
                table.resource_type == definition.resource_type,
            )
        )
    ids = {str(key) for key in definition.resource_selector.ids}
    rows = [
        r
        for r in db.scalars(candidates)
        if not ids
        or not r.resource_selector.get("ids")
        or ids.intersection(r.resource_selector["ids"])
    ]
    revisions = db.execute(
        select(models.Account.id, models.Account.access_rule_generation)
        .where(models.Account.id.in_(path))
        .order_by(models.Account.id)
    )
    return {
        "forbids": [r.name for r in rows if r.effect == "forbid"],
        "inherited": len(rows),
        "versions": [tuple(row) for row in revisions],
    }


def lock_review(db: Session, account_id: UUID) -> None:
    """Drop previous reads after serializing a reviewed account change."""
    from preloop.models.crud import crud_account_halt

    crud_account_halt.lock_account(db, account_id=account_id)
    db.expire_all()


def visible_routes(db: Session, user: models.User) -> list[tuple[str, str, str]]:
    """Use the same visible names and server prefixes as the tool directory."""
    from preloop.models.crud.tool_inventory import _routes

    _, inventory = _routes(db, user, None, False)
    rows = inventory.c
    return [
        (str(key), server, name)
        for key, server, name in db.execute(
            select(rows.id, rows.source_name, rows.name)
            .where(rows.status == "active", rows.shadowed.is_(False))
            .order_by(rows.source_name, rows.name, rows.id)
        )
    ]


def route_coverage(
    db: Session, user: models.User, entries: list[models.ToolRegistryEntry]
) -> dict[tuple[UUID, str], str]:
    """Look up rule coverage only for this authorized page of exact identities."""
    from preloop.models.crud.tool_inventory import _routes

    keys = [(r.mcp_server_id, r.tool_name) for r in entries if r.mcp_server_id]
    if not keys:
        return {}
    _, inventory = _routes(db, user, None, True)
    rows = inventory.c
    return {
        (server, tool): coverage
        for server, tool, coverage in db.execute(
            select(rows.source_id, rows.upstream_name, rows.coverage).where(
                tuple_(rows.source_id, rows.upstream_name).in_(keys)
            )
        )
    }
