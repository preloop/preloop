"""CRUD tests for the per-user Overview guide state."""

from __future__ import annotations

import uuid
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_delivery_report_policy, crud_user
from preloop.models.crud import user_guide_preference as crud_guide

MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "preloop/models/alembic/versions/20270108_user_guide_preference.py"
)


def _bare_user(db: Session, account_id: uuid.UUID) -> models.User:
    """A user with no roles, so deleting it touches no other table."""
    suffix = uuid.uuid4().hex[:8]
    user = crud_user.create(
        db,
        obj_in={
            "account_id": account_id,
            "email": f"jane.doe.{suffix}@example.com",
            "username": f"jane-{suffix}",
            "full_name": "Jane Doe",
            "is_active": True,
            "email_verified": True,
            "hashed_password": "example",
            "user_source": "local",
        },
    )
    db.flush()
    return user


def _rows(db: Session) -> int:
    return db.execute(
        select(func.count()).select_from(models.UserGuidePreference)
    ).scalar_one()


def test_migration_round_trip(db_session: Session) -> None:
    """Protects AC 1: downgrade drops the table and upgrade recreates it.

    Rejects a downgrade that leaves the table behind, and an upgrade that
    loses the unique user index or the intent CHECK.
    """
    spec = spec_from_file_location("user_guide_preference_migration", MIGRATION)
    assert spec is not None and spec.loader is not None
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration.down_revision == "20270107_ext_policy_delivery"
    conn = db_session.connection()
    with Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()
        assert (
            conn.execute(text("SELECT to_regclass('user_guide_preference')")).scalar()
            is None
        )
        migration.upgrade()
    columns = conn.execute(
        text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'user_guide_preference'"
        )
    ).scalars()
    assert set(columns) == {
        "id",
        "created_at",
        "updated_at",
        "user_id",
        "intent",
        "welcome_dismissed_at",
        "next_steps_hidden",
        "skipped_steps",
        "legacy_migrated_at",
    }
    assert conn.execute(
        text(
            "SELECT indisunique FROM pg_index WHERE indexrelid = "
            "'ix_user_guide_preference_user_id'::regclass"
        )
    ).scalar()
    assert (
        conn.execute(
            text(
                "SELECT count(*) FROM pg_constraint "
                "WHERE conname = 'ck_user_guide_preference_intent'"
            )
        ).scalar()
        == 1
    )


def test_get_without_a_row_returns_none_and_writes_nothing(
    db_session: Session, test_user: Any
) -> None:
    """Protects AC 2 at the CRUD layer: ``get`` must never create a row."""
    before = _rows(db_session)
    assert crud_guide.get(db_session, user_id=test_user.id) is None
    assert _rows(db_session) == before


def test_upsert_creates_the_row_on_first_write(
    db_session: Session, test_user: Any
) -> None:
    """The first write creates exactly one row with defaults for the rest.

    Rejects an upsert that needs a pre-existing row, or that fills unsent
    columns with anything but their defaults.
    """
    row = crud_guide.upsert(
        db_session, user_id=test_user.id, changes={"intent": "flows"}
    )
    assert row.intent == "flows"
    assert row.next_steps_hidden is False
    assert row.skipped_steps == {}
    assert row.welcome_dismissed_at is None
    assert row.legacy_migrated_at is None


def test_upsert_applies_only_the_keys_present(
    db_session: Session, test_user: Any
) -> None:
    """A partial update leaves other columns unchanged and moves updated_at.

    Rejects an update that resets ``intent`` when only ``next_steps_hidden``
    was sent.
    """
    first = crud_guide.upsert(
        db_session, user_id=test_user.id, changes={"intent": "govern"}
    )
    stamp = first.updated_at
    row = crud_guide.upsert(
        db_session, user_id=test_user.id, changes={"next_steps_hidden": True}
    )
    assert row.id == first.id
    assert row.intent == "govern"
    assert row.next_steps_hidden is True
    assert row.updated_at >= stamp


def test_upsert_replaces_the_whole_skipped_map(
    db_session: Session, test_user: Any
) -> None:
    """``skipped_steps`` is replaced, not merged.

    Rejects a merge that keeps ``setup-budget`` after the client sent a map
    without it (which is how the console un-skips a step).
    """
    crud_guide.upsert(
        db_session,
        user_id=test_user.id,
        changes={"skipped_steps": {"setup-budget": "1", "fix-runner": "2"}},
    )
    row = crud_guide.upsert(
        db_session, user_id=test_user.id, changes={"skipped_steps": {"fix-runner": "3"}}
    )
    assert row.skipped_steps == {"fix-runner": "3"}


def test_row_is_deleted_with_its_user(db_session: Session, test_user: Any) -> None:
    """The FK cascades: deleting a user leaves no orphaned guide row."""
    user = _bare_user(db_session, test_user.account_id)
    crud_guide.upsert(db_session, user_id=user.id, changes={"intent": "explore"})
    user_id = user.id
    db_session.expunge_all()
    db_session.execute(delete(models.User).where(models.User.id == user_id))
    db_session.flush()
    assert crud_guide.get(db_session, user_id=user_id) is None


def test_delivery_report_enabled_matches_the_policy(
    db_session: Session, test_user: Any
) -> None:
    """The extracted helper follows the stored policy both ways.

    Rejects a helper that always returns the default (``True``) and ignores
    an account that turned the report off.
    """
    account_id = test_user.account_id
    assert crud_guide.delivery_report_enabled(db_session, account_id=account_id)
    crud_delivery_report_policy.save_overrides(
        db_session, account_id=account_id, overrides={"enabled": False}
    )
    db_session.flush()
    assert not crud_guide.delivery_report_enabled(db_session, account_id=account_id)


def test_upsert_survives_a_concurrent_first_write(
    db_session: Session, test_user: Any, monkeypatch: Any
) -> None:
    """Two first writes for one user must both succeed.

    Simulates the race: this request saw no row, then another request
    inserted one before this one wrote. A read-then-insert upsert hits the
    unique index here and the user's change is lost to a 500; the upsert must
    instead update the row the other request created.
    """
    crud_guide.upsert(db_session, user_id=test_user.id, changes={"intent": "govern"})
    monkeypatch.setattr(crud_guide, "get", lambda db, *, user_id: None)
    row = crud_guide.upsert(
        db_session, user_id=test_user.id, changes={"next_steps_hidden": True}
    )
    assert row.intent == "govern"
    assert row.next_steps_hidden is True
    assert _rows_for(db_session, test_user.id) == 1


def _rows_for(db: Session, user_id: uuid.UUID) -> int:
    return db.execute(
        select(func.count())
        .select_from(models.UserGuidePreference)
        .where(models.UserGuidePreference.user_id == user_id)
    ).scalar_one()
