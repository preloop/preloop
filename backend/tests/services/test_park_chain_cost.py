"""Cost of a run that was parked and resumed covers every part of it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_flow_execution, crud_issue_cost
from preloop.models.schemas.flow_execution import FlowExecutionUpdate
from preloop.services import approval_park, issue_cost_rollup, pull_request_cost
from preloop.services.execution_metrics import sync_finished_execution_cost_rollup
from tests.park_chain import START, make_chain, session_factory
from tests.services.test_issue_cost_rollup import PR_URL, World

COSTS = ["1.0000", "2.0000", "4.0000"]


@pytest.fixture
def world(db_session: Session) -> World:
    return World(db_session)


def _usage(world: World, row: models.FlowExecution, cost: str) -> None:
    world.db.add(
        models.ApiUsage(
            account_id=world.account.id,
            flow_id=row.flow_id,
            flow_execution_id=row.id,
            action_type="model_gateway",
            endpoint="/v1/responses",
            method="POST",
            status_code=200,
            duration=0.1,
            currency="USD",
            estimated_cost=float(cost),
            total_tokens=100,
        )
    )


def _chain(
    world: World,
    flow: models.Flow,
    details: dict[str, Any],
    *,
    park_facts: bool = True,
) -> list[models.FlowExecution]:
    """Three linked runs that cost 1, 2 and 4 USD; the last one works."""
    rows = make_chain(world.db, flow, 3, details=details)
    for row, cost in zip(rows, COSTS, strict=True):
        row.estimated_cost = Decimal(cost)
        row.total_tokens = 100
        _usage(world, row, cost)
    world.db.commit()
    if park_facts:
        for row in rows[:-1]:
            issue_cost_rollup.record_execution_finished_safely(world.db, row.id)
    return rows


def _finish(world: World, row: models.FlowExecution, **values: Any) -> None:
    crud_flow_execution.update(
        world.db,
        db_obj=row,
        obj_in=FlowExecutionUpdate(
            status="SUCCEEDED", end_time=START + timedelta(hours=5), **values
        ),
    )
    world.db.commit()
    issue_cost_rollup.record_execution_finished_safely(world.db, row.id)


def _forget(world: World, row: models.FlowExecution) -> None:
    world.db.execute(
        delete(models.IssueCostExecution).where(
            models.IssueCostExecution.execution_id == row.id
        )
    )
    world.db.commit()


def _pull_request(world: World) -> dict[str, Any]:
    snapshot = pull_request_cost.snapshot(
        world.db, world.account.id, [PR_URL], datetime(2026, 9, 2, tzinfo=UTC)
    )
    (row,) = snapshot["rows"]
    return row


@pytest.mark.parametrize("park_facts", [True, False])
def test_every_run_of_the_chain_is_counted_once(world: World, park_facts: bool) -> None:
    chain = _chain(world, world.triage, world.issue_details(), park_facts=park_facts)
    _finish(world, chain[-1])
    # A repeated terminal hook must not count anything twice.
    issue_cost_rollup.record_execution_finished_safely(world.db, chain[-1].id)
    report = world.report()
    (row,) = report.issues
    assert (row.run_count, row.estimated_cost) == (3, 7.0)
    assert (row.cost_coverage, row.attributed_cost_usd) == ("complete", 7.0)
    assert {world.fact(run).status for run in chain} == {"SUCCEEDED"}


def test_pull_request_cost_covers_the_chain(world: World) -> None:
    chain = _chain(world, world.review, world.pr_details())
    _finish(world, chain[-1])
    row = _pull_request(world)
    assert (row["amount"], row["status"]) == (7.0, "Estimated")


def test_a_run_without_a_cost_record_makes_coverage_partial(world: World) -> None:
    chain = _chain(world, world.triage, world.issue_details())
    _finish(world, chain[-1])
    _forget(world, chain[0])
    _forget(world, chain[1])
    report = world.report()
    (row,) = report.issues
    assert row.cost_coverage == "partial"
    assert row.attributed_cost_usd is None
    assert (row.run_count, row.unknown_cost_run_count) == (3, 2)
    for bucket in (report.by_project[0], report.by_flow[0]):
        assert (bucket.cost_coverage, bucket.unknown_cost_run_count) == ("partial", 2)


def test_gap_in_the_middle_is_one_missing_run(world: World) -> None:
    chain = _chain(world, world.triage, world.issue_details())
    _finish(world, chain[-1])
    _forget(world, chain[1])
    (row,) = world.report().issues
    assert (row.run_count, row.unknown_cost_run_count) == (3, 1)


def test_a_gap_makes_the_pull_request_and_unassigned_bucket_partial(
    world: World,
) -> None:
    chain = _chain(world, world.review, world.pr_details())
    _finish(world, chain[-1])
    _forget(world, chain[0])
    assert _pull_request(world)["status"] == "Partial"
    unassigned = world.report().unassigned
    assert unassigned.cost_coverage == "partial"
    assert (unassigned.run_count, unassigned.unknown_cost_run_count) == (3, 1)


def test_a_chain_still_running_is_partial(world: World) -> None:
    _chain(world, world.triage, world.issue_details())
    (row,) = world.report().issues
    assert (row.cost_coverage, row.estimated_cost) == ("partial", 3.0)


def test_a_waiting_run_counts_what_it_spent(world: World) -> None:
    chain = _chain(world, world.triage, world.issue_details(), park_facts=False)
    first = chain[0]
    first.status = "WAITING_FOR_HUMAN"
    first.resume_execution_id = None
    world.db.commit()
    issue_cost_rollup.record_execution_finished_safely(world.db, first.id)
    (row,) = world.report().issues
    assert (row.run_count, row.estimated_cost) == (1, 1.0)


@pytest.mark.parametrize("publisher", [0, 1, 2])
def test_pull_request_published_by_one_run_belongs_to_the_chain(
    world: World, publisher: int
) -> None:
    chain = _chain(world, world.implement, world.issue_details())
    if publisher == 2:
        _finish(world, chain[2], result={"pr_url": PR_URL})
    else:
        chain[publisher].result = {"pr_url": PR_URL}
        world.db.commit()
        _finish(world, chain[2])
    row = _pull_request(world)
    assert (row["amount"], row["status"]) == (7.0, "Estimated")


def test_usage_that_lands_after_the_park_is_counted(world: World) -> None:
    chain = _chain(world, world.triage, world.issue_details())
    _usage(world, chain[0], "0.5000")
    world.db.commit()
    assert sync_finished_execution_cost_rollup(
        world.db, chain[0].id, account_id=world.account.id
    )
    assert world.fact(chain[0]).estimated_cost == Decimal("1.5000")


def test_repaired_chains_are_costed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    chain = _chain(world, world.triage, world.issue_details(), park_facts=False)
    for row in chain[1:]:
        row.status = "SUCCEEDED"
        row.end_time = START
    world.db.commit()
    # What an earlier version left: only the last run has a cost record.
    issue_cost_rollup.record_execution_finished_safely(world.db, chain[-1].id)
    for row in chain[:-1]:
        _forget(world, row)
    monkeypatch.setattr(
        "preloop.models.db.session.get_session_factory", session_factory(world.db)
    )
    assert approval_park.repair_finished_chains() == 1
    assert crud_issue_cost.get_fact(world.db, execution_id=chain[0].id) is not None
    (row,) = world.report().issues
    assert (row.run_count, row.estimated_cost) == (3, 7.0)
    assert row.cost_coverage == "complete"


def test_a_parked_run_refused_by_a_person_is_costed_as_failed(world: World) -> None:
    """The cost recorded at the pause must not keep the paused status."""
    from preloop.services import native_flow_park

    first, parked = make_chain(world.db, world.triage, 2, details=world.issue_details())
    request_id = uuid4()
    parked.status = "WAITING_FOR_HUMAN"
    parked.park_request_id = request_id
    world.db.commit()
    for row in (first, parked):
        issue_cost_rollup.record_execution_finished_safely(world.db, row.id)
    request = SimpleNamespace(
        id=request_id,
        account_id=world.account.id,
        status="declined",
        tool_name="Bash",
        tool_args={"command": "make deploy"},
    )
    assert native_flow_park.fail_closed(world.db, parked, request)
    assert {world.fact(row).status for row in (first, parked)} == {"FAILED"}
    (row,) = world.report().issues
    assert (row.run_count, row.failed_run_count) == (2, 2)


def test_scheduled_rebuild_refreshes_a_run_that_ended_while_parked(
    world: World,
) -> None:
    (parked,) = make_chain(world.db, world.triage, 1, details=world.issue_details())
    parked.status = "WAITING_FOR_HUMAN"
    world.db.commit()
    issue_cost_rollup.record_execution_finished_safely(world.db, parked.id)
    parked.status = "STOPPED"
    world.db.commit()
    window = {"start": START - timedelta(days=1), "end": START + timedelta(days=1)}
    assert crud_issue_cost.accounts_with_unrecorded_executions(
        world.db, **window, terminal_statuses=["STOPPED"], limit=5
    ) == [world.account.id]
    for expected in ((1, 1, 0), (0, 0, 0)):
        assert (
            issue_cost_rollup.rebuild(world.db, account_id=world.account.id, **window)
            == expected
        )
    assert world.fact(parked).status == "STOPPED"
