"""Atomic sparse updates to the two independent console preference rows."""

from dataclasses import dataclass
from hashlib import sha256
from typing import Any
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from preloop.models import models


class StalePreferenceError(Exception):
    """The submitted revision belongs to an older or different scope."""


@dataclass
class Preferences:
    """One snapshot. The opaque revision covers both rows and their owner."""

    scope: str
    frame: models.ConsolePreference | None
    account: models.ConsoleAccountPreference | None

    def views(self, key: str | None) -> dict[str, Any]:
        """Return just one membership's choices, even after rejoining an account."""
        raw = self.account.views if self.account else None
        scoped = raw.get(key) if key and isinstance(raw, dict) else None
        return scoped if isinstance(scoped, dict) else {}

    @property
    def revision(self) -> str:
        """Bind even a first write to the effective account and membership."""
        versions = (
            self.frame.revision if self.frame else 0,
            self.account.revision if self.account else 0,
        )
        return sha256(f"{self.scope}:{versions}".encode()).hexdigest()


def scope_key(user: models.User, operator_id: UUID | None) -> str:
    """Partition responses by operator, effective person, account and membership."""
    return sha256(
        f"{operator_id}:{user.person_id}:{user.account_id}:{user.id}".encode()
    ).hexdigest()


def get(db: Session, user: models.User, operator_id: UUID | None = None) -> Preferences:
    """Read both rows in one snapshot, without materializing defaults.

    Delegated requests get only the operator's frame. Never read the effective
    person's presentation state or use it as a substitute for a missing operator.
    """
    frame, account = models.ConsolePreference, models.ConsoleAccountPreference
    scope = scope_key(user, operator_id)
    if operator_id is not None:
        choice = db.scalar(
            select(frame)
            .join(models.User, models.User.person_id == frame.person_id)
            .where(models.User.id == operator_id)
        )
        return Preferences(scope, choice, None)

    state = db.execute(
        select(frame, account)
        .select_from(models.Person)
        .outerjoin(frame, frame.person_id == models.Person.id)
        .outerjoin(
            account,
            and_(
                account.person_id == models.Person.id,
                account.account_id == user.account_id,
            ),
        )
        .where(models.Person.id == user.person_id)
        .execution_options(populate_existing=True)
    ).one()
    return Preferences(scope, state[0], state[1])


def update(
    db: Session, user: models.User, *, revision: str, changes: dict[str, Any]
) -> Preferences:
    """Serialize competing first writes and merge only the supplied fields.

    Args:
        db: Request session.
        user: Authenticated, non-delegated membership.
        revision: Last revision read by this client.
        changes: Validated fields, excluding unset keys.

    Returns:
        The committed presentation state.

    Raises:
        StalePreferenceError: The client must refresh before replaying its intent.
    """
    # The person exists even when neither preference does. Read the snapshot
    # after acquiring this lock so a waiter sees the preceding commit.
    db.execute(
        select(models.Person.id)
        .where(models.Person.id == user.person_id)
        .with_for_update()
    ).scalar_one()
    state = get(db, user)
    if state.revision != revision:
        db.rollback()
        raise StalePreferenceError
    if "new_console" in changes:
        choice = state.frame or models.ConsolePreference(person_id=user.person_id)
        if choice.new_console and not changes["new_console"]:
            from .agent_settings import cancel

            for membership in db.scalars(
                select(models.User).filter_by(person_id=user.person_id)
            ):
                cancel(
                    db,
                    membership.account_id,
                    "The new console was turned off.",
                    owner_id=membership.id,
                )
        choice.new_console = changes["new_console"]
        choice.revision = (choice.revision or 0) + 1
        db.add(choice)
    if changes.keys() - {"new_console"}:
        row = state.account or models.ConsoleAccountPreference(
            person_id=user.person_id, account_id=user.account_id
        )
        if "view_scope" in changes:
            key = changes["view_scope"]
            scoped = state.views(key).copy()
            for field in ("pins", "usage_unit"):
                if field in changes:
                    scoped[field] = changes[field]
            row.views = {**(row.views or {}), key: scoped}
        if "revealed" in changes:
            row.revealed = sorted(set(row.revealed or []).union(changes["revealed"]))
        if "hidden" in changes:
            moved = set(row.hidden or [])
            for entry, hide in changes["hidden"].items():
                (moved.add if hide else moved.discard)(entry)
            row.hidden = sorted(moved)
        if "sections" in changes:
            row.sections = {**(row.sections or {}), **changes["sections"]}
        if "home_tab" in changes:
            row.home_tab = changes["home_tab"]
        if "show_everything" in changes:
            row.show_everything = changes["show_everything"]
        row.revision = (row.revision or 0) + 1
        db.add(row)
    db.commit()
    return get(db, user)
