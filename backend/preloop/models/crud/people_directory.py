"""One sorted, cursor-paged list of an account's members and invitations.

Members and invitations are different records: a member holds a live grant,
an invitation only planned access. The People page shows them in one table,
so this module merges both projections under stable prefixed keys
(``m:<member id>`` and ``i:<invitation id>``), sorts them by one key, pages
them with a keyset cursor and counts each kind separately with the same
filters. Totals never depend on how many rows a page loaded.

Role labels are a projection, never stored rows: Admin when the member holds
the ``owner`` or ``admin`` role (``owner`` adds "Owner"), Approver when the
member is named on an approval workflow directly or through a team, Member
otherwise. Any other role is reported as a separate grant so a label never
hides an extra permission.
"""

import base64
import binascii
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Literal
from uuid import UUID

from sqlalchemy import (
    String,
    and_,
    case,
    cast,
    false,
    func,
    literal,
    or_,
    select,
    tuple_,
    union_all,
)
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from preloop.models.crud.member_display import member_directory
from preloop.models import models

State = Literal["active", "inactive", "pending", "expired", "accepted", "cancelled"]
RoleLabel = Literal["admin", "member", "approver"]

#: States shown when the caller does not filter: everyone who can or may act.
DEFAULT_STATES: tuple[State, ...] = ("active", "inactive", "pending", "expired")
#: Finished invitations, kept as history behind their own filter.
HISTORY_STATES: tuple[State, ...] = ("accepted", "cancelled")
MEMBER_STATES = {"active", "inactive"}
INVITATION_STATES = {"pending", "expired", "accepted", "cancelled"}
ADMIN_ROLE_NAMES = ("owner", "admin")
MAX_LIMIT = 200


class CursorError(ValueError):
    """The cursor was not issued by this list."""


@dataclass(frozen=True)
class PeopleFilter:
    """Filters applied identically to rows and to both counts."""

    search: str | None = None
    states: tuple[State, ...] = DEFAULT_STATES
    team_id: UUID | None = None
    tool_set_id: UUID | None = None
    role: RoleLabel | None = None
    role_controls: bool = True


@dataclass
class PeoplePage:
    """One page of keys in order, the next cursor and independent counts."""

    keys: list[tuple[str, UUID]]
    next_cursor: str | None
    counts: dict[str, int] = field(default_factory=dict)


