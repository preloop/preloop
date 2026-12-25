"""The precondition on a default change holds against concurrent requests.

Each caller uses its own connection, as in production, because the lock
belongs to a PostgreSQL transaction.
"""

import uuid
from collections.abc import Generator
from concurrent.futures import Future, ThreadPoolExecutor

import pytest
from sqlalchemy import Engine, delete, select, text
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_ai_model
from preloop.models.crud.ai_model import DefaultModelConflictError


@pytest.fixture
def account_models(
    db_engine: Engine,
) -> Generator[tuple[uuid.UUID, uuid.UUID, uuid.UUID], None, None]:
    """Commit an account with two models and no default, and delete it after."""
    with Session(db_engine) as setup:
        account_id = crud_account.create(
            setup,
            obj_in={"organization_name": f"default-{uuid.uuid4()}", "is_active": True},
        ).id
        rows = [
            models.AIModel(
                name=f"Example {number}",
                provider_name="openai",
                model_identifier=f"example-{number}",
                account_id=account_id,
            )
            for number in (1, 2)
        ]
        setup.add_all(rows)
        setup.commit()
        first, second = (row.id for row in rows)
    try:
        yield account_id, first, second
    finally:
        with Session(db_engine) as cleanup:
            cleanup.execute(
                delete(models.AIModel).where(models.AIModel.account_id == account_id)
            )
            cleanup.execute(
                delete(models.Account).where(models.Account.id == account_id)
            )
            cleanup.commit()


def _wait_for_lock(db_engine: Engine, pid: int, change: Future[None]) -> None:
    """Return once the other connection waits for the advisory lock."""
    with db_engine.connect() as watch:
        for _ in range(500):
            if change.done():
                break
            waiting = watch.execute(
                text(
                    "SELECT count(*) FROM pg_locks WHERE pid = :pid "
                    "AND locktype = 'advisory' AND NOT granted"
                ),
                {"pid": pid},
            ).scalar_one()
            watch.rollback()
            if waiting:
                return
            watch.execute(text("SELECT pg_sleep(0.01)"))
    pytest.fail("The second change did not wait for the first one.")


@pytest.mark.parametrize("creates", [False, True])
def test_undo_does_not_overwrite_a_default_being_chosen(
    db_engine: Engine,
    account_models: tuple[uuid.UUID, uuid.UUID, uuid.UUID],
    creates: bool,
) -> None:
    """An Undo that read "no default" still loses to a default not yet committed."""
    account_id, undone, other = account_models
    with (
        Session(db_engine) as choosing,
        Session(db_engine) as undoing,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        target = undoing.get(models.AIModel, undone)
        assert target is not None and target.is_default is False
        pid = undoing.execute(text("SELECT pg_backend_pid()")).scalar_one()
        if creates:
            chosen = crud_ai_model.create_with_account(
                choosing,
                obj_in={
                    "name": "Example 3",
                    "provider_name": "openai",
                    "model_identifier": "example-3",
                    "is_default": True,
                },
                account_id=str(account_id),
                commit=False,
            ).id
        else:
            # Hold the choice open just before its commit.
            row = choosing.get(models.AIModel, other)
            assert row is not None
            crud_ai_model._lock_default(choosing, account_id)
            row.is_default = True
            choosing.flush()
            chosen = other

        def undo() -> None:
            crud_ai_model.update(
                undoing,
                db_obj=target,
                obj_in={"is_default": True, "expected_default_model_id": None},
            )

        change = pool.submit(undo)
        try:
            _wait_for_lock(db_engine, pid, change)
        finally:
            choosing.commit()
        with pytest.raises(DefaultModelConflictError):
            change.result(timeout=10)

    with Session(db_engine) as check:
        defaults = check.scalars(
            select(models.AIModel.id).where(
                models.AIModel.account_id == account_id, models.AIModel.is_default
            )
        ).all()
    assert defaults == [chosen]


def test_a_stale_row_is_read_again_before_it_becomes_the_default(
    db_engine: Engine, account_models: tuple[uuid.UUID, uuid.UUID, uuid.UUID]
) -> None:
    """A row loaded as the default is written again when it no longer is."""
    account_id, first, second = account_models
    with Session(db_engine) as setup:
        row = setup.get(models.AIModel, first)
        assert row is not None
        crud_ai_model.update(setup, db_obj=row, obj_in={"is_default": True})
    with Session(db_engine) as stale, Session(db_engine) as other:
        loaded = stale.get(models.AIModel, first)
        newer = other.get(models.AIModel, second)
        assert loaded is not None and loaded.is_default and newer is not None
        crud_ai_model.update(other, db_obj=newer, obj_in={"is_default": True})
        crud_ai_model.update(stale, db_obj=loaded, obj_in={"is_default": True})
    with Session(db_engine) as check:
        defaults = check.scalars(
            select(models.AIModel.id).where(
                models.AIModel.account_id == account_id, models.AIModel.is_default
            )
        ).all()
    assert defaults == [first]
