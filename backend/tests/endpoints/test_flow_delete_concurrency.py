"""Two requests at once: a delete never removes a live run or repeats itself.

These tests commit for real, because a lock is only visible to another
connection. Each removes the account it created.
"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from time import monotonic, sleep
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_account, crud_flow, crud_flow_execution
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.services.audit import get_audit_service
from preloop.services.flow_deletion import (
    REASON_ACTIVE_EXECUTIONS,
    FlowDeleteRefusedError,
    FlowGoneError,
    delete_flow_checked,
)


@pytest.fixture
def committed_flow(db_engine: Engine) -> Iterator[tuple[UUID, UUID]]:
    with Session(db_engine) as db:
        account = crud_account.create(
            db, obj_in={"organization_name": f"Delete {uuid4()}", "is_active": True}
        )
        flow = models.Flow(
            name="Concurrent delete",
            prompt_template="x",
            agent_type="codex",
            agent_config={},
            account_id=account.id,
        )
        db.add(flow)
        db.commit()
        ids = (account.id, flow.id)
    try:
        yield ids
    finally:
        with Session(db_engine) as db:
            crud_account.delete(db, id=ids[0])


def _delete(engine: Engine, account_id: UUID, flow_id: UUID) -> Any:
    with Session(engine) as db:
        flow = crud_flow.get(db, id=flow_id, account_id=account_id)
        actor = SimpleNamespace(id=None, account_id=account_id)
        return delete_flow_checked(db, flow=flow, account_id=account_id, actor=actor)


def _wait_for_lock(engine: Engine, future: Future[Any]) -> None:
    """Return once another connection of this test waits on a row lock."""
    deadline = monotonic() + 10
    with engine.connect() as connection:
        while monotonic() < deadline:
            assert not future.done(), "the statement did not wait for the lock"
            waiting = connection.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() "
                    "AND wait_event_type = 'Lock'"
                )
            ).scalar_one()
            connection.rollback()
            if waiting:
                return
            sleep(0.02)
    raise AssertionError("no connection waited for a lock")


def test_run_started_before_the_delete_locks_is_seen(
    db_engine: Engine, committed_flow: tuple[UUID, UUID]
) -> None:
    """The check waits for the uncommitted run, then refuses because of it."""
    account_id, flow_id = committed_flow
    with ThreadPoolExecutor(1) as pool, Session(db_engine) as starting:
        run = models.FlowExecution(flow_id=flow_id, status="PENDING")
        starting.add(run)
        starting.flush()
        run_id = str(run.id)
        future = pool.submit(_delete, db_engine, account_id, flow_id)
        _wait_for_lock(db_engine, future)
        starting.commit()
        with pytest.raises(FlowDeleteRefusedError) as refused:
            future.result(timeout=10)

    assert refused.value.reason_code == REASON_ACTIVE_EXECUTIONS
    with Session(db_engine) as db:
        assert crud_flow_execution.existing_ids(db, [run_id]) == {run_id}


def test_run_started_during_the_delete_is_not_created(
    db_engine: Engine, committed_flow: tuple[UUID, UUID]
) -> None:
    account_id, flow_id = committed_flow

    def start() -> None:
        with Session(db_engine) as db:
            crud_flow_execution.create(
                db, FlowExecutionCreate(flow_id=flow_id, status="PENDING")
            )
            db.commit()

    with ThreadPoolExecutor(1) as pool, Session(db_engine) as deleting:
        assert crud_flow.lock_for_delete(
            deleting, flow_id=flow_id, account_id=account_id
        )
        future = pool.submit(start)
        _wait_for_lock(db_engine, future)
        crud_flow.remove(deleting, id=flow_id, account_id=account_id)
        with pytest.raises(IntegrityError):
            future.result(timeout=10)


def test_second_delete_reports_the_flow_gone_and_audits_once(
    db_engine: Engine,
    committed_flow: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An app that shut down in an earlier test leaves the shared service off.
    monkeypatch.setattr(get_audit_service(), "enabled", True)
    account_id, flow_id = committed_flow
    with Session(db_engine) as second:
        # The second request resolved the flow before the first one finished.
        flow = crud_flow.get(second, id=flow_id, account_id=account_id)
        _delete(db_engine, account_id, flow_id)
        with pytest.raises(FlowGoneError):
            delete_flow_checked(
                second,
                flow=flow,
                account_id=account_id,
                actor=SimpleNamespace(id=None, account_id=account_id),
            )

    with Session(db_engine) as db:
        actions = [
            row.action
            for row in db.query(models.AuditLog)
            .filter(models.AuditLog.account_id == account_id)
            .all()
            if str(flow_id) in f"{row.resource_id} {row.details}"
        ]
    assert len(actions) == 1, actions
