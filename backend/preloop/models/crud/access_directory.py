"""Bounded access, team and member-activity reads for the console."""

from collections import Counter
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    String,
    Uuid,
    case,
    cast,
    func,
    literal,
    literal_column,
    or_,
    select,
    text,
    tuple_,
    union_all,
)
from sqlalchemy.orm import Session, aliased

from preloop.models import crud, models
from preloop.models.crud import people_directory, tool_sets
from preloop.models.crud.access_request import digest, set_data, tool_reach
from preloop.models.crud.identity_directory import identity_directory


def directory(
    db: Session,
    account: UUID,
    *,
    teams: bool,
    q: str,
    source: str,
    cursor: str | None,
    descending: bool,
    count: bool,
    limit: int,
    controls: bool,
) -> dict[str, Any]:
    """Page assignments or teams by display name, with independent filtered counts."""
    team, member, assignment = models.Team, models.User, models.TeamMembership
    person = models.Person
    display = case(
        (person.identity_status == "quarantined", "Member"),
        else_=func.coalesce(
            func.nullif(person.full_name, ""), person.username, "Member"
        ),
    )
    selections = []
    for kind, (model, label) in tool_sets.PRINCIPALS.items():
        if teams and kind != "teams":
            continue
        key = literal("m:" + kind + ":") + cast(model.id, String)
        if kind == "users":
            label = display
        rows_query = (
            select(
                key.label("key"),
                model.id.label("id"),
                literal(kind).label("kind"),
                label.label("name"),
                model.tool_set_id.label("set_id"),
                model.updated_at.label("changed"),
                literal("Direct").label("source"),
            )
            .select_from(model)
            .where(model.account_id == account)
        )
        if kind == "users":
            rows_query = rows_query.join(person, person.id == member.person_id)
        selections.append(rows_query)
    if not teams:
        selections.append(
            select(
                literal("i:") + cast(assignment.id, String),
                member.id,
                literal("users"),
                display,
                team.tool_set_id,
                assignment.updated_at,
                team.name,
            )
            .select_from(assignment)
            .join(member, member.id == assignment.user_id)
            .join(person, person.id == member.person_id)
            .join(team, team.id == assignment.team_id)
            .where(
                member.account_id == account,
                team.account_id == account,
                team.tool_set_id.is_not(None),
            )
        )
    base = union_all(*selections).subquery()
    c = base.c
    sets = models.ToolSet
    query = select(
        base,
        func.lower(c.name).label("sort_name"),
        sets.name.label("selection"),
        sets.enabled,
    ).outerjoin(sets, (sets.id == c.set_id) & (sets.account_id == account))
    if source in tool_sets.PRINCIPALS:
        query = query.where(c.kind == source)
    elif source == "unassigned":
        query = query.where(c.set_id.is_(None))
    elif source == "inherited":
        query = query.where(c.key.startswith("i:"))
    elif source == "direct":
        query = query.where(c.key.startswith("m:"), c.set_id.is_not(None))
    if q:
        tools = select(models.ToolSetMember.tool_set_id).where(
            models.ToolSetMember.tool_name.icontains(q, autoescape=True)
        )
        query = query.where(
            or_(
                c.name.icontains(q, autoescape=True),
                c.source.icontains(q, autoescape=True),
                sets.name.icontains(q, autoescape=True),
                sets.id.in_(tools),
            )
        )
    if count:
        return dict(
            total=db.scalar(select(func.count()).select_from(base)),
            matched=db.scalar(select(func.count()).select_from(query.subquery())),
        )
    order = func.lower(c.name)
    if cursor:
        boundary = people_directory.decode_cursor(cursor)
        query = query.where(
            tuple_(order, c.key) < boundary
            if descending
            else tuple_(order, c.key) > boundary
        )
    rows = db.execute(
        query.order_by(
            *((order.desc(), c.key.desc()) if descending else (order, c.key))
        ).limit(limit + 1)
    ).all()
    ids = [row.id for row in rows[:limit] if row.kind == "teams"]
    counts = (
        dict(
            db.execute(
                select(assignment.team_id, func.count())
                .where(assignment.team_id.in_(ids))
                .group_by(assignment.team_id)
            ).all()
        )
        if ids
        else {}
    )
    roles = (
        crud.crud_team_role.get_roles_for_teams(db, account_id=account, team_ids=ids)
        if controls and ids
        else {}
    )
    items = [
        dict(
            id=row.key,
            subject_id=row.id,
            kind=row.kind,
            name=row.name,
            source=row.source,
            selection=row.selection,
            enabled=row.enabled,
            set_id=row.set_id,
            changed=row.changed,
            members=counts.get(row.id, 0),
            roles=[r.name for r in roles.get(row.id, [])],
        )
        for row in rows[:limit]
    ]
    last = rows[limit - 1] if len(rows) > limit else None
    return dict(
        items=items,
        next_cursor=people_directory.encode_cursor(last.sort_name, last.key)
        if last
        else None,
    )


