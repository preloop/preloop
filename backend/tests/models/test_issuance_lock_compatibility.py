"""Credential issuance must not deadlock with usage written at the same time."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, delete, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_api_key
from preloop.models.crud.membership_lifecycle import (
    lock_for_reactivation,
    offboard_record,
)


@pytest.fixture
def member(db_engine: Engine) -> Iterator[tuple[UUID, UUID]]:
    """Commit one account and member visible to independent sessions."""
    account_id, user_id = uuid4(), uuid4()
    name = f"issuance-{user_id.hex}"
    with Session(db_engine) as db:
        db.add(models.Account(id=account_id, organization_name=name))
        db.flush()
        user = models.User(
            id=user_id,
            account_id=account_id,
            username=name,
            email=f"{name}@example.com",
        )
        db.add(user)
        db.commit()
        person_id = user.person_id
    try:
        yield account_id, user_id
    finally:
        with Session(db_engine) as db:
            for model in (models.ApiUsage, models.ApiKey):
                db.execute(delete(model).where(model.account_id == account_id))
            db.execute(delete(models.User).where(models.User.id == user_id))
            db.execute(delete(models.Account).where(models.Account.id == account_id))
            if person_id is not None:
                db.execute(delete(models.Person).where(models.Person.id == person_id))
            db.commit()


def _record_usage(db: Session, account_id: UUID, user_id: UUID) -> None:
    """Insert one usage row, which references the account and the member."""
    db.add(
        models.ApiUsage(
            account_id=account_id,
            user_id=user_id,
            endpoint="/telemetry",
            method="POST",
            status_code=200,
            duration=0.0,
        )
    )
    db.flush()


def test_runtime_key_and_telemetry_finish_together(
    db_engine: Engine, member: tuple[UUID, UUID]
) -> None:
    """Issue a key under the account lock while telemetry waits to finish."""
    account_id, user_id = member
    with (
        Session(db_engine) as issuer,
        Session(db_engine) as telemetry,
        ThreadPoolExecutor(1) as pool,
    ):
        for db in (issuer, telemetry):
            db.execute(text("SET LOCAL lock_timeout = '5s'"))
        _record_usage(telemetry, account_id, user_id)
        crud_account.lock_for_update(issuer, account_id=account_id)
        waiting = pool.submit(
            crud_account.bump_cost_revision,
            telemetry,
            account_id=account_id,
            commit=True,
        )
        key, _ = crud_api_key.create_runtime_key(
            issuer, name="Flow Execution", account_id=account_id, user_id=user_id
        )
        waiting.result(timeout=10)
        assert key.is_active
        assert telemetry.get(models.Account, account_id).meta_data == {
            "cost_cache_revision": 1
        }


@pytest.mark.parametrize("change", ["issue", "offboard", "reactivate"])
def test_issuance_still_excludes_membership_changes(
    db_engine: Engine, member: tuple[UUID, UUID], change: str
) -> None:
    """Offboarding, reactivation and other issuers wait for the new key."""
    account_id, user_id = member
    with Session(db_engine) as issuer, Session(db_engine) as other:
        crud_api_key.create_runtime_key(
            issuer,
            name="Flow Execution",
            account_id=account_id,
            user_id=user_id,
            commit=False,
        )
        other.execute(text("SET LOCAL lock_timeout = '250ms'"))
        with pytest.raises(OperationalError, match="lock timeout"):
            if change == "issue":
                crud_api_key.create_runtime_key(
                    other, name="Other", account_id=account_id, user_id=user_id
                )
            elif change == "offboard":
                offboard_record(
                    other, account_id=account_id, user_id=user_id, reason="test"
                )
            else:
                lock_for_reactivation(other, account_id=account_id, user_id=user_id)
        other.rollback()
        issuer.rollback()