def encode_cursor(sort_key: str, key: str) -> str:
    """Encode the last row's position."""
    raw = json.dumps([sort_key, key], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[str, str]:
    """Decode a cursor from :func:`encode_cursor`.

    Raises:
        CursorError: The cursor is malformed.
    """
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise CursorError("Invalid cursor") from exc
    if (
        not isinstance(value, list)
        or len(value) != 2
        or not all(isinstance(v, str) for v in value)
        or not value[1].startswith(("m:", "i:"))
    ):
        raise CursorError("Invalid cursor")
    return value[0], value[1]


def _approver_ids(db: Session, account_id: UUID) -> set[UUID]:
    """Members named on any workflow of the account, directly or by team."""
    users: set[UUID] = set()
    teams: set[UUID] = set()
    for user_ids, team_ids in db.execute(
        select(
            models.ApprovalWorkflow.approver_user_ids,
            models.ApprovalWorkflow.approver_team_ids,
        ).where(models.ApprovalWorkflow.account_id == account_id)
    ).all():
        users.update(UUID(str(u)) for u in user_ids or [])
        teams.update(UUID(str(t)) for t in team_ids or [])
    if teams:
        users.update(
            db.scalars(
                select(models.TeamMembership.user_id).where(
                    models.TeamMembership.team_id.in_(teams)
                )
            ).all()
        )
    return users


def _admin_role_ids(db: Session) -> list[UUID]:
    """Only global built-ins carry the Admin label."""
    return list(
        db.scalars(
            select(models.Role.id).where(
                models.Role.name.in_(ADMIN_ROLE_NAMES),
                models.Role.is_system_role.is_(True),
                models.Role.account_id.is_(None),
            )
        ).all()
    )


def _ids_text_contains(column: Any, ids: Iterable[UUID]) -> ColumnElement[bool]:
    """Match a comma-separated id column against any of ``ids``."""
    # UUIDs are comma-separated. A malformed entry containing a role ID
    # must not match a grant that parse_ids would discard.
    clauses = [column.op("~*")(rf"(^|,)\s*{i}\s*(,|$)") for i in ids]
    return or_(*clauses) if clauses else false()


def _member_select(
    db: Session, account_id: UUID, flt: PeopleFilter, approvers: set[UUID]
) -> Any:
    """Members as (kind, id, sort, key) with the filter applied."""
    user = models.User
    person = models.Person
    directory = member_directory([account_id])
    name = directory.c.display_name
    sort = func.lower(name)
    state = case((user.is_active.is_(True), "active"), else_="inactive")
    query = (
        select(
            literal("member").label("kind"),
            user.id.label("id"),
            sort.label("sort"),
            (literal("m:") + cast(user.id, String)).label("key"),
        )
        .select_from(user)
        .join(directory, directory.c.id == user.id)
        .join(person, person.id == user.person_id)
        .where(user.account_id == account_id)
    )
    states = set(flt.states) & MEMBER_STATES
    if not states:
        return query.where(false())
    query = query.where(state.in_(states))
    if flt.search:
        pattern = f"%{flt.search}%"
        query = query.where(
            or_(
                name.ilike(pattern),
                person.username.ilike(pattern),
                person.email.ilike(pattern),
            )
        )
    if flt.team_id is not None:
        query = query.where(
            select(models.TeamMembership.user_id)
            .where(
                models.TeamMembership.user_id == user.id,
                models.TeamMembership.team_id == flt.team_id,
            )
            .exists()
        )
    if flt.tool_set_id is not None:
        query = query.where(user.tool_set_id == flt.tool_set_id)
    if flt.role is not None:
        if not flt.role_controls:
            return query if flt.role == "admin" else query.where(false())
        admin_ids = _admin_role_ids(db)
        direct = (
            select(models.UserRole.user_id)
            .where(
                models.UserRole.user_id == user.id,
                models.UserRole.role_id.in_(admin_ids),
            )
            .exists()
            if admin_ids
            else false()
        )
        via_team = (
            select(models.TeamMembership.user_id)
            .join(models.Team, models.Team.id == models.TeamMembership.team_id)
            .join(models.TeamRole, models.TeamRole.team_id == models.Team.id)
            .where(
                models.TeamMembership.user_id == user.id,
                models.Team.account_id == account_id,
                models.TeamRole.role_id.in_(admin_ids),
            )
            .exists()
        )
        is_admin = or_(direct, via_team)
        is_approver = user.id.in_(approvers) if approvers else false()
        query = query.where(
            {
                "admin": is_admin,
                "approver": and_(~is_admin, is_approver),
                "member": and_(~is_admin, ~is_approver),
            }[flt.role]
        )
    return query


def _invitation_state(now: datetime) -> Any:
    invitation = models.UserInvitation
    return case(
        (
            and_(invitation.status == "pending", invitation.expires_at <= now),
            "expired",
        ),
        else_=invitation.status,
    )


def _invitation_select(
    db: Session, account_id: UUID, flt: PeopleFilter, now: datetime
) -> Any:
    """Invitations as (kind, id, sort, key) with the filter applied."""
    invitation = models.UserInvitation
    query = select(
        literal("invitation").label("kind"),
        invitation.id.label("id"),
        func.lower(invitation.email).label("sort"),
        (literal("i:") + cast(invitation.id, String)).label("key"),
    ).where(invitation.account_id == account_id)
    states = set(flt.states) & INVITATION_STATES
    if not states:
        return query.where(false())
    query = query.where(_invitation_state(now).in_(states))
    if flt.search:
        query = query.where(invitation.email.ilike(f"%{flt.search}%"))
    if flt.team_id is not None:
        query = query.where(_ids_text_contains(invitation.team_ids, [flt.team_id]))
    set_column = getattr(invitation, "tool_set_id", None)
    workflow_column = getattr(invitation, "workflow_id", None)
    if flt.tool_set_id is not None:
        query = query.where(
            set_column == flt.tool_set_id if set_column is not None else false()
        )
    if flt.role is not None:
        if not flt.role_controls:
            return query if flt.role == "admin" else query.where(false())
        is_admin = _ids_text_contains(invitation.role_ids, _admin_role_ids(db))
        is_approver = (
            workflow_column.is_not(None) if workflow_column is not None else false()
        )
        query = query.where(
            {
                "admin": is_admin,
                "approver": and_(~is_admin, is_approver),
                "member": and_(~is_admin, ~is_approver),
            }[flt.role]
        )
    return query


def _count(db: Session, query: Any) -> int:
    return int(db.scalar(select(func.count()).select_from(query.subquery())) or 0)


def list_people(
    db: Session,
    *,
    account_id: UUID,
    flt: PeopleFilter,
    cursor: str | None = None,
    limit: int = 50,
    descending: bool = False,
    now: datetime | None = None,
    part: Literal["page", "count", "both"] = "both",
) -> PeoplePage:
    """Return one page of member and invitation keys and their counts.

    Args:
        db: Database session; read only.
        account_id: Only rows of this account are read.
        flt: Filters applied to the rows and both filtered counts.
        cursor: Position after which the page starts.
        descending: Reverse both the name and stable tie-breaker.
        limit: Page size, at most ``MAX_LIMIT``.
        now: Clock for invitation expiry (tests).
        part: Select the page, independent counts or both for older clients.

    Returns:
        Keys in sort order, the next cursor, and counts: ``members`` and
        ``invitations`` (filtered), ``all_members`` and ``open_invitations``
        (unfiltered).

    Raises:
        CursorError: The cursor is malformed.
    """
    now = now or datetime.now(timezone.utc)
    limit = max(1, min(limit, MAX_LIMIT))
    approvers = _approver_ids(db, account_id) if flt.role else set()
    members = _member_select(db, account_id, flt, approvers)
    invitations = _invitation_select(db, account_id, flt, now)
    counts: dict[str, int] = {}
    if part != "page":
        unfiltered = PeopleFilter(states=DEFAULT_STATES)
        counts = {
            "members": _count(db, members),
            "invitations": _count(db, invitations),
            "all_members": _count(
                db, _member_select(db, account_id, unfiltered, set())
            ),
            "open_invitations": _count(
                db,
                _invitation_select(
                    db, account_id, PeopleFilter(states=("pending",)), now
                ),
            ),
        }
    if part == "count":
        return PeoplePage(keys=[], next_cursor=None, counts=counts)
    merged = union_all(members, invitations).subquery("people")
    query = select(merged.c.kind, merged.c.id, merged.c.sort, merged.c.key)
    columns = (merged.c.sort, merged.c.key)
    if cursor:
        sort_key, key = decode_cursor(cursor)
        values = tuple_(literal(sort_key), key)
        keys = tuple_(*columns)
        query = query.where(keys < values if descending else keys > values)
    order = [column.desc() if descending else column.asc() for column in columns]
    rows = db.execute(query.order_by(*order).limit(limit + 1)).all()
    more = len(rows) > limit
    rows = rows[:limit]
    return PeoplePage(
        keys=[(row.kind, row.id) for row in rows],
        next_cursor=encode_cursor(rows[-1].sort, rows[-1].key) if more else None,
        counts=counts,
    )


@dataclass(frozen=True)
class RoleIdentity:
    """An account-visible role and its stored provenance."""

    name: str
    system: bool


def role_label(
    roles: Iterable[RoleIdentity], *, approver: bool, role_controls: bool
) -> dict[str, Any]:
    """Project the three labels from effective roles and workflow duty.

    Args:
        roles: Scoped identities of the direct and inherited roles.
        approver: Named on an approval workflow, directly or by team.
        role_controls: Whether the account enforces roles at all.

    Returns:
        ``label`` (admin, member or approver), ``owner`` and ``extra``: any
        role the label does not stand for, listed so it is shown separately.
    """
    identities = set(roles)
    names = {r.name for r in identities if r.system}
    owner = "owner" in names
    if not role_controls:
        # Without role controls every member can manage the account; never
        # promise a narrower label than the access that actually applies.
        return {"label": "admin", "owner": owner, "extra": [], "enforced": False}
    if owner or "admin" in names:
        label: RoleLabel = "admin"
    elif approver:
        label = "approver"
    else:
        label = "member"
    known = {"owner", "admin", "executor"}
    extra = {r.name for r in identities if not r.system or r.name not in known}
    return {
        "label": label,
        "owner": owner,
        "extra": sorted(extra),
        "enforced": True,
    }


def member_details(
    db: Session, account_id: UUID, member_ids: list[UUID]
) -> dict[UUID, dict[str, Any]]:
    """Teams, team tool sets and approver duty for a page of members."""
    result: dict[UUID, dict[str, Any]] = {
        i: {"teams": [], "approver": False} for i in member_ids
    }
    if not member_ids:
        return result
    for user_id, team_id, team_name in db.execute(
        select(models.TeamMembership.user_id, models.Team.id, models.Team.name)
        .join(models.Team, models.Team.id == models.TeamMembership.team_id)
        .where(
            models.TeamMembership.user_id.in_(member_ids),
            models.Team.account_id == account_id,
        )
        .order_by(models.Team.name, models.Team.id)
    ).all():
        result[user_id]["teams"].append({"id": str(team_id), "name": team_name})
    approvers = _approver_ids(db, account_id)
    for member_id in member_ids:
        result[member_id]["approver"] = member_id in approvers
    return result


def invitations_by_id(
    db: Session, account_id: UUID, ids: list[UUID]
) -> dict[UUID, models.UserInvitation]:
    """Load a page of invitations of this account."""
    if not ids:
        return {}
    rows = db.scalars(
        select(models.UserInvitation).where(
            models.UserInvitation.account_id == account_id,
            models.UserInvitation.id.in_(ids),
        )
    ).all()
    return {row.id: row for row in rows}


def team_names(db: Session, account_id: UUID, ids: set[UUID]) -> dict[UUID, str]:
    """Names of this account's teams among ``ids``."""
    if not ids:
        return {}
    return dict(
        db.execute(
            select(models.Team.id, models.Team.name).where(
                models.Team.account_id == account_id, models.Team.id.in_(ids)
            )
        ).all()
    )


def role_identities(
    db: Session, account_id: UUID, ids: set[UUID]
) -> dict[UUID, RoleIdentity]:
    """Names of system roles and this account's roles among ``ids``."""
    if not ids:
        return {}
    role = models.Role
    rows = db.execute(
        select(role.id, role.name, role.is_system_role).where(
            role.id.in_(ids),
            or_(
                and_(role.account_id.is_(None), role.is_system_role.is_(True)),
                and_(role.account_id == account_id, role.is_system_role.is_(False)),
            ),
        )
    )
    return {key: RoleIdentity(name, system) for key, name, system in rows}


def role_names(db: Session, account_id: UUID, ids: set[UUID]) -> dict[UUID, str]:
    """Names of system roles and this account's roles among ``ids``."""
    if not ids:
        return {}
    return dict(
        db.execute(
            select(models.Role.id, models.Role.name).where(
                models.Role.id.in_(ids),
                or_(
                    models.Role.account_id.is_(None),
                    models.Role.account_id == account_id,
                ),
            )
        ).all()
    )


def parse_ids(value: str | None) -> list[UUID]:
    """Split a comma-separated id column, skipping malformed entries."""
    ids: list[UUID] = []
    for part in (value or "").split(","):
        try:
            ids.append(UUID(part.strip()))
        except ValueError:
            continue
    return ids


__all__ = [
    "CursorError",
    "DEFAULT_STATES",
    "HISTORY_STATES",
    "PeopleFilter",
    "PeoplePage",
    "decode_cursor",
    "encode_cursor",
    "invitations_by_id",
    "list_people",
    "member_details",
    "parse_ids",
    "role_label",
    "role_identities",
    "RoleIdentity",
    "role_names",
    "team_names",
]
