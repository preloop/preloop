"""Every run of an approval chain ends when the last one ends."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_flow_execution
from preloop.models.crud.flow_execution import RunGroupFilter
from preloop.models.schemas.flow_execution import FlowExecutionUpdate
from preloop.services import approval_park
from tests.park_chain import make_chain, make_flow, session_factory, statuses

ENDED = datetime(2026, 9, 1, 12, 0)


@pytest.fixture
def flow(db_session: Session, test_user: models.User) -> models.Flow:
    return make_flow(db_session, test_user.account_id)


def _end(db: Session, row: models.FlowExecution, status: str) -> None:
    crud_flow_execution.update(
        db,
        db_obj=row,
        obj_in=FlowExecutionUpdate(status=status, end_time=ENDED),
    )
    db.commit()


def _strand(db: Session, row: models.FlowExecution, status: str) -> None:
    """End a run on its own, as an older version left the chain."""
    row.status = status
    row.end_time = ENDED
    db.commit()


@pytest.mark.parametrize(
    ("status", "category"),
    [
        ("SUCCEEDED", None),
        ("FAILED", "resume_failed"),
        ("TIMEOUT", "resume_failed"),
        ("STOPPED", "cancelled"),
        ("CANCELED", "cancelled"),
    ],
)
def test_last_run_closes_the_whole_chain(
    db_session: Session, flow: models.Flow, status: str, category: str | None
) -> None:
    chain = make_chain(db_session, flow, 4)
    _end(db_session, chain[-1], status)
    assert statuses(db_session, chain) == [status] * 4
    assert [row.failure_category for row in chain[:-1]] == [category] * 3
    assert all(row.end_time is not None for row in chain)


def test_a_new_park_leaves_the_chain_open(
    db_session: Session, flow: models.Flow
) -> None:
    chain = make_chain(db_session, flow, 3)
    crud_flow_execution.confirm_park(
        db_session, execution_id=chain[-1].id, compute_seconds=1
    )
    assert statuses(db_session, chain) == [
        "RESUMING",
        "RESUMING",
        "WAITING_FOR_HUMAN",
    ]


def test_refused_last_approval_closes_the_chain(
    db_session: Session, flow: models.Flow
) -> None:
    chain = make_chain(db_session, flow, 3)
    last = chain[-1]
    last.status = "WAITING_FOR_HUMAN"
    last.park_request_id = flow.id
    db_session.commit()
    assert crud_flow_execution.fail_parked_for_request(
        db_session,
        execution_id=last.id,
        approval_request_id=flow.id,
        failure_category="approval_denied",
        error_message="refused",
    )
    assert statuses(db_session, chain) == ["FAILED"] * 3


def test_stopping_the_tree_closes_the_chain(
    db_session: Session, flow: models.Flow
) -> None:
    chain = make_chain(db_session, flow, 3)
    assert crud_flow_execution.stop_for_parent_stop(
        db_session, execution_id=chain[-1].id, reason="parent stopped"
    )
    assert statuses(db_session, chain) == ["STOPPED"] * 3


def test_repair_closes_rows_left_by_an_older_version(
    db_session: Session, flow: models.Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    stuck = make_chain(db_session, flow, 4)
    # Only the direct parent of the last run was closed.
    _strand(db_session, stuck[3], "SUCCEEDED")
    _strand(db_session, stuck[2], "SUCCEEDED")
    alive = make_chain(db_session, flow, 3)
    monkeypatch.setattr(
        "preloop.models.db.session.get_session_factory", session_factory(db_session)
    )
    assert approval_park.repair_finished_chains() == 2
    assert statuses(db_session, stuck) == ["SUCCEEDED"] * 4
    assert stuck[0].end_time == ENDED
    assert statuses(db_session, alive) == ["RESUMING", "RESUMING", "RUNNING"]
    assert approval_park.repair_finished_chains() == 0


def test_repair_is_bounded(db_session: Session, flow: models.Flow) -> None:
    chains = [make_chain(db_session, flow, 2) for _ in range(3)]
    for chain in chains:
        _strand(db_session, chain[-1], "FAILED")
    assert len(crud_flow_execution.close_finished_park_chains(db_session, limit=2)) == 2
    assert len(crud_flow_execution.close_finished_park_chains(db_session, limit=2)) == 1


@pytest.mark.asyncio
async def test_recovery_pass_repairs_with_parking_turned_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from preloop.services.execution_monitor import ExecutionMonitor

    calls: list[Any] = []
    monkeypatch.setattr(approval_park, "park_enabled", lambda: False)
    monkeypatch.setattr(
        approval_park, "repair_finished_chains", lambda: calls.append(1) or 0
    )
    await ExecutionMonitor.__new__(ExecutionMonitor)._sweep_parked_executions()
    assert calls == [1]


def test_finished_resuming_rows_are_not_running(
    db_session: Session, flow: models.Flow
) -> None:
    stuck = make_chain(db_session, flow, 2)
    _strand(db_session, stuck[-1], "FAILED")
    alive = make_chain(db_session, flow, 2)

    def groups(by: str) -> dict[str, int]:
        rows = crud_flow_execution.run_groups(
            db_session,
            run_filter=RunGroupFilter(
                account_id=flow.account_id,
                as_of=datetime.now() + timedelta(days=3650),
            ),
            by=by,
        )
        return {row.key: row.runs for row in rows}

    assert groups("outcome") == {"running": 2, "failed": 2}
    causes = groups("cause")
    assert causes.pop("none") == 2
    assert sum(causes.values()) == 2
    listed = crud_flow_execution.get_multi(
        db_session,
        account_id=flow.account_id,
        statuses=["RUNNING", "RESUMING"],
    )
    assert {row.id for row in listed} == {row.id for row in alive}
    assert (
        crud_flow_execution.count(
            db_session, account_id=flow.account_id, statuses=["RESUMING"]
        )
        == 1
    )


def test_group_member_shows_the_outcome_it_is_filed_under(
    db_session: Session, flow: models.Flow
) -> None:
    from preloop.api.endpoints.console_work import _outcome_of

    stuck = make_chain(db_session, flow, 2)
    _strand(db_session, stuck[-1], "SUCCEEDED")
    members = crud_flow_execution.run_group_members(
        db_session,
        run_filter=RunGroupFilter(
            account_id=flow.account_id, as_of=datetime.now() + timedelta(days=3650)
        ),
        by="outcome",
        key="succeeded",
    )
    assert {row.id for row in members} == {row.id for row in stuck}
    assert {_outcome_of(row) for row in members} == {"succeeded"}