#: A count stops here: a person's whole history must never be read to show one.
ACTIVITY_COUNT_LIMIT = 10_000

#: The rows of ``ix_audit_log_member_call``. Keep the predicate identical.
MEMBER_CALL_PREDICATE = (
    "action = 'tool_call' AND user_id IS NOT NULL AND "
    "(details ->> 'runtime_session_id') IS NULL AND (details ->> 'preview') IS NULL "
    # An agent or flow run acts with its creator's key, so the row names that
    # person. The call is still the agent's and belongs on the agent's page.
    "AND COALESCE(NULLIF(details ->> 'runtime_principal_type', ''), "
    "CASE WHEN (details ->> 'managed_agent_id') IS NULL THEN 'user' END) "
    "IN ('user', 'api_key', 'mcp_oauth')"
)


def _session_calls(user: models.User) -> Any:
    """Only direct membership attribution or this membership's authenticated key."""
    event, session, key = (
        models.RuntimeSessionActivity,
        models.RuntimeSession,
        models.ApiKey,
    )
    return (
        select(
            event.id,
            event.runtime_session_id,
            event.tool_name,
            event.server_name,
            event.status,
            event.timestamp,
            key.name.label("connection"),
            literal(None, String).label("server_id"),
        )
        .join(session, session.id == event.runtime_session_id)
        .outerjoin(
            key,
            (key.id == event.api_key_id)
            & (key.account_id == user.account_id)
            & (key.user_id == user.id),
        )
        .where(
            session.account_id == user.account_id,
            event.account_id == user.account_id,
            event.activity_type == "tool_call",
            or_(
                (event.api_key_id.is_(None))
                & (session.runtime_principal_id == str(user.id))
                & session.runtime_principal_type.in_(["member", "user", "mcp_oauth"]),
                key.id.is_not(None),
            ),
        )
    )


def _direct_calls(user: models.User) -> Any:
    """Calls of a signed-in app or personal key, which have no session.

    The gateway records those in the audit log only. A held call and its
    outcome are two rows of one correlation; the outcome is the one to show.
    """
    log = models.AuditLog
    later = aliased(log)
    correlation = log.details.op("->>")(literal_column("'correlation_id'"))
    identity = log.details.op("->")(literal_column("'upstream_identity'"))
    return select(
        log.id,
        literal(None, Uuid).label("runtime_session_id"),
        log.resource_id.label("tool_name"),
        literal(None, String).label("server_name"),
        log.status,
        func.timezone("UTC", log.timestamp).label("timestamp"),
        log.details.op("->>")(literal_column("'api_key_name'")).label("connection"),
        case(
            (
                identity.op("->>")(literal_column("'owner_kind'")) == "server",
                identity.op("->>")(literal_column("'owner_id'")),
            )
        ).label("server_id"),
    ).where(
        log.account_id == user.account_id,
        log.user_id == user.id,
        text(MEMBER_CALL_PREDICATE.replace("(details ->>", "(audit_log.details ->>")),
        or_(
            log.status != "pending_approval",
            ~select(later.id)
            .where(
                later.account_id == user.account_id,
                later.details.op("->>")(literal_column("'correlation_id'"))
                == correlation,
                later.action == "tool_call",
                later.status != "pending_approval",
            )
            .exists(),
        ),
    )


