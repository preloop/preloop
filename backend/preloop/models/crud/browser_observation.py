"""Private security history. Never expose these queries to tenant callers."""

import re
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preloop.models import models

Observation = models.BrowserObservation


@dataclass(frozen=True)
class BrowserLink:
    """An observed membership and browser pair for an operator investigation."""

    browser_key: str
    account_id: UUID
    user_id: UUID
    username: str
    registration: bool
    session_count: int
    first_seen: datetime
    last_seen: datetime


def record(
    db: Session,
    *,
    user_id: UUID,
    browser_key: str,
    session_key: str | None,
    registration: bool,
    now: datetime,
) -> None:
    """Upsert one row per pseudonymous session, including concurrent refreshes."""
    if not re.fullmatch("[a-f0-9]{64}", browser_key):
        raise ValueError("Expected a browser digest")
    if session_key is None:
        if not registration:
            raise ValueError("A login requires a session digest")
    elif not re.fullmatch("[a-f0-9]{64}", session_key):
        raise ValueError("Expected a session digest")
    statement = insert(Observation).values(
        user_id=user_id,
        browser_key=browser_key,
        session_key=session_key or "",
        registration=registration,
        first_seen=now,
        last_seen=now,
    )
    db.execute(
        statement.on_conflict_do_update(
            constraint="uq_browser_session",
            set_={
                "registration": Observation.registration
                | statement.excluded.registration,
                "first_seen": func.least(
                    Observation.first_seen, statement.excluded.first_seen
                ),
                "last_seen": func.greatest(
                    Observation.last_seen, statement.excluded.last_seen
                ),
                "updated_at": func.now(),
            },
        )
    )
    db.commit()


def admin_links(
    db: Session, *, account_id: UUID, since: datetime, limit: int = 100
) -> list[BrowserLink]:
    """Get matching memberships, prioritizing those in the selected account."""
    user = models.User
    target = (
        select(Observation.browser_key)
        .join(user, Observation.user_id == user.id)
        .where(user.account_id == account_id, Observation.last_seen >= since)
        .group_by(Observation.browser_key)
        .order_by(func.max(Observation.last_seen).desc(), Observation.browser_key)
        .limit(limit)
    )
    query = (
        select(
            Observation.browser_key,
            user.account_id,
            user.id,
            user.username,
            func.bool_or(Observation.registration),
            func.count().filter(Observation.session_key != ""),
            func.min(Observation.first_seen),
            func.max(Observation.last_seen),
        )
        .join(user, Observation.user_id == user.id)
        .where(Observation.browser_key.in_(target), Observation.last_seen >= since)
        .group_by(Observation.browser_key, user.id)
        .order_by(
            (user.account_id == account_id).desc(),
            func.max(Observation.last_seen).desc(),
            Observation.browser_key,
            user.id,
        )
        .limit(limit)
    )
    return [BrowserLink(*row) for row in db.execute(query)]


def prune(db: Session, *, before: datetime, batch_size: int = 500) -> int:
    """Remove a bounded batch without waiting for in-flight session refreshes."""
    expired = (
        select(Observation.id)
        .where(Observation.last_seen < before)
        .order_by(Observation.last_seen)
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    )
    removed = db.scalars(
        delete(Observation)
        .where(Observation.id.in_(expired))
        .returning(Observation.id)
        .execution_options(synchronize_session=False)
    ).all()
    db.commit()
    return len(removed)
