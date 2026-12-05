"""Pre-check facts on execution list rows, and hiding skips server-side (#2541).

The console folds consecutive skips into one row with a count and offers a
"Hide skipped" toggle. Both need the list endpoint: the fold count and the
skip summary live in the trigger payload the lightweight list does not load,
and hiding skips in the browser would break the page window and the total.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import Response

from preloop.api.endpoints import flows
from preloop.models.crud import crud_flow, crud_flow_execution
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate

from tests.conftest import maybe_await


def _create_flow(db_session, test_user, name):
    return crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name=name,
            prompt_template="Test",
            trigger_event_source="github",
            trigger_event_types=["test"],
            agent_type="codex",
            agent_config={},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
            account_id=test_user.account_id,
        ),
        account_id=test_user.account_id,
    )


def _skip(db_session, flow, *, now, reason="nothing_to_do"):
    return crud_flow_execution.record_precheck_skip(
        db_session,
        flow_id=flow.id,
        trigger_event_details={
            "source": "schedule",
            "payload": {"precheck": {"decision": "skip", "reason": reason}},
        },
        reason=reason,
        summary="No open pull requests need attention",
        now=now,
    )


@pytest.mark.asyncio
async def test_folded_skip_row_carries_count_reason_and_summary(db_session, test_user):
    """One row for three ticks, with what the console needs to say so."""
    flow = _create_flow(db_session, test_user, "Quiet Flow")
    start = datetime.now(timezone.utc) - timedelta(hours=3)
    for hour in range(3):
        _skip(db_session, flow, now=start + timedelta(hours=hour))

    rows = await maybe_await(
        flows.read_flow_executions(
            db=db_session, flow_id=flow.id, current_user=test_user
        )
    )

    assert len(rows) == 1
    row = rows[0]
    assert row.status == "SKIPPED"
    assert row.precheck_skip_count == 3
    assert row.precheck_reason == "nothing_to_do"
    assert row.precheck_summary == "No open pull requests need attention"
    assert row.precheck_first_skipped_at is not None
    assert row.precheck_last_skipped_at > row.precheck_first_skipped_at


@pytest.mark.asyncio
async def test_run_rows_carry_no_skip_facts(db_session, test_user):
    """A run's own summary stays out of the list; only skips project it."""
    flow = _create_flow(db_session, test_user, "Busy Flow")
    execution = crud_flow_execution.create(
        db_session, FlowExecutionCreate(flow_id=flow.id, status="SUCCEEDED")
    )
    execution.model_output_summary = "A long agent summary"
    execution.trigger_event_details = {
        "payload": {"precheck": {"decision": "run", "checks": {}}}
    }
    db_session.add(execution)
    db_session.flush()

    rows = await maybe_await(
        flows.read_flow_executions(
            db=db_session, flow_id=flow.id, current_user=test_user
        )
    )

    assert rows[0].precheck_skip_count is None
    assert rows[0].precheck_summary is None
    assert rows[0].precheck_decision == "run"


@pytest.mark.asyncio
async def test_exclude_status_hides_skips_from_rows_and_total(db_session, test_user):
    """ "Hide skipped" is a filter, so the page and its total agree."""
    flow = _create_flow(db_session, test_user, "Mixed Flow")
    now = datetime.now(timezone.utc)
    ran = crud_flow_execution.create(
        db_session, FlowExecutionCreate(flow_id=flow.id, status="SUCCEEDED")
    )
    ran.start_time = now - timedelta(hours=5)
    db_session.add(ran)
    db_session.flush()
    _skip(db_session, flow, now=now)
    response = Response()

    rows = await maybe_await(
        flows.read_flow_executions(
            response=response,
            db=db_session,
            flow_id=flow.id,
            exclude_status=["SKIPPED"],
            current_user=test_user,
        )
    )

    assert [row.id for row in rows] == [ran.id]
    assert response.headers["X-Total-Count"] == "1"


def test_normalize_status_filters_accepts_comma_separated_exclusions():
    """The same normalisation as `status`, so `skipped` works too."""
    assert flows._normalize_status_filters(["skipped,stopped"]) == [
        "SKIPPED",
        "STOPPED",
    ]


@pytest.mark.asyncio
async def test_restricted_ci_list_honours_exclude_status(mocker):
    """A CI-authenticated caller gets the same exclusions as a user does."""
    from uuid import uuid4

    from preloop.models import crud
    from preloop.models.crud.ci_principal import CiAuthorizationContext
    from preloop.schemas.ci_principal import CiAction
    from sqlalchemy.orm import Session

    context = CiAuthorizationContext(
        account_id=uuid4(),
        principal_id=uuid4(),
        key_id=uuid4(),
        project_id=uuid4(),
        flow_id=uuid4(),
        tracker_id=uuid4(),
        repository_identifier="12345",
        repository_slug="example/repository",
        tracker_type="github",
        tracker_url=None,
        actions=frozenset(CiAction),
    )
    # The permission wrapper re-reads the CI principal; keep it synthetic.
    mocker.patch.object(crud.crud_ci_principal, "authorize", return_value=context)
    list_rows = mocker.patch.object(crud.crud_ci_execution, "list", return_value=[])
    count_rows = mocker.patch.object(crud.crud_ci_execution, "count", return_value=0)
    response = Response()

    rows = await maybe_await(
        flows.read_flow_executions(
            response=response,
            db=mocker.MagicMock(spec=Session),
            exclude_status=["skipped"],
            current_user=context,
        )
    )

    assert rows == []
    assert list_rows.call_args.kwargs["exclude_statuses"] == ["SKIPPED"]
    assert count_rows.call_args.kwargs["exclude_statuses"] == ["SKIPPED"]
    assert response.headers["X-Total-Count"] == "0"
