"""A stopped run names the limit that stopped it, everywhere the same."""

import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import console_inbox as crud
from preloop.models.crud.flow_execution import failure_cause_expression
from preloop.models.schemas.flow import FlowUpdate
from preloop.models.schemas.flow_execution import FlowExecutionResponse
from preloop.services import run_limits
from preloop.services.flow_execution_limits import (
    ExecutionUsage,
    evaluate_execution_limits,
    limit_violation_message,
    resolve_execution_limits,
)
from tests.api.test_console_advisories import fail, flow

ACCESS = crud.InboxAccess(view_flows=True, manage_budgets=True)
TURNS = (
    "Execution budget exceeded: execution turn ceiling reached: 40 turns used of "
    "40 allowed (limit agent_config.limits.max_turns=40)"
)

# (category, message, cause, setting, allowed, instance default)
STOPS = [
    ("budget_exceeded", TURNS, "limit_turns", "max_iterations", 40, False),
    (
        "budget_exceeded",
        "Execution budget exceeded: execution token ceiling reached: 9,100 tokens "
        "used of 9,000 allowed (4,000 cached, 5,100 uncached)",
        "limit_tokens",
        "max_total_tokens",
        9000,
        False,
    ),
    (
        "budget_exceeded",
        "Execution budget exceeded: execution USD ceiling reached: $2.6100 spent of "
        "$2.50 allowed",
        "limit_spend",
        "max_budget",
        2.5,
        False,
    ),
    (
        "default_limit_reached",
        "Execution budget exceeded: default execution turn ceiling reached: 30 "
        "turns used of 30 allowed (instance default)",
        "limit_turns",
        "max_iterations",
        30,
        True,
    ),
    (
        "budget_exceeded",
        "Model gateway budget exceeded: account monthly limit reached",
        "limit_budget",
        None,
        None,
        False,
    ),
    (
        "budget_exceeded",
        "Model gateway budget exceeded: pricing unavailable for requested model",
        "limit_unpriced",
        None,
        None,
        False,
    ),
    (
        "budget_exceeded",
        "Monthly limit for hosted models reached",
        "limit_hosted",
        None,
        None,
        False,
    ),
    ("budget_exceeded", "The agent stopped", "limit_unknown", None, None, False),
    ("budget_exceeded", None, "limit_unknown", None, None, False),
    (
        "model_transient",
        "exceeded retry limit, last status: 429 Too Many Requests",
        "provider_rate_limit",
        None,
        None,
        False,
    ),
    (
        "timeout",
        "Execution timed out after 601 seconds (budget 600 seconds from launch) "
        "(this flow's timeout budget)",
        "timeout",
        "timeout_seconds",
        600,
        False,
    ),
]


def stopped(
    db: Session, target: models.Flow, category: str, message: str | None
) -> models.FlowExecution:
    """Add one failed run with its refusal."""
    run = fail(db, target, category)
    run.error_message = message
    db.flush()
    return run


@pytest.mark.parametrize(
    ("category", "message", "cause", "setting", "allowed", "default"), STOPS
)
def test_each_limit_is_named_with_its_setting(
    db_session: Session,
    test_user: models.User,
    category: str,
    message: str | None,
    cause: str,
    setting: str | None,
    allowed: float | None,
    default: bool,
) -> None:
    """Python, SQL, the Inbox and the run page agree on what stopped a run."""
    target = flow(db_session, test_user)
    run = stopped(db_session, target, category, message)
    assert run_limits.cause_key(category, message) == cause
    assert (
        db_session.scalar(
            select(failure_cause_expression()).where(models.FlowExecution.id == run.id)
        )
        == cause
    )
    rows, _ = crud.read_page(db_session, test_user, ACCESS, kind="failures")
    evidence = rows[0]["evidence"]
    assert evidence["cause"] == cause
    assert evidence["limit"] == {
        "key": cause,
        "label": run_limits.cause_label(cause),
        "setting": setting,
        "allowed": allowed,
        "instance_default": default,
    }
    detail = FlowExecutionResponse.model_validate(run, from_attributes=True)
    assert detail.stop_limit == evidence["limit"]
    assert detail.failure_cause == cause


def test_the_refusals_the_gateway_writes_are_recognised() -> None:
    """Our own sentences, built by the code that refuses, never read as unknown."""
    usage = ExecutionUsage(total_tokens=500, cost_usd=9.0, turns=50)
    for key, limits in (
        ("limit_turns", {"max_turns": 50}),
        ("limit_tokens", {"max_total_tokens": 400}),
        ("limit_spend", {"max_usd": 0.004}),
    ):
        violation = evaluate_execution_limits(
            resolve_execution_limits({"limits": limits}), usage
        )
        assert violation
        message = limit_violation_message(violation)
        assert run_limits.limit_of_message(message) == key
        described = run_limits.describe_limit("budget_exceeded", message)
        assert described and described["allowed"] == next(iter(limits.values()))


