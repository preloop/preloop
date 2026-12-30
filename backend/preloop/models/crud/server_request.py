"""Requests to connect an MCP server, grouped per server for the Inbox."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_label
from preloop.models import models

PENDING = "pending"
#: One person's requests that may wait at the same time.
WAITING_LIMIT = 10
#: Rows the Inbox reads at once. Requests are few: this is a safety bound.
READ_LIMIT = 200


class TooManyRequestsError(ValueError):
    """The person already has as many waiting requests as allowed."""


def submit(
    db: Session,
    user: models.User,
    *,
    server_key: str,
    name: str,
    reason: str,
    catalog_id: str | None = None,
    url: str | None = None,
) -> tuple[models.ServerRequest, bool]:
    """Save one waiting request per person and server.

    Returns:
        The waiting request and whether this call created it. Asking again
        returns the request that already waits, unchanged.

    Raises:
        TooManyRequestsError: If the person has too many requests waiting.
    """
    row = models.ServerRequest
    mine = (
        row.account_id == user.account_id,
        row.requester_id == user.id,
        row.state == PENDING,
    )
    # Serialize one person's requests, so parallel calls cannot pass the limit.
    db.scalar(select(models.User.id).where(models.User.id == user.id).with_for_update())
    existing = db.scalar(select(row).where(*mine, row.server_key == server_key))
    if existing:
        return existing, False
    if (db.scalar(select(func.count(row.id)).where(*mine)) or 0) >= WAITING_LIMIT:
        raise TooManyRequestsError(
            f"You already have {WAITING_LIMIT} requests waiting. "
            "Withdraw one or wait for an answer."
        )
    created = db.scalar(
        insert(row)
        .values(
            account_id=user.account_id,
            requester_id=user.id,
            server_key=server_key,
            catalog_id=catalog_id,
            name=name,
            url=url,
            reason=reason,
        )
        .returning(row)
    )
    assert created is not None
    from .notification_delivery import publish

    publish(db, user.account_id, f"server-request:{created.id}", "connection")
    return created, True


def mine(db: Session, user: models.User, limit: int = 20) -> list[models.ServerRequest]:
    """The person's own requests, newest change first."""
    row = models.ServerRequest
    return list(
        db.scalars(
            select(row)
            .where(row.account_id == user.account_id, row.requester_id == user.id)
            .order_by((row.state == PENDING).desc(), row.updated_at.desc(), row.id)
            .limit(limit)
        )
    )


def lookup(
    db: Session,
    account_id: UUID,
    request_id: UUID,
    *,
    owner: UUID | None = None,
    lock: bool = False,
) -> models.ServerRequest:
    """One request of this account, optionally only if ``owner`` made it."""
    row = models.ServerRequest
    query = select(row).where(row.account_id == account_id, row.id == request_id)
    if owner:
        query = query.where(row.requester_id == owner)
    found = db.scalar(
        query.with_for_update().execution_options(populate_existing=True)
        if lock
        else query
    )
    if found is None:
        raise LookupError("Request unavailable")
    return found


def withdraw(db: Session, row: models.ServerRequest) -> None:
    """The requester takes the request back while it still waits."""
    if row.state != PENDING:
        raise ValueError("This request already has an answer.")
    row.state = "withdrawn"
    row.updated_at = datetime.now(UTC).replace(tzinfo=None)
    db.flush()


def decide(
    db: Session,
    row: models.ServerRequest,
    actor: models.User,
    state: str,
    *,
    reason: str | None = None,
    server_id: UUID | None = None,
) -> int:
    """Answer everyone who asked for this server.

    Returns:
        How many requests got the answer.

    Raises:
        ValueError: If the request is no longer waiting.
    """
    model = models.ServerRequest
    rows = list(
        db.scalars(
            select(model)
            .where(
                model.account_id == row.account_id,
                model.server_key == row.server_key,
                model.state == PENDING,
            )
            .order_by(model.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if row.id not in {found.id for found in rows}:
        raise ValueError("This request already has an answer.")
    now = datetime.now(UTC).replace(tzinfo=None)
    for found in rows:
        found.state = state
        found.decided_by = actor.id
        found.decision_reason = reason
        found.server_id = server_id
        found.updated_at = now
    db.flush()
    return len(rows)


def _named(
    db: Session, *where: ColumnElement[bool]
) -> list[tuple[models.ServerRequest, str]]:
    """Requests with the person's display name, oldest first."""
    row, user, person = models.ServerRequest, models.User, models.Person
    display = member_label(user)
    query = (
        select(row, display)
        .join(user, (user.id == row.requester_id) & (user.account_id == row.account_id))
        .join(person, person.id == user.person_id)
        .where(user.is_active.is_(True), *where)
        .order_by(row.created_at, row.id)
        .limit(READ_LIMIT)
    )
    return [(found, name) for found, name in db.execute(query)]


def waiting(
    db: Session, account_id: UUID
) -> list[list[tuple[models.ServerRequest, str]]]:
    """Waiting requests of active members, one group per server."""
    row = models.ServerRequest
    groups: dict[str, list[tuple[models.ServerRequest, str]]] = {}
    for found, name in _named(db, row.account_id == account_id, row.state == PENDING):
        groups.setdefault(found.server_key, []).append((found, name))
    return list(groups.values())


def answered(
    db: Session, user: models.User, since: datetime | None = None
) -> list[models.ServerRequest]:
    """The person's own requests that got an answer from someone."""
    row = models.ServerRequest
    query = select(row).where(
        row.account_id == user.account_id,
        row.requester_id == user.id,
        row.state.in_(("connected", "declined")),
    )
    if since:
        naive = since.astimezone(UTC).replace(tzinfo=None) if since.tzinfo else since
        query = query.where(row.updated_at >= naive)
    return list(db.scalars(query.order_by(row.updated_at.desc()).limit(READ_LIMIT)))