def _merged(user: models.User, limit: int, *, newest: bool, bound: Any = None) -> Any:
    """Read both sources in index order, then keep the ``limit`` nearest rows."""
    event, log, server = (
        models.RuntimeSessionActivity,
        models.AuditLog,
        models.MCPServer,
    )
    parts = []
    for query, stamp, key, naive in (
        (_session_calls(user), event.timestamp, event.id, False),
        (_direct_calls(user), log.timestamp, log.id, True),
    ):
        if bound is not None:
            at, row_id = bound
            if naive and at.tzinfo:
                at = at.astimezone(UTC).replace(tzinfo=None)
            elif not naive and not at.tzinfo:
                at = at.replace(tzinfo=UTC)
            query = query.where(
                tuple_(stamp, key) < (at, row_id) if row_id else stamp >= at
            )
        order = (stamp.desc(), key.desc()) if newest else (stamp, key)
        parts.append(select(query.order_by(*order).limit(limit).subquery()))
    rows = union_all(*parts).subquery().c
    order = (
        (rows.timestamp.desc(), rows.id.desc()) if newest else (rows.timestamp, rows.id)
    )
    return (
        select(
            rows.id,
            rows.runtime_session_id,
            rows.tool_name,
            func.coalesce(rows.server_name, server.name).label("server_name"),
            rows.status,
            rows.timestamp,
            rows.connection,
        )
        .outerjoin(
            server,
            (cast(server.id, String) == rows.server_id)
            & (server.account_id == user.account_id),
        )
        .order_by(*order)
        .limit(limit)
    )


def activity(
    db: Session, user: models.User, cursor: str | None, count: bool, limit: int
) -> dict[str, Any]:
    """Keep first use after acceptance independently of recent-case paging.

    Args:
        db: Request session.
        user: The membership whose calls are read.
        cursor: ``next_cursor`` of the previous page.
        count: Return only the total, which stops at ``ACTIVITY_COUNT_LIMIT``.
        limit: Calls per page.

    Returns:
        The total, or the first call and one page of calls, newest first.
    """
    invitation = models.UserInvitation
    if count:
        total = sum(
            db.scalar(
                select(func.count()).select_from(
                    query.with_only_columns(literal(1).label("one"))
                    .limit(ACTIVITY_COUNT_LIMIT + 1)
                    .subquery()
                )
            )
            or 0
            for query in (_session_calls(user), _direct_calls(user))
        )
        more = total > ACTIVITY_COUNT_LIMIT
        total = min(total, ACTIVITY_COUNT_LIMIT)
        return dict(total=total, matched=total) | (
            dict(total_more=True, matched_more=True) if more else {}
        )
    accepted = db.scalar(
        select(func.max(invitation.accepted_at)).where(
            invitation.account_id == user.account_id, invitation.accepted_by == user.id
        )
    )
    first = (
        db.execute(
            _merged(user, 1, newest=False, bound=(accepted or user.created_at, None))
        )
        .mappings()
        .first()
        if not cursor
        else None
    )
    bound = None
    if cursor:
        stamp, key = people_directory.decode_cursor(cursor)
        bound = (datetime.fromisoformat(stamp), UUID(key[2:]))
    rows = (
        db.execute(_merged(user, limit + 1, newest=True, bound=bound)).mappings().all()
    )
    last = rows[limit - 1] if len(rows) > limit else None
    return dict(
        first=dict(first) if first else None,
        items=[dict(row) for row in rows[:limit]],
        next_cursor=people_directory.encode_cursor(
            last["timestamp"].isoformat(), "m:" + str(last["id"])
        )
        if last
        else None,
    )


