"""Account-local display labels. Never use these labels as login identifiers."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import async_object_session
from sqlalchemy.orm import Session, aliased, object_session, with_expression
from sqlalchemy.sql import ColumnElement, Select, Subquery

from preloop.models import models

INTERNAL_USERNAME = r"^(member|sso)-[0-9a-f]{32}$"


def member_directory(
    accounts: Sequence[Any] | Select[Any] | None,
    *,
    outer: Any = None,
    email: bool = True,
) -> Subquery:
    """Rank names inside each account before filtering to a page or a single id."""
    user = aliased(models.User)
    person = aliased(models.Person)

    def clean(column: Any) -> Any:
        """Collapse whitespace before testing for missing names or collisions."""
        return func.nullif(func.trim(func.regexp_replace(column, r"\s+", " ", "g")), "")

    def chosen(column: Any) -> Any:
        """Ignore only generated aliases, preserving names like member-support."""
        return case((~column.regexp_match(INTERNAL_USERNAME, flags="i"), clean(column)))

    address = func.coalesce(clean(person.email), clean(user.email))
    name = func.coalesce(
        clean(user.full_name),
        clean(person.full_name),
        chosen(person.username),
        chosen(user.username),
    )
    base = select(
        user.id,
        user.account_id,
        person.identity_status,
        address.label("email"),
        case((person.identity_status != "quarantined", name)).label("name"),
    ).join(person, person.id == user.person_id)
    if outer is not None:
        base = base.where(user.account_id == outer.account_id).correlate(outer)
    else:
        assert accounts is not None
        base = base.where(user.account_id.in_(accounts))
    rows = base.subquery()
    c = rows.c
    label: ColumnElement[Any] = c.name
    if email:
        duplicate = (
            func.count().over(partition_by=(c.account_id, func.lower(c.name))) > 1
        )
        label = case(
            (c.identity_status == "quarantined", None),
            (duplicate & (c.name != c.email), c.name + " (" + c.email + ")"),
            else_=func.coalesce(c.name, c.email),
        )
    return select(
        c.id, c.account_id, func.coalesce(label, "Member").label("display_name")
    ).subquery()


def member_label(user: Any, *, email: bool = True) -> ColumnElement[str]:
    """Project a label in a query already scoped to authorized memberships."""
    directory = member_directory(None, outer=user, email=email)
    return (
        select(directory.c.display_name)
        .where(directory.c.id == user.id)
        .correlate(user)
        .scalar_subquery()
    )


def named_users(
    accounts: Sequence[Any] | Select[Any], *, search: str | None = None
) -> Select[tuple[models.User]]:
    """Load members and account-wide labels together for a filtered page."""
    directory = member_directory(accounts)
    user = models.User
    # The joined directory exists only on this SELECT. A refresh after commit
    # must not carry its columns into a standalone User query.
    projection = with_expression(user.display_name, directory.c.display_name)
    projection.propagate_to_loaders = False
    query = (
        select(user)
        .join(directory, directory.c.id == user.id)
        .options(projection)
        .execution_options(populate_existing=True)
    )
    if search is None:
        return query

    # Search the projected label after counting collisions, before pagination.
    label = directory.c.display_name
    if term := search.strip():
        query = query.where(
            or_(
                label.icontains(term, autoescape=True),
                user.username.icontains(term, autoescape=True),
                user.email.icontains(term, autoescape=True),
            )
        )
    return query.order_by(func.lower(label), user.id)


def members_called(account_id: Any, value: str) -> Select[tuple[UUID]]:
    """Find members by exact username, email or the name a page shows for them.

    For filters a person types. Never use it to decide access: people can edit
    their own display name.

    Args:
        account_id: Account whose members are searched.
        value: Username, email address or display name, without wildcards.

    Returns:
        A select of matching membership ids.
    """
    directory = member_directory([account_id])
    user = aliased(models.User)
    wanted = " ".join(value.split()).lower()
    return (
        select(user.id)
        .join(directory, directory.c.id == user.id)
        .where(
            user.account_id == account_id,
            or_(
                user.username == value.strip(),
                func.lower(user.email) == wanted,
                func.lower(directory.c.display_name) == wanted,
            ),
        )
    )


def names_for_account(db: Session, account_id: UUID) -> dict[str, str]:
    """Name owners for an account-wide asset register."""
    directory = member_directory([account_id])
    return {
        str(uid): name
        for uid, name in db.execute(select(directory.c.id, directory.c.display_name))
    }


def names_for_ids(
    db: Session, account_ids: list[Any], ids: set[UUID]
) -> dict[UUID, str]:
    """Resolve a page in one query, including collisions outside the page."""
    if not ids or not account_ids:
        return {}
    directory = member_directory(account_ids)
    return dict(
        db.execute(
            select(directory.c.id, directory.c.display_name).where(
                directory.c.id.in_(ids)
            )
        )
        .tuples()
        .all()
    )


def member_name(user: Any, *, fallback: str = "Member") -> str:
    """Resolve a single member. Batch readers should use names_for_ids instead."""
    if isinstance(user, models.User):
        if user.display_name:
            return user.display_name
        db = object_session(user)
        if (
            db is not None
            and async_object_session(user) is None
            and user.id
            and user.account_id
        ):
            return names_for_ids(db, [user.account_id], {user.id}).get(
                user.id, fallback
            )

    # Detached principals and newly built memberships have no queryable directory.
    person = getattr(user, "__dict__", {}).get("person")
    if getattr(person, "identity_status", None) == "quarantined":
        return fallback
    for field in ("full_name", "username", "email"):
        for record in (user, person) if field == "full_name" else (person, user):
            value = getattr(record, field, None)
            if isinstance(value, str) and value.strip():
                text = " ".join(value.split())
                if not re.fullmatch(INTERNAL_USERNAME, text, re.I):
                    return text
    return fallback
