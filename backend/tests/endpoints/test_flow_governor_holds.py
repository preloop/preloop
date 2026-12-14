"""Recording a governor hold and reading it back (#2542)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from preloop.api.endpoints import flows
from preloop.models.crud import crud_flow_execution, crud_flow_governor_policy
from preloop.models.crud.flow_governor_policy import GovernorRevisionConflictError
from preloop.models.schemas.flow_execution import FlowExecutionCreate

import pytest

from tests.endpoints.test_flow_execution_list_precheck import _create_flow

START = datetime.now(timezone.utc) - timedelta(hours=8)


def _hold(db_session: Any, flow: Any, *, now: datetime, measured: int = 8) -> Any:
    governor = {
        "held_by": "bot_pr_cap",
        "rule_type": "open_pull_requests",
        "measured": measured,
        "threshold": 6,
        "repository": "acme/app",
        "policy_revision": 1,
    }
    return crud_flow_execution.record_precheck_skip(
        db_session,
        flow_id=flow.id,
        trigger_event_details={
            "source": "schedule",
            "payload": {
                "precheck": {"decision": "skip", "reason": "held", "governor": governor}
            },
        },
        reason="held",
        summary=f"Held by bot_pr_cap: {measured} open pull requests, cap 6",
        now=now,
    )


def test_consecutive_holds_fold_and_keep_the_latest_measure(
    db_session: Any, test_user: Any
) -> None:
    flow = _create_flow(db_session, test_user, "Held Flow")
    first = _hold(db_session, flow, now=START, measured=8)
    second = _hold(db_session, flow, now=START + timedelta(hours=1), measured=9)
    assert second.id == first.id
    document = second.trigger_event_details["payload"]["precheck"]
    assert document["skip_count"] == 2
    assert document["governor"]["measured"] == 9
    assert second.model_output_summary.endswith("9 open pull requests, cap 6")

    holds = crud_flow_execution.active_holds(db_session, flow_ids=[flow.id])
    assert holds[str(flow.id)]["held_by"] == "bot_pr_cap"
    assert holds[str(flow.id)]["held_since"] == START.isoformat()


def test_a_run_after_a_hold_ends_it_and_a_new_hold_starts_a_new_row(
    db_session: Any, test_user: Any
) -> None:
    flow = _create_flow(db_session, test_user, "Released Flow")
    first = _hold(db_session, flow, now=START)
    crud_flow_execution.create(
        db_session,
        obj_in=FlowExecutionCreate(
            flow_id=flow.id,
            status="SUCCEEDED",
            start_time=START + timedelta(hours=1),
            end_time=START + timedelta(hours=2),
            trigger_event_details={"source": "schedule", "payload": {}},
        ),
    )
    db_session.commit()
    assert crud_flow_execution.active_holds(db_session, flow_ids=[flow.id]) == {}

    again = _hold(db_session, flow, now=START + timedelta(hours=3))
    assert again.id != first.id
    holds = crud_flow_execution.active_holds(db_session, flow_ids=[flow.id])
    assert holds[str(flow.id)]["held_since"] == (START + timedelta(hours=3)).isoformat()


def test_summary_states_held_since_and_held_by(db_session: Any, test_user: Any) -> None:
    held = _create_flow(db_session, test_user, "Summary Held")
    free = _create_flow(db_session, test_user, "Summary Free")
    _hold(db_session, held, now=START)
    crud_flow_governor_policy.replace(
        db_session,
        account_id=test_user.account_id,
        enabled=True,
        rules=[{"id": "main_red", "type": "default_branch_ci"}],
        escalate_after_hours=6,
    )
    rows = [held, free]
    flows._attach_flow_stats(db_session, rows, current_user=test_user, stats_since=None)
    assert held.execution_stats["held_by"] == "bot_pr_cap"
    assert held.execution_stats["hold"]["threshold"] == 6
    assert held.execution_stats["held_since"] == START.isoformat()
    assert free.execution_stats["held_by"] is None
    assert free.execution_stats["held_since"] is None


def test_policy_replace_bumps_the_revision_and_refuses_a_stale_one(
    db_session: Any, test_user: Any
) -> None:
    account_id = test_user.account_id
    assert (
        crud_flow_governor_policy.get_for_account(db_session, account_id=account_id)
        is None
    )
    rules = [{"id": "main_red", "type": "default_branch_ci"}]
    row = crud_flow_governor_policy.replace(
        db_session,
        account_id=account_id,
        enabled=True,
        rules=rules,
        escalate_after_hours=6,
        expected_revision=0,
        updated_by_user_id=test_user.id,
    )
    assert (row.revision, row.enabled, row.rules) == (1, True, rules)
    with pytest.raises(GovernorRevisionConflictError):
        crud_flow_governor_policy.replace(
            db_session,
            account_id=account_id,
            enabled=False,
            rules=[],
            escalate_after_hours=None,
            expected_revision=0,
        )
    db_session.rollback()
    row = crud_flow_governor_policy.replace(
        db_session,
        account_id=account_id,
        enabled=False,
        rules=[],
        escalate_after_hours=None,
        expected_revision=1,
    )
    assert (row.revision, row.enabled, row.escalate_after_hours) == (2, False, None)