def _inherited_role_sources(
    db: Session,
    account_id: UUID,
    inherited: list[dict[str, Any]],
    teams: list[dict[str, str]],
) -> list[dict[str, Any]]:
    """Confirm team grants for the authorized member's visible teams only.

    The shared role context keeps one team name per inherited role ID. Treat it
    as a consistency check, never as the join key. Account grants have no team.
    """
    visible = {UUID(t["id"]): t["name"] for t in teams}
    counts = Counter(visible.values())
    by_role: dict[UUID, list[UUID]] = {}
    if visible and any(r.get("team_name") for r in inherited):
        grants = crud.crud_team_role.get_roles_for_teams(
            db, account_id=account_id, team_ids=list(visible)
        )
        for team_id, name in visible.items():
            if not name or not name.strip() or counts[name] != 1:
                continue
            for role in grants.get(team_id, []):
                if (role.is_system_role and role.account_id is None) or (
                    not role.is_system_role and role.account_id == account_id
                ):
                    by_role.setdefault(role.id, []).append(team_id)

    sources = []
    for row in inherited:
        role_id = row.get("id")
        ids = by_role.get(role_id, []) if role_id else []
        if not any(visible[i] == row.get("team_name") for i in ids):
            ids = []
        sources.append(dict(name=row["name"], team_ids=[str(i) for i in ids]))
    return sources


def person(db: Session, user: models.User, *, controls: bool) -> dict[str, Any]:
    """Summarize assignments without exposing sign-in credentials or other actors."""
    profile = identity_directory.profile_for_membership(db, membership_id=user.id)
    roles = identity_directory.role_context(db, membership_id=user.id)
    teams = people_directory.member_details(db, user.account_id, [user.id])[user.id]
    sources = tool_sets.assignment_sources(db, user.account_id, user_id=user.id)
    names = tool_sets.set_names(db, user.account_id, {s.tool_set_id for s in sources})
    result = dict(
        id=user.id,
        name=profile.full_name or profile.username or "Member",
        # The profile masks quarantined identities; the caller gates the viewer.
        email=profile.email,
        username=profile.username,
        member_since=user.created_at,
        active=user.is_active,
        last_login=user.last_login,
        roles=[r["name"] for r in roles[0]] if controls else ["Account default"],
        inherited=[r["name"] for r in roles[1]] if controls else [],
        teams=teams["teams"],
        approver=teams["approver"],
        limits=[
            dict(
                source=s.source,
                label=s.label if s.source == "team" else "Direct",
                name=names.get(s.tool_set_id, "Unavailable"),
            )
            for s in sources
        ],
    )
    if controls:
        # Presence distinguishes assigned roles from the legacy account default.
        result["inherited_role_sources"] = _inherited_role_sources(
            db, user.account_id, roles[1], teams["teams"]
        )
    return result