def test_an_ordinary_failure_has_no_limit(
    db_session: Session, test_user: models.User
) -> None:
    """A provider outage is not called a limit."""
    target = flow(db_session, test_user)
    run = stopped(db_session, target, "model_transient", "HTTP 503 from the provider")
    rows, _ = crud.read_page(db_session, test_user, ACCESS, kind="failures")
    assert rows[0]["evidence"]["cause"] == "model_transient"
    assert rows[0]["evidence"]["limit"] is None
    assert FlowExecutionResponse.model_validate(run).stop_limit is None


def test_two_limits_of_one_flow_are_two_notices(
    db_session: Session, test_user: models.User
) -> None:
    """Turns and a budget were one group called a spending limit."""
    target = flow(db_session, test_user)
    for message in (TURNS, TURNS, "Model gateway budget exceeded: flow monthly limit"):
        stopped(db_session, target, "budget_exceeded", message)
    rows, _ = crud.read_page(db_session, test_user, ACCESS, kind="failures")
    assert {
        row["evidence"]["cause"]: (row["evidence"]["count"], row["detail"])
        for row in rows
    } == {
        "limit_turns": (2, "Turn limit reached"),
        "limit_budget": (1, "Budget reached"),
    }


def test_the_run_list_and_the_run_name_the_cause_runs_groups_by(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A flow's recent cases read the plain list, so it says the same."""
    target = flow(db_session, test_user)
    run = stopped(db_session, target, "budget_exceeded", TURNS)
    listed = client.get(f"/api/v1/flows/executions?flow_id={target.id}")
    assert listed.status_code == 200, listed.text
    assert [row["failure_cause"] for row in listed.json()] == ["limit_turns"]
    one = client.get(f"/api/v1/flows/executions/{run.id}").json()
    assert one["failure_cause"] == "limit_turns"
    assert one["error_message"] == TURNS
    run.status = "SUCCEEDED"
    db_session.flush()
    assert FlowExecutionResponse.model_validate(run).failure_cause is None


def test_the_runs_filter_uses_the_same_cause(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The named cause filters the run list; a saved link to the old one works."""
    target = flow(db_session, test_user)
    turns = stopped(db_session, target, "budget_exceeded", TURNS)
    other = stopped(
        db_session, target, "budget_exceeded", "Model gateway budget exceeded: x"
    )

    def ids(cause: str) -> set[str]:
        response = client.get(
            f"/api/v1/runs/groups/flow/{target.id}/runs?status=failed&cause={cause}"
        )
        assert response.status_code == 200, response.text
        return {row["id"] for row in response.json()["items"]}

    assert ids("limit_turns") == {str(turns.id)}
    assert ids("budget_exceeded") == {str(turns.id), str(other.id)}


def test_repair_raises_the_limit_that_stopped_the_run(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The preview shows the stored limit and what replaces it."""
    target = flow(db_session, test_user)
    target.agent_config = {"limits": {"max_turns": 40, "max_usd": 2.5}, "other": 1}
    run = stopped(db_session, target, "budget_exceeded", TURNS)
    response = client.post(
        f"/api/v1/flows/executions/{run.id}/repair-preview",
        json={"changes": {"max_iterations": 80, "max_budget": 2.5}, "check": "limit"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["changes"] == [
        {
            "field": "max_iterations",
            "label": "Model calls per run",
            "before": "40",
            "after": "80",
        }
    ]
    refused = client.post(
        f"/api/v1/flows/executions/{run.id}/repair-preview",
        json={"changes": {"max_iterations": 0}, "check": "limit"},
    )
    assert refused.status_code == 422


def test_a_token_limit_is_a_flow_field() -> None:
    """The tooltip sent people to a field the form did not have."""
    update = FlowUpdate(agent_config={"other": 1}, max_total_tokens=5000)
    assert update.agent_config == {
        "other": 1,
        "limits": {"max_total_tokens": 5000},
    }
    assert "max_total_tokens" not in update.model_dump(exclude_unset=True)


@pytest.mark.parametrize(
    ("details", "reason"),
    [
        (
            {
                "error_type": "model_not_allowed",
                "error_detail": None,
            },
            "model_not_allowed",
        ),
        ({"error_type": "budget_limit_exceeded", "error_detail": TURNS}, "limit_turns"),
        ({"error_type": "budget_limit_exceeded"}, "limit_unknown"),
    ],
)
def test_home_activity_says_why_a_model_request_was_refused(
    db_session: Session, test_user: models.User, details: dict, reason: str
) -> None:
    """A model that is not allowed was called "blocked by budget"."""
    from types import SimpleNamespace

    from preloop.models.crud import briefing_activity

    event = models.AuditLog(
        id=uuid.uuid4(),
        account_id=test_user.account_id,
        user_id=test_user.id,
        action="model_gateway_request",
        status="budget_denied",
        timestamp=datetime.now(UTC),
        details=details,
    )
    db_session.add(event)
    db_session.flush()
    row = SimpleNamespace(
        id=str(event.id),
        kind="audit",
        subject="model_gateway_request",
        status="budget_denied",
    )
    read = SimpleNamespace(db=db_session, account=test_user.account_id)
    assert briefing_activity._denials(read, [row]) == {str(event.id): reason}  # type: ignore[arg-type]
    other = SimpleNamespace(db=db_session, account=uuid.uuid4())
    assert briefing_activity._denials(other, [row]) == {}  # type: ignore[arg-type]
