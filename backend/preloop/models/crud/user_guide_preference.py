"""CRUD for the per-user Overview guide state."""

import uuid
from datetime import UTC, datetime
from typing import Any, Mapping, Optional

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..models.user_guide_preference import UserGuidePreference

#: Columns ``upsert`` may write. Anything else in ``changes`` is a bug.
_WRITABLE = frozenset(
    {
        "intent",
        "welcome_dismissed_at",
        "next_steps_hidden",
        "skipped_steps",
        "legacy_migrated_at",
    }
)


def get(db: Session, *, user_id: uuid.UUID) -> Optional[UserGuidePreference]:
    """Return the user's guide row, or ``None``. Never creates a row.

    Args:
        db: Database session.
        user_id: The user.

    Returns:
        The row, or ``None`` when the user has written nothing yet.
    """
    return (
        db.query(UserGuidePreference)
        .filter(UserGuidePreference.user_id == user_id)
        .one_or_none()
    )


def upsert(
    db: Session, *, user_id: uuid.UUID, changes: Mapping[str, Any]
) -> UserGuidePreference:
    """Create the row on first write and apply only the keys present.

    One ``INSERT ... ON CONFLICT (user_id) DO UPDATE``: a read-then-insert
    let two first writes for the same user (two tabs, or two changes sent
    together) both miss the row and race into the unique index, and one of
    them failed with a 500.

    Args:
        db: Database session.
        user_id: The user whose row is written.
        changes: Column name to new value. Absent keys are left unchanged.

    Returns:
        The written row.

    Raises:
        ValueError: When ``changes`` names a column that is not writable.
    """
    unknown = set(changes) - _WRITABLE
    if unknown:
        raise ValueError(f"Not writable: {sorted(unknown)}")
    now = datetime.now(UTC)
    # Neither the server default nor ``onupdate`` fires on the conflict
    # branch of a Core insert, so ``updated_at`` is set explicitly.
    values: dict[str, Any] = {"skipped_steps": {}, **changes}
    statement = (
        pg_insert(UserGuidePreference)
        .values(id=uuid.uuid4(), user_id=user_id, updated_at=now, **values)
        .on_conflict_do_update(
            index_elements=[UserGuidePreference.user_id],
            set_={**changes, "updated_at": now},
        )
    )
    row_id = db.execute(statement.returning(UserGuidePreference.id)).scalar_one()
    db.commit()
    row = db.get(UserGuidePreference, row_id)
    assert row is not None  # written above, in this session
    db.refresh(row)
    return row


def delivery_report_enabled(db: Session, *, account_id: uuid.UUID) -> bool:
    """Whether the account's Delivery Report is turned on.

    The single source of truth for the flag: the subscription endpoint's
    ``report_enabled`` and the guide's ``delivery_report_enabled`` both read
    it from here.

    Args:
        db: Database session.
        account_id: The account.

    Returns:
        The resolved policy's ``enabled`` flag.
    """
    # Imported here: the services layer imports the CRUD package.
    from preloop.services.delivery_report import resolve_policy

    from . import delivery_report_policy as crud_delivery_report_policy

    return resolve_policy(
        crud_delivery_report_policy.get_overrides(db, account_id=account_id)
    ).enabled
