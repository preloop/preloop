"""Read-only projections for the authenticated membership."""

from collections import defaultdict
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud.oauth_mcp_connection import connection_query
from preloop.models.crud.permission import _scoped_held_roles
from preloop.models.models.hierarchy import descendants


def access_summary(
    db: Session, user: models.User, permissions: list[str]
) -> dict[str, Any]:
    """Explain effective permissions using only this account's role assignments."""
    team, membership = models.Team, models.TeamMembership
    claim = models.SsoProvisioningGrant
    provisioned: dict[UUID, set[str]] = defaultdict(set)
    for assignment, link, source in db.execute(
        select(claim.user_role_id, claim.team_membership_id, claim.source).where(
            claim.user_id == user.id
        )
    ):
        if key := assignment or link:
            provisioned[key].add(source.upper())
    teams: dict[UUID, str] = {}
    memberships = []
    for key, name, link, manual in db.execute(
        select(team.id, team.name, membership.id, membership.manually_granted)
        .join(membership, membership.team_id == team.id)
        .where(membership.user_id == user.id, team.account_id == user.account_id)
        .order_by(team.name)
    ):
        teams[key] = name
        labels = sorted(provisioned[link])
        if manual:
            labels.insert(0, "Direct")
        memberships.append(dict(name=name, sources=labels))
    sources: dict[UUID, list[str]] = defaultdict(list)
    direct, inherited = models.UserRole, models.TeamRole
    for role_id, grant_id, assignment, manual in db.execute(
        select(
            direct.role_id, direct.access_grant_id, direct.id, direct.manually_granted
        ).where(direct.user_id == user.id)
    ):
        if grant_id:
            sources[role_id].append("Parent account grant")
        elif manual:
            sources[role_id].append("Direct")
        sources[role_id].extend(sorted(provisioned[assignment]))
    for role_id, team_id in db.execute(
        select(inherited.role_id, inherited.team_id).where(
            inherited.team_id.in_(teams.keys())
        )
    ):
        sources[role_id].append(f"Team · {teams[team_id]}")

    role, permission, binding = models.Role, models.Permission, models.RolePermission
    roles: dict[UUID, dict[str, Any]] = {
        key: dict(name=name, system=system, sources=sorted(sources[key]))
        for key, name, system in db.execute(
            select(role.id, role.name, role.is_system_role)
            .where(_scoped_held_roles(user.id, user.account_id))
            .order_by(role.name)
        )
    }
    owners = {r["name"] for r in roles.values() if r["system"] and r["name"] == "owner"}
    granted: dict[UUID, set[str]] = defaultdict(set)
    for pid, rid in db.execute(
        select(binding.permission_id, binding.role_id).where(
            binding.role_id.in_(roles.keys())
        )
    ):
        granted[pid].add(roles[rid]["name"])
    effective = [
        dict(
            name=name,
            category=category,
            description=description,
            roles=sorted(owners | granted[pid]),
        )
        for pid, name, category, description in db.execute(
            select(
                permission.id,
                permission.name,
                permission.category,
                permission.description,
            )
            .where(permission.name.in_(permissions))
            .order_by(permission.category, permission.name)
        )
    ]
    return dict(
        teams=memberships,
        roles=list(roles.values()),
        permissions=effective,
        grants=_subaccount_grants(db, user, teams),
    )


def _subaccount_grants(
    db: Session, user: models.User, teams: dict[UUID, str]
) -> list[dict[str, Any]]:
    """Return only active grants to the member or a team they belong to."""
    grant, target = models.AccountAccessGrant, models.account_access_grant_target
    account = models.Account
    parent = db.get(account, user.account_id)
    if parent is None:
        return []
    child_depth = parent.hierarchy_depth + 1
    child_ids = [
        child.id
        for child in descendants(db, parent)
        if child.hierarchy_depth == child_depth
    ]
    rows = db.execute(
        select(
            grant.id,
            grant.subject_type,
            grant.subject_id,
            grant.access_level,
            grant.target_mode,
            account.organization_name,
        )
        .outerjoin(target, target.c.grant_id == grant.id)
        .outerjoin(
            account,
            (account.id == target.c.subaccount_id) & account.id.in_(child_ids),
        )
        .where(
            grant.parent_account_id == user.account_id,
            grant.revoked_at.is_(None),
            or_(
                (grant.subject_type == "user") & (grant.subject_id == user.id),
                (grant.subject_type == "team") & grant.subject_id.in_(teams.keys()),
            ),
        )
        .order_by(grant.id, account.organization_name)
    )
    grants: dict[UUID, dict[str, Any]] = {}
    for key, kind, subject, level, mode, name in rows:
        item = grants.setdefault(
            key,
            dict(
                level=level,
                source="Direct" if kind == "user" else f"Team · {teams[subject]}",
                targets=None if mode == "all" else [],
            ),
        )
        if name and mode == "selected":
            item["targets"].append(name)
    return list(grants.values())


def own_agents(db: Session, user: models.User) -> list[tuple[str, str]]:
    """Limit agent rules to agents owned by the current membership."""
    agent = models.ManagedAgent
    return [
        (str(key), name)
        for key, name in db.execute(
            select(agent.id, agent.display_name).where(
                agent.account_id == user.account_id,
                agent.owner_user_id == user.id,
                agent.lifecycle_state == "active",
            )
        )
    ]


def own_clients(db: Session, user: models.User) -> list[tuple[str, str]]:
    """Match only connected registrations for this member."""
    query = connection_query(
        account_id=user.account_id, user_id=user.id, include_status=True
    )
    return [
        (f"{user.id}:{row.client_id}", row.client_name or "MCP client")
        for row in db.execute(query)
        if row.usable
    ]
