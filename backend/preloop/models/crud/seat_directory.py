"""One row per visible provider seat before hydrating logins or quota."""

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    case,
    func,
    literal,
    select,
    true,
    tuple_,
    union_all,
)
from sqlalchemy.orm import Session
from sqlalchemy.sql.selectable import CTE, Subquery

from preloop.models.crud.member_display import member_label
from preloop.models import models


def _directory(account_id: UUID) -> CTE:
    """Combine stored seats with devices whose email is absent from the gateway."""
    seat, sub = models.ProviderSubscriptionSeat, models.ProviderSubscription
    device, connection = models.ClaudeOrgDevice, models.ClaudeOrgConnection
    trim = " \t\n\r\f\v"
    today = datetime.now(timezone.utc).date()
    stored = (
        select(
            case(
                (sub.ended_on < today, 2),
                (sub.started_on > today, 1),
                else_=0,
            ).label("period_rank"),
            literal(False).label("enrolled"),
            seat.id,
            sub.provider,
            sub.id.label("group_id"),
            sub.plan_label,
            func.lower(func.btrim(seat.email, trim)).label("email"),
            seat.assigned_user_id.label("member_user_id"),
            literal(False).label("verified"),
            literal(0).label("device_count"),
        )
        .select_from(seat)
        .join(sub, sub.id == seat.subscription_id)
        .where(seat.account_id == account_id, sub.account_id == account_id)
        .cte("stored_seats")
    )
    email = func.lower(func.btrim(device.seat_email, trim))
    partition = (device.connection_id, email)
    order = (device.last_seen_at.desc(), device.id)
    # The latest device supplies the public id. The newest non-null member
    # supplies the owner, even if a more recent device has no attribution.
    devices = (
        select(
            device.id,
            device.connection_id,
            connection.name,
            email.label("email"),
            func.row_number()
            .over(partition_by=partition, order_by=order)
            .label("rank"),
            func.first_value(device.member_user_id)
            .over(
                partition_by=partition,
                order_by=(device.member_user_id.is_(None), *order),
            )
            .label("member_user_id"),
            func.bool_or(device.identity_state == "verified")
            .over(partition_by=partition)
            .label("verified"),
            func.count().over(partition_by=partition).label("device_count"),
        )
        .select_from(device)
        .join(connection, connection.id == device.connection_id)
        .where(
            device.account_id == account_id,
            connection.account_id == account_id,
            email != "",
            device.identity_state != "rejected",
            device.bootstrap_state.not_in(("offboarded", "offboarding")),
        )
        .subquery()
    ).c
    learned = select(stored.c.id).where(
        stored.c.provider == "anthropic", stored.c.email == devices.email
    )
    enrolled = select(
        literal(0),
        literal(True),
        devices.id,
        literal("anthropic"),
        devices.connection_id,
        devices.name,
        devices.email,
        devices.member_user_id,
        devices.verified,
        devices.device_count,
    ).where(devices.rank == 1, ~learned.exists())
    return union_all(select(stored), enrolled).cte("seat_directory")


def _search(
    account_id: UUID, search: str, labels: dict[str, str]
) -> tuple[Subquery, ColumnElement[bool]]:
    """Match provider, seat, plan and the account-local assigned owner."""
    directory = _directory(account_id)
    user = models.User
    query = select(directory)
    if not search.strip():
        return query.subquery(), true()
    owner = member_label(user)
    query = query.add_columns(owner.label("owner")).outerjoin(
        user, (user.account_id == account_id) & (user.id == directory.c.member_user_id)
    )
    rows = query.subquery()
    facts = func.concat_ws(
        " ",
        rows.c.provider,
        case(labels, value=rows.c.provider),
        rows.c.email,
        rows.c.plan_label,
        rows.c.owner,
    )
    return rows, facts.icontains(search.strip(), autoescape=True)


def count(
    db: Session, account_id: UUID, search: str, labels: dict[str, str]
) -> dict[str, int]:
    """Count the matched and complete account directory without returning identities."""
    rows, matches = _search(account_id, search, labels)
    matched, total = db.execute(
        select(func.count().filter(matches), func.count()).select_from(rows)
    ).one()
    return {"matched": matched, "total": total}


def page(
    db: Session,
    account_id: UUID,
    search: str,
    labels: dict[str, str],
    *,
    offset: int,
    limit: int,
    cursor: UUID | None,
) -> tuple[list[UUID], list[dict[str, Any]], dict[str, int]]:
    """Return bounded projection inputs in provider, subscription and seat order."""
    rows, matches = _search(account_id, search, labels)
    keys = (
        rows.c.period_rank,
        rows.c.enrolled,
        rows.c.provider,
        rows.c.group_id,
        rows.c.id,
    )
    query = select(rows).where(matches)
    if cursor:
        boundary = select(*keys).where(rows.c.id == cursor, matches).correlate(None)
        query = query.where(tuple_(*keys) > boundary.scalar_subquery())
    else:
        query = query.offset(offset)
    ids: list[UUID] = []
    devices: list[dict[str, Any]] = []
    positions: dict[str, int] = {}
    for row in db.execute(query.order_by(*keys).limit(limit)).mappings():
        group_id = ("claude-org:" if row["enrolled"] else "") + str(row["group_id"])
        positions.setdefault(group_id, len(positions))
        if row["enrolled"]:
            devices.append(
                {
                    "device_id": row["id"],
                    "connection_id": row["group_id"],
                    "connection_name": row["plan_label"],
                    "email": row["email"],
                    "member_user_id": row["member_user_id"],
                    "verified": row["verified"],
                    "device_count": row["device_count"],
                }
            )
        else:
            ids.append(row["id"])
    return ids, devices, positions
