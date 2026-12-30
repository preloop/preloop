"""Deleting a flow removes its runs in a fixed number of statements.

The database already cascades from a run to its logs and other records, so the
delete must not load runs (they carry evidence and workspace archives) or send
one command per run. Usage rows are billing history: they stay, unlinked, and
the stored usage totals do not move.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_flow, crud_flow_execution
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from tests.models.crud.test_flow_execution_existing_ids import _make_flow


def _runs(db: Session, flow: models.Flow, count: int) -> list[models.FlowExecution]:
    return [
        crud_flow_execution.create(
            db, FlowExecutionCreate(flow_id=flow.id, status="SUCCEEDED")
        )
        for _ in range(count)
    ]


def _log(db: Session, execution_id: UUID) -> None:
    db.add(
        models.FlowExecutionLog(
            execution_id=execution_id, log_type="agent", message="line"
        )
    )


def _usage(
    db: Session,
    account_id: UUID,
    *,
    flow_id: UUID | None,
    execution_id: UUID | None,
    principal: str,
    cost: float = 0.25,
) -> UUID:
    row = models.ApiUsage(
        account_id=account_id,
        flow_id=flow_id,
        flow_execution_id=execution_id,
        runtime_principal_type="flow_execution",
        runtime_principal_id=principal,
        endpoint="/v1/chat/completions",
        method="POST",
        status_code=200,
        duration=0.1,
        action_type="model_gateway",
        prompt_tokens=10,
        completion_tokens=5,
        total_tokens=15,
        estimated_cost=cost,
    )
    db.add(row)
    db.flush()
    return row.id


def _totals(db: Session, account_id: UUID) -> list[tuple[Any, ...]]:
    """Every stored usage total of the account, without generated columns."""
    return [
        tuple(row)
        for row in db.execute(
            text(
                "SELECT principal_id, request_count, success_count, prompt_tokens, "
                "completion_tokens, total_tokens, estimated_cost, last_usage_id "
                "FROM agent_usage_total WHERE account_id = :account "
                "ORDER BY principal_id"
            ),
            {"account": account_id},
        )
    ]


@contextmanager
def _statements(db: Session) -> Iterator[list[str]]:
    """Collect every command sent, counting each row of an executemany."""
    sent: list[str] = []
    connection = db.connection()

    def record(
        _conn: Any, _cur: Any, statement: str, params: Any, _ctx: Any, many: bool
    ) -> None:
        sent.extend([statement] * (len(params) if many else 1))

    event.listen(connection, "before_cursor_execute", record)
    try:
        yield sent
    finally:
        event.remove(connection, "before_cursor_execute", record)


def _remove_and_count(db: Session, account: Any, runs: int) -> list[str]:
    flow = _make_flow(db, account)
    for execution in _runs(db, flow, runs):
        _log(db, execution.id)
        _log(db, execution.id)
        _usage(
            db,
            account.id,
            flow_id=flow.id,
            execution_id=execution.id,
            principal=str(execution.id),
        )
    db.flush()
    flow_id, account_id = flow.id, account.id
    db.expunge_all()
    with _statements(db) as sent:
        assert crud_flow.remove(db, id=flow_id, account_id=account_id) is not None
    return sent


def test_statement_count_does_not_grow_with_runs(
    db_session: Session, create_account: Any
) -> None:
    account = create_account()

    few = _remove_and_count(db_session, account, 2)
    many = _remove_and_count(db_session, account, 50)

    assert len(many) == len(few), "\n".join(many)


def test_logs_and_linked_runs_are_removed_and_other_flows_kept(
    db_session: Session, create_account: Any
) -> None:
    account = create_account()
    flow, other = _make_flow(db_session, account), _make_flow(db_session, account)
    first, second, third = _runs(db_session, flow, 3)
    [kept] = _runs(db_session, other, 1)
    first.resume_execution_id = second.id
    third.retry_of_execution_id = first.id
    second.parent_execution_id = first.id
    kept.parent_execution_id = first.id
    for execution in (first, second, third, kept):
        _log(db_session, execution.id)
    db_session.flush()
    gone, kept_id = [first.id, second.id, third.id], kept.id

    crud_flow.remove(db_session, id=flow.id, account_id=account.id)

    db_session.expire_all()
    runs = db_session.query(models.FlowExecution)
    logs = db_session.query(models.FlowExecutionLog)
    assert runs.filter(models.FlowExecution.id.in_(gone)).count() == 0
    assert logs.filter(models.FlowExecutionLog.execution_id.in_(gone)).count() == 0
    survivor = runs.filter(models.FlowExecution.id == kept_id).one()
    assert survivor.parent_execution_id is None
    assert logs.filter(models.FlowExecutionLog.execution_id == kept_id).count() == 1


def test_flow_with_loaded_runs_is_removed(
    db_session: Session, create_account: Any
) -> None:
    """A caller that already read ``flow.executions`` can still delete."""
    account = create_account()
    flow = _make_flow(db_session, account)
    ids = [str(run.id) for run in _runs(db_session, flow, 2)]
    db_session.refresh(flow)
    assert len(flow.executions) == 2

    crud_flow.remove(db_session, id=flow.id, account_id=account.id)

    assert crud_flow_execution.existing_ids(db_session, ids) == set()


def test_usage_rows_and_totals_survive(
    db_session: Session, create_account: Any
) -> None:
    """Both links are cleared, only where they point at what was deleted."""
    account = create_account()
    flow, other = _make_flow(db_session, account), _make_flow(db_session, account)
    run, second = _runs(db_session, flow, 2)
    [other_run] = _runs(db_session, other, 1)
    shared = "shared-principal"

    def usage(flow_id: UUID | None, execution_id: UUID | None, cost: float) -> UUID:
        return _usage(
            db_session,
            account.id,
            flow_id=flow_id,
            execution_id=execution_id,
            principal=shared,
            cost=cost,
        )

    # (flow link, run link) expected after the delete.
    expected = {
        usage(flow.id, run.id, 1.0): (None, None),
        usage(flow.id, second.id, 2.0): (None, None),
        usage(None, run.id, 4.0): (None, None),
        usage(flow.id, None, 8.0): (None, None),
        usage(other.id, run.id, 16.0): (other.id, None),
        usage(flow.id, other_run.id, 32.0): (None, other_run.id),
        usage(other.id, other_run.id, 64.0): (other.id, other_run.id),
    }
    before = _totals(db_session, account.id)
    assert [row[1] for row in before] == [7]
    assert before[0][6] == Decimal(127)

    crud_flow.remove(db_session, id=flow.id, account_id=account.id)

    db_session.expire_all()
    rows = (
        db_session.query(models.ApiUsage)
        .filter(models.ApiUsage.account_id == account.id)
        .all()
    )
    assert {r.id: (r.flow_id, r.flow_execution_id) for r in rows} == expected
    assert sum(r.estimated_cost for r in rows) == 127
    assert _totals(db_session, account.id) == before


@pytest.mark.parametrize("link", ["resume_execution_id", "retry_of_execution_id"])
def test_run_of_another_flow_still_blocks_and_nothing_changes(
    db_session: Session, create_account: Any, link: str
) -> None:
    account = create_account()
    flow, other = _make_flow(db_session, account), _make_flow(db_session, account)
    [run] = _runs(db_session, flow, 1)
    [outside] = _runs(db_session, other, 1)
    setattr(outside, link, run.id)
    _log(db_session, run.id)
    usage_id = _usage(
        db_session,
        account.id,
        flow_id=flow.id,
        execution_id=run.id,
        principal=str(run.id),
    )
    db_session.flush()
    flow_id, run_id, account_id = flow.id, run.id, account.id
    before = _totals(db_session, account_id)

    savepoint = db_session.begin_nested()
    with pytest.raises(IntegrityError):
        crud_flow.remove(db_session, id=flow_id, account_id=account_id)
    savepoint.rollback()

    db_session.expire_all()
    assert crud_flow.get(db_session, id=flow_id) is not None
    usage = db_session.get(models.ApiUsage, usage_id)
    assert (usage.flow_id, usage.flow_execution_id) == (flow_id, run_id)
    assert (
        db_session.query(models.FlowExecutionLog)
        .filter(models.FlowExecutionLog.execution_id == run_id)
        .count()
        == 1
    )
    assert _totals(db_session, account_id) == before


def test_other_account_cannot_remove(db_session: Session, create_account: Any) -> None:
    account = create_account()
    flow = _make_flow(db_session, account)

    assert crud_flow.remove(db_session, id=flow.id, account_id=uuid4()) is None
    assert crud_flow.get(db_session, id=flow.id) is not None