def team_review(
    db: Session,
    account: UUID,
    team_id: UUID,
    action: str,
    user_id: UUID | None,
    *,
    lock: bool = False,
) -> dict[str, Any]:
    """Compare roles and intersections for every affected member before a team change."""
    team, link, user = models.Team, models.TeamMembership, models.User
    query = select(team).where(team.account_id == account, team.id == team_id)
    row = db.scalar(
        query.with_for_update().execution_options(populate_existing=True)
        if lock
        else query
    )
    if row is None:
        raise LookupError("Team unavailable")
    links = select(link).where(link.team_id == team_id).order_by(link.user_id)
    memberships = {
        m.user_id: m for m in db.scalars(links.with_for_update() if lock else links)
    }
    if user_id and action in ("delete", "inspect"):
        raise ValueError("This action takes no additional member.")
    if action in ("add", "remove") and (
        not user_id or ((user_id in memberships) == (action == "add"))
    ):
        raise ValueError("Membership changed. Review the team again.")
    ids = set(memberships)
    if user_id:
        ids.add(user_id)
    users = (
        select(user)
        .where(user.account_id == account, user.id.in_(ids))
        .order_by(user.id)
    )
    people = list(db.scalars(users.with_for_update() if lock else users))
    if len(people) != len(ids) or any(
        action == "add" and p.id == user_id and not p.is_active for p in people
    ):
        raise ValueError("Member unavailable")
    sources = tool_sets.member_assignment_sources(db, account, ids)
    set_ids = {s.tool_set_id for group in sources.values() for s in group}
    if row.tool_set_id:
        set_ids.add(row.tool_set_id)
    sets = (
        select(models.ToolSet)
        .where(models.ToolSet.account_id == account, models.ToolSet.id.in_(set_ids))
        .order_by(models.ToolSet.id)
    )
    selections = {
        s.id: s
        for s in db.scalars(
            sets.with_for_update().execution_options(populate_existing=True)
            if lock
            else sets
        )
    }
    if len(selections) != len(set_ids):
        raise ValueError("A tool set is no longer available.")
    roles = crud.crud_team_role.get_roles_for_teams(
        db, account_id=account, team_ids=[team_id]
    ).get(team_id, [])
    profiles, _ = identity_directory.projections_for_memberships(
        db, membership_ids=list(ids)
    )
    # Keep duplicate grants from different teams until after excluding this team.
    direct, via, role = models.UserRole, models.TeamRole, models.Role
    other_roles: dict[UUID, set[UUID]] = {uid: set() for uid in ids}
    for uid, rid in db.execute(
        union_all(
            select(direct.user_id, direct.role_id).where(direct.user_id.in_(ids)),
            select(link.user_id, via.role_id)
            .join(via, via.team_id == link.team_id)
            .join(team, team.id == link.team_id)
            .where(
                link.user_id.in_(ids), team.account_id == account, team.id != team_id
            ),
        )
    ):
        other_roles[uid].add(rid)
    assigned = {r.id for r in roles}
    role_ids = assigned.union(*other_roles.values())
    names = dict(
        db.execute(
            select(role.id, role.name).where(
                role.id.in_(role_ids),
                ((role.account_id == account) & role.is_system_role.is_(False))
                | (role.account_id.is_(None) & role.is_system_role.is_(True)),
            )
        ).all()
    )
    rp, perm = models.RolePermission, models.Permission
    perms: dict[UUID, set[str]] = {rid: set() for rid in names}
    for rid, value in db.execute(
        select(rp.role_id, perm.name)
        .join(perm, perm.id == rp.permission_id)
        .where(rp.role_id.in_(names), perm.is_active.is_(True))
    ):
        perms[rid].add(value)
    reach = tool_reach(db, account, selections)

    effects = []
    for person_row in people:
        uid = person_row.id
        others = [s for s in sources[uid] if s.source != "team" or s.label != row.name]
        affected = action == "delete" or uid == user_id
        before = other_roles[uid] | (assigned if uid in memberships else set())
        after = (
            (other_roles[uid] | assigned if action == "add" else other_roles[uid])
            if affected
            else before
        )
        prior_permissions = {p for rid in before for p in perms.get(rid, ())}
        next_permissions = {p for rid in after for p in perms.get(rid, ())}
        profile = profiles.get(uid)
        label = (profile.full_name or profile.username) if profile else None
        current_ids = [s.tool_set_id for s in sources[uid]]
        next_ids = [s.tool_set_id for s in others] if affected else current_ids
        if affected and action == "add" and row.tool_set_id:
            next_ids.append(row.tool_set_id)
        effects.append(
            dict(
                id=uid,
                name=label or "Member",
                roles=sorted(names[i] for i in before if i in names),
                gained=sorted(names[i] for i in after - before if i in names),
                lost=sorted(names[i] for i in before - after if i in names),
                gained_permissions=sorted(next_permissions - prior_permissions)
                if person_row.is_active
                else [],
                lost_permissions=sorted(prior_permissions - next_permissions)
                if person_row.is_active
                else [],
                before=reach(current_ids),
                after=reach(next_ids),
                active=person_row.is_active,
                affected=affected,
                remaining=[selections[s.tool_set_id].name for s in others],
            )
        )
    revision = digest(
        account,
        team_id,
        action,
        user_id,
        row.updated_at,
        [(m.id, m.updated_at) for m in memberships.values()],
        [set_data(s) for s in selections.values()],
        effects,
        [(r.id, r.updated_at) for r in roles],
    )
    return dict(
        name=row.name,
        description=row.description,
        selection=selections[row.tool_set_id].name if row.tool_set_id else None,
        roles=[r.name for r in roles],
        members=effects,
        revision=revision,
    )
