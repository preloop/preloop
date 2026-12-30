"""Per-execution token, turn and USD ceilings (issue #840).

The acceptance criteria these pin:

* a run at its ceiling has its next gateway request refused and ends FAILED
  with the ``budget_exceeded`` category naming the ceiling;
* usage under the ceiling is untouched (the request is allowed, the run keeps
  running);
* flows without ``limits`` behave exactly as before.
"""

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_api_usage,
    crud_flow,
    crud_flow_execution,
    flow_conversation,
)
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.services import approval_park
from preloop.services.flow_child_wait import ChildOutcome, build_child_resume_details
from preloop.services.flow_execution_limits import (
    DEFAULT_LIMIT_ENV_VARS,
    ExecutionBudgetExceededError,
    ExecutionLimits,
    ExecutionUsage,
    describe_execution_limits,
    enforce_execution_limits_for_id,
    evaluate_execution_limits,
    parse_execution_limits,
)
from preloop.services.flow_failure_category import (
    FAILURE_CATEGORY_BUDGET_EXCEEDED,
    FAILURE_CATEGORY_DEFAULT_LIMIT_REACHED,
    derive_failure_category,
)


def _create_flow(db_session: Session, test_user, *, limits=None):
    agent_config = {}
    if limits is not None:
        agent_config["limits"] = limits
    return crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name="Budgeted Flow",
            prompt_template="Test",
            trigger_event_source="github",
            trigger_event_types=["test"],
            agent_type="codex",
            agent_config=agent_config,
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
            account_id=test_user.account_id,
        ),
        account_id=test_user.account_id,
    )


def _create_execution(db_session: Session, flow, *, status="RUNNING"):
    execution = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate(flow_id=flow.id, status=status),
    )
    db_session.flush()
    return execution


def _log_usage(
    db_session: Session,
    test_user,
    flow,
    execution,
    *,
    total_tokens=100,
    estimated_cost=None,
    cost_source="unpriced",
):
    return crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/openai/v1/chat/completions",
        method="POST",
        status_code=200,
        duration=0.3,
        user_id=str(test_user.id),
        account_id=str(test_user.account_id),
        flow_id=str(flow.id),
        flow_execution_id=str(execution.id),
        model_alias="openai/gpt-5",
        provider_name="openai",
        prompt_tokens=total_tokens,
        completion_tokens=0,
        total_tokens=total_tokens,
        estimated_cost=estimated_cost,
        cost_source=cost_source,
    )


# --- parsing and evaluation -------------------------------------------------


def test_parse_limits_reads_positive_values_and_ignores_junk():
    limits = parse_execution_limits(
        {"limits": {"max_total_tokens": "1000", "max_usd": 2, "max_turns": 5}}
    )
    assert limits == ExecutionLimits(max_total_tokens=1000, max_usd=2.0, max_turns=5)
    assert parse_execution_limits(None).is_empty
    assert parse_execution_limits({}).is_empty
    assert parse_execution_limits({"limits": "nope"}).is_empty
    assert parse_execution_limits(
        {"limits": {"max_total_tokens": 0, "max_usd": -1, "max_turns": "x"}}
    ).is_empty


def test_evaluate_allows_under_and_refuses_at_the_ceiling():
    limits = ExecutionLimits(max_total_tokens=100, max_usd=1.0, max_turns=3)
    assert evaluate_execution_limits(limits, ExecutionUsage(99, 0.5, 2)) is None

    tokens = evaluate_execution_limits(limits, ExecutionUsage(100, 0.5, 2))
    assert tokens is not None and tokens.kind == "max_total_tokens"
    assert "100 tokens used of 100 allowed" in tokens.message

    usd = evaluate_execution_limits(limits, ExecutionUsage(99, 1.0, 2))
    assert usd is not None and usd.kind == "max_usd"
    assert "$1.00 spent of $1.00 allowed" in usd.message

    turns = evaluate_execution_limits(limits, ExecutionUsage(99, 0.5, 3))
    assert turns is not None and turns.kind == "max_turns"
    assert "3 turns used of 3 allowed" in turns.message


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        (
            ExecutionUsage(120, 0.5, 2),
            "limit agent_config.limits.max_total_tokens=100",
        ),
        (ExecutionUsage(99, 1.25, 2), "limit agent_config.limits.max_usd=1"),
        (ExecutionUsage(99, 0.5, 4), "limit agent_config.limits.max_turns=3"),
    ],
)
def test_flow_ceiling_message_names_the_limit_its_value_and_the_usage(usage, expected):
    """The stop message says which knob fired, its value and what was used."""
    limits = ExecutionLimits(max_total_tokens=100, max_usd=1.0, max_turns=3)
    violation = evaluate_execution_limits(limits, usage)
    assert violation is not None
    assert expected in violation.message
    assert str(violation.observed) in violation.message or "$1.25" in (
        violation.message
    )
    # Still classified structurally as the flow's own ceiling.
    assert (
        derive_failure_category(
            status="FAILED",
            error_message=f"Execution budget exceeded: {violation.message}",
        )
        == FAILURE_CATEGORY_BUDGET_EXCEEDED
    )


def test_unpriced_usd_is_not_an_exceeded_usd_ceiling():
    """A cost nobody can compute cannot be shown to have crossed a limit."""
    limits = ExecutionLimits(max_usd=5.0)
    assert evaluate_execution_limits(limits, ExecutionUsage(10, None, 1)) is None


def test_parse_returns_empty_for_flows_without_limits():
    assert parse_execution_limits({"sandbox_type": "exec"}).is_empty


# --- enforcement against a real execution -----------------------------------


def test_token_ceiling_refuses_and_marks_execution_failed(
    db_session: Session, test_user
):
    flow = _create_flow(db_session, test_user, limits={"max_total_tokens": 100})
    execution = _create_execution(db_session, flow)
    _log_usage(db_session, test_user, flow, execution, total_tokens=150)
    db_session.commit()

    with pytest.raises(ExecutionBudgetExceededError) as raised:
        enforce_execution_limits_for_id(db_session, execution_id=execution.id)

    assert "Execution budget exceeded" in raised.value.message
    assert "100 allowed" in raised.value.message
    db_session.refresh(execution)
    assert execution.status == "FAILED"
    assert execution.failure_category == FAILURE_CATEGORY_BUDGET_EXCEEDED
    assert "token ceiling" in execution.error_message
    assert execution.end_time is not None


def test_usage_under_the_ceiling_is_untouched(db_session: Session, test_user):
    flow = _create_flow(db_session, test_user, limits={"max_total_tokens": 100})
    execution = _create_execution(db_session, flow)
    _log_usage(db_session, test_user, flow, execution, total_tokens=50)
    db_session.commit()

    # No exception, and the run keeps its in-flight status.
    enforce_execution_limits_for_id(db_session, execution_id=execution.id)
    db_session.refresh(execution)
    assert execution.status == "RUNNING"
    assert execution.failure_category is None


def test_flow_without_limits_runs_under_the_environment_default(
    db_session: Session, test_user, monkeypatch
):
    # No built-in default; an operator-set default bounds a flow without
    # ``limits``.
    for name in DEFAULT_LIMIT_ENV_VARS.values():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PRELOOP_DEFAULT_MAX_TOTAL_TOKENS", "20000000")
    flow = _create_flow(db_session, test_user)
    execution = _create_execution(db_session, flow)
    _log_usage(db_session, test_user, flow, execution, total_tokens=30_000_000)
    db_session.commit()

    with pytest.raises(ExecutionBudgetExceededError):
        enforce_execution_limits_for_id(db_session, execution_id=execution.id)
    db_session.refresh(execution)
    assert execution.status == "FAILED"
    assert execution.failure_category == FAILURE_CATEGORY_DEFAULT_LIMIT_REACHED


def test_flow_without_limits_is_never_refused_when_defaults_are_disabled(
    db_session: Session, test_user, monkeypatch
):
    for name in DEFAULT_LIMIT_ENV_VARS.values():
        monkeypatch.setenv(name, "0")
    flow = _create_flow(db_session, test_user)
    execution = _create_execution(db_session, flow)
    _log_usage(db_session, test_user, flow, execution, total_tokens=10_000_000)
    db_session.commit()

    enforce_execution_limits_for_id(db_session, execution_id=execution.id)
    db_session.refresh(execution)
    assert execution.status == "RUNNING"
    assert execution.failure_category is None


@pytest.mark.parametrize("nested", [False, True])
def test_denied_approval_keeps_run_budget(
    db_session: Session, test_user: models.User, nested: bool
) -> None:
    """A continuation may finish the crossing request only, even after two parks."""
    flow = _create_flow(db_session, test_user, limits={"max_usd": 0.69})
    run = _create_execution(db_session, flow, status="RESUMING")
    costs = [0.50, 0.1895] if nested else [0.6895]
    for index, cost in enumerate(costs):
        _log_usage(
            db_session, test_user, flow, run, estimated_cost=cost, cost_source="catalog"
        )
        details = approval_park.build_resume_details(
            run,
            {
                "request_id": str(uuid4()),
                "status": "denied",
                "answered_at": "2026-01-01T00:00:00Z",
            },
            resume_mode=approval_park.RESUME_FRESH_CHECKOUT
            if index
            else approval_park.RESUME_NATIVE,
        )
        child = crud_flow_execution.create(
            db_session,
            FlowExecutionCreate(
                flow_id=flow.id,
                status="RUNNING" if index == len(costs) - 1 else "RESUMING",
                trigger_event_details=details,
            ),
        )
        assert crud_flow_execution.mark_park_resumed(
            db_session, execution_id=run.id, resume_execution_id=child.id
        )
        run = child

    enforce_execution_limits_for_id(db_session, execution_id=run.id)
    _log_usage(
        db_session, test_user, flow, run, estimated_cost=0.001, cost_source="catalog"
    )
    db_session.commit()
    with pytest.raises(ExecutionBudgetExceededError):
        enforce_execution_limits_for_id(db_session, execution_id=run.id)
    db_session.refresh(run)
    assert run.failure_category == FAILURE_CATEGORY_BUDGET_EXCEEDED
    _, usage = describe_execution_limits(db_session, run)
    assert usage.cost_usd == pytest.approx(0.6905)
    assert usage.turns == len(costs) + 1
    assert usage.total_tokens == 100 * usage.turns

    # A retry may copy the trigger snapshot but has no committed park link.
    retry = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate(
            flow_id=flow.id,
            status="RUNNING",
            retry_of_execution_id=run.id,
            trigger_event_details=run.trigger_event_details,
        ),
    )
    enforce_execution_limits_for_id(db_session, execution_id=retry.id)
    assert describe_execution_limits(db_session, retry)[1].turns == 0


def test_child_wait_keeps_parent_budget_without_delegated_spend(
    db_session: Session, test_user: models.User
) -> None:
    """Only the parent's own requests count when it resumes after a child."""
    flow = _create_flow(db_session, test_user, limits={"max_turns": 2})
    parent = _create_execution(db_session, flow, status="RESUMING")
    delegated = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate(
            flow_id=flow.id, status="SUCCEEDED", parent_execution_id=parent.id
        ),
    )
    _log_usage(db_session, test_user, flow, parent)
    _log_usage(db_session, test_user, flow, delegated)
    outcome = ChildOutcome(record={"id": str(delegated.id), "status": "completed"})
    resumed = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate(
            flow_id=flow.id,
            status="RUNNING",
            trigger_event_details=build_child_resume_details(parent, [outcome]),
        ),
    )
    assert crud_flow_execution.mark_park_resumed(
        db_session, execution_id=parent.id, resume_execution_id=resumed.id
    )
    enforce_execution_limits_for_id(db_session, execution_id=resumed.id)
    _log_usage(db_session, test_user, flow, resumed)
    with pytest.raises(ExecutionBudgetExceededError):
        enforce_execution_limits_for_id(db_session, execution_id=resumed.id)


def test_park_and_conversation_overlap_counts_each_execution_once(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn recorded in both lineages consumes one turn of the budget."""
    flow = _create_flow(db_session, test_user, limits={"max_turns": 2})
    parent = _create_execution(db_session, flow, status="RESUMING")
    child = crud_flow_execution.create(
        db_session,
        FlowExecutionCreate(
            flow_id=flow.id,
            status="RUNNING",
            trigger_event_details={
                "_conversation_id": str(uuid4()),
                "_answers": {"resumed_from_execution_id": str(parent.id)},
            },
        ),
    )
    assert crud_flow_execution.mark_park_resumed(
        db_session, execution_id=parent.id, resume_execution_id=child.id
    )
    monkeypatch.setattr(
        flow_conversation, "executions", lambda db, thread: [parent.id, child.id]
    )
    _log_usage(db_session, test_user, flow, parent)
    enforce_execution_limits_for_id(db_session, execution_id=child.id)
    _log_usage(db_session, test_user, flow, child)
    assert describe_execution_limits(db_session, child)[1].turns == 2


def test_usd_ceiling_uses_priced_usage(db_session: Session, test_user):
    flow = _create_flow(db_session, test_user, limits={"max_usd": 5.0})
    execution = _create_execution(db_session, flow)
    _log_usage(
        db_session,
        test_user,
        flow,
        execution,
        total_tokens=100,
        estimated_cost=6.0,
        cost_source="catalog",
    )
    db_session.commit()

    with pytest.raises(ExecutionBudgetExceededError) as raised:
        enforce_execution_limits_for_id(db_session, execution_id=execution.id)
    assert "USD ceiling" in raised.value.message
    db_session.refresh(execution)
    assert execution.failure_category == FAILURE_CATEGORY_BUDGET_EXCEEDED


def test_usd_ceiling_does_not_block_an_unpriced_run(db_session: Session, test_user):
    flow = _create_flow(db_session, test_user, limits={"max_usd": 5.0})
    execution = _create_execution(db_session, flow)
    _log_usage(
        db_session,
        test_user,
        flow,
        execution,
        total_tokens=1_000,
        estimated_cost=None,
        cost_source="unpriced",
    )
    db_session.commit()

    enforce_execution_limits_for_id(db_session, execution_id=execution.id)
    db_session.refresh(execution)
    assert execution.status == "RUNNING"


def test_turn_ceiling_counts_one_turn_per_gateway_request(
    db_session: Session, test_user
):
    flow = _create_flow(db_session, test_user, limits={"max_turns": 2})
    execution = _create_execution(db_session, flow)
    _log_usage(db_session, test_user, flow, execution, total_tokens=10)
    _log_usage(db_session, test_user, flow, execution, total_tokens=10)
    db_session.commit()

    with pytest.raises(ExecutionBudgetExceededError) as raised:
        enforce_execution_limits_for_id(db_session, execution_id=execution.id)
    assert "turn ceiling" in raised.value.message


def test_describe_execution_limits_reports_ceilings_and_usage(
    db_session: Session, test_user
):
    flow = _create_flow(db_session, test_user, limits={"max_usd": 5.0})
    execution = _create_execution(db_session, flow)
    _log_usage(
        db_session,
        test_user,
        flow,
        execution,
        total_tokens=250,
        estimated_cost=1.5,
        cost_source="catalog",
    )
    db_session.commit()

    limits, usage = describe_execution_limits(db_session, execution)
    # The flow's own USD ceiling; no defaults are set in the environment.
    assert limits.as_dict() == {"max_usd": 5.0}
    assert limits.sources == {"max_usd": "flow"}
    assert usage.total_tokens == 250
    assert usage.cost_usd == 1.5
    assert usage.turns == 1


def test_terminal_execution_is_never_rewritten(db_session: Session, test_user):
    flow = _create_flow(db_session, test_user, limits={"max_total_tokens": 1})
    execution = _create_execution(db_session, flow, status="SUCCEEDED")
    execution.end_time = datetime.now(timezone.utc)
    _log_usage(db_session, test_user, flow, execution, total_tokens=100)
    db_session.commit()

    # A late request is still refused (the ceiling is spent), but a recorded
    # success keeps its own outcome rather than being rewritten to a failure.
    with pytest.raises(ExecutionBudgetExceededError):
        enforce_execution_limits_for_id(db_session, execution_id=execution.id)
    db_session.refresh(execution)
    assert execution.status == "SUCCEEDED"
    assert execution.failure_category is None


# --- failure classification and schema --------------------------------------


def test_message_classifies_as_budget_exceeded():
    category = derive_failure_category(
        status="FAILED",
        error_message=(
            "Execution budget exceeded: execution token ceiling reached: "
            "2100000 tokens used of 2000000 allowed"
        ),
    )
    assert category == FAILURE_CATEGORY_BUDGET_EXCEEDED


@pytest.mark.parametrize(
    "limits",
    [
        {"max_total_tokens": 0},
        {"max_usd": -1},
        {"max_turns": 0},
        {"unknown_ceiling": 5},
    ],
)
def test_flow_schema_rejects_bad_limits(test_user, limits):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        FlowCreate(
            name="Bad Limits",
            prompt_template="Test",
            agent_config={"limits": limits},
            account_id=test_user.account_id,
        )


def test_flow_schema_accepts_valid_limits(test_user):
    flow = FlowCreate(
        name="Good Limits",
        prompt_template="Test",
        agent_config={
            "limits": {"max_total_tokens": 1000, "max_usd": 2.5, "max_turns": 7}
        },
        account_id=test_user.account_id,
    )
    assert flow.agent_config["limits"]["max_total_tokens"] == 1000


# --- gateway integration ----------------------------------------------------


def _gateway_auth_context(test_user, execution_id):
    import json

    from preloop.services.gateway_execution import GatewayApiKeySnapshot
    from preloop.services.model_gateway_auth import ModelGatewayAuthContext

    return ModelGatewayAuthContext(
        token="synthetic",
        user=test_user,
        api_key=GatewayApiKeySnapshot(
            id=test_user.id,
            account_id=test_user.account_id,
            user_id=test_user.id,
            name="Flow Execution synthetic",
            context_json=json.dumps({"flow_execution_id": str(execution_id)}),
        ),
    )


def test_gateway_endpoint_refuses_over_ceiling_execution(
    db_session: Session, test_user, monkeypatch
):
    from unittest.mock import patch

    from fastapi.testclient import TestClient

    from preloop.api.app import create_app
    from preloop.api.deps import get_budget_enforcer
    from preloop.api.endpoints.openai_gateway import get_model_gateway_auth_context
    from preloop.config import settings
    from preloop.models.crud import crud_ai_model
    from preloop.models.db.session import get_db_session
    from preloop.plugins.base import PluginManager
    from preloop.services.model_runtime_resolver import resolve_ai_model_runtime

    monkeypatch.setenv("PRELOOP_SERVICE_ROLE", "gateway")
    monkeypatch.setattr(settings, "disable_rbac", True)
    monkeypatch.setattr("preloop.plugins.get_plugin_manager", PluginManager)
    monkeypatch.setattr("preloop.plugins.base._plugin_manager", None)

    ai_model = crud_ai_model.create_with_account(
        db_session,
        account_id=test_user.account_id,
        obj_in={
            "name": "Ceiling Gateway Model",
            "provider_name": "openai",
            "model_identifier": "synthetic-ceiling-model",
            "api_key": "unused-synthetic-key",
            "meta_data": {"gateway": {"enabled": True}, "pricing": {}},
        },
    )
    requested_alias = resolve_ai_model_runtime(ai_model).model_gateway_model_alias
    flow = _create_flow(db_session, test_user, limits={"max_total_tokens": 10})
    execution = _create_execution(db_session, flow)
    _log_usage(db_session, test_user, flow, execution, total_tokens=50)
    db_session.commit()

    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: db_session
    app.dependency_overrides[get_model_gateway_auth_context] = lambda: (
        _gateway_auth_context(test_user, execution.id)
    )
    app.dependency_overrides[get_budget_enforcer] = lambda: None

    with (
        patch("preloop.services.openai_gateway.litellm.completion") as provider,
        TestClient(app) as client,
    ):
        response = client.post(
            "/openai/v1/chat/completions",
            json={
                "model": requested_alias,
                "messages": [{"role": "user", "content": "hello"}],
            },
        )

    assert response.status_code == 429, response.text
    body = response.json()
    assert "Execution budget exceeded" in str(body)
    assert body["error"]["preloop_code"] == "execution_budget_exceeded"
    assert response.headers["x-should-retry"] == "false"
    provider.assert_not_called()

    db_session.refresh(execution)
    assert execution.status == "FAILED"
    assert execution.failure_category == FAILURE_CATEGORY_BUDGET_EXCEEDED


@pytest.mark.asyncio
async def test_agent_error_after_a_default_ceiling_keeps_the_limit_outcome(
    db_session: Session, test_user, monkeypatch
):
    """The gateway stops the run at a default ceiling; the agent's later
    checkpoint call gets 409 (execution closed). The final write keeps
    default_limit_reached and the limit message."""
    from unittest.mock import AsyncMock

    from preloop.services.flow_orchestrator import FlowExecutionOrchestrator

    for name in DEFAULT_LIMIT_ENV_VARS.values():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PRELOOP_DEFAULT_MAX_TOTAL_TOKENS", "2000000")
    flow = _create_flow(db_session, test_user)
    execution = _create_execution(db_session, flow)
    _log_usage(db_session, test_user, flow, execution, total_tokens=2_017_380)
    db_session.commit()
    with pytest.raises(ExecutionBudgetExceededError):
        enforce_execution_limits_for_id(db_session, execution_id=execution.id)
    db_session.commit()
    db_session.refresh(execution)
    assert execution.failure_category == FAILURE_CATEGORY_DEFAULT_LIMIT_REACHED
    limit_message = execution.error_message

    orch = FlowExecutionOrchestrator(db_session, str(flow.id), {}, AsyncMock())
    orch.execution_log = execution
    orch._guard_status_write = lambda status, _kwargs: status
    await orch._update_execution_log(
        status="FAILED",
        error_message=(
            "PRELOOP_CHECKPOINT failed HTTPError status=409 "
            "detail=artifact_execution_closed op=capture"
        ),
    )
    db_session.refresh(execution)
    assert execution.failure_category == FAILURE_CATEGORY_DEFAULT_LIMIT_REACHED
    assert execution.error_message == limit_message
    assert "default execution token ceiling reached" in execution.error_message


@pytest.mark.asyncio
async def test_prose_failure_on_a_spent_ceiling_is_categorised_by_the_ceiling(
    db_session: Session, test_user, monkeypatch
):
    """The run stopped on its turn ceiling but the gateway mark did not land;
    the final write carries the agent's last prose. It must still read as
    the ceiling, never ``unknown``."""
    from unittest.mock import AsyncMock

    from preloop.services.flow_orchestrator import FlowExecutionOrchestrator

    for name in DEFAULT_LIMIT_ENV_VARS.values():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PRELOOP_DEFAULT_MAX_TURNS", "2")
    flow = _create_flow(db_session, test_user)
    execution = _create_execution(db_session, flow)
    for _ in range(2):
        _log_usage(db_session, test_user, flow, execution, total_tokens=10)
    db_session.commit()

    orch = FlowExecutionOrchestrator(db_session, str(flow.id), {}, AsyncMock())
    orch.execution_log = execution
    orch._guard_status_write = lambda status, _kwargs: status
    await orch._update_execution_log(
        status="FAILED",
        error_message="Now let me read the core new gateway security module.",
    )
    db_session.refresh(execution)
    assert execution.failure_category == FAILURE_CATEGORY_DEFAULT_LIMIT_REACHED
    assert "turn ceiling reached" in execution.error_message


@pytest.mark.asyncio
async def test_prose_failure_without_a_spent_ceiling_names_controller(
    db_session: Session, test_user, monkeypatch
):
    from unittest.mock import AsyncMock

    from preloop.services.flow_orchestrator import FlowExecutionOrchestrator

    for name in DEFAULT_LIMIT_ENV_VARS.values():
        monkeypatch.delenv(name, raising=False)
    flow = _create_flow(db_session, test_user)
    execution = _create_execution(db_session, flow)
    db_session.commit()
    orch = FlowExecutionOrchestrator(db_session, str(flow.id), {}, AsyncMock())
    orch.execution_log = execution
    orch._guard_status_write = lambda status, _kwargs: status
    await orch._update_execution_log(status="FAILED", error_message="some prose")
    db_session.refresh(execution)
    assert execution.failure_category == "orchestrator_error"


# --- repeated identical upstream failures (#1336) ---------------------------


def _outcome(status_code=500, error_class="upstream_error", fingerprint="fp-a"):
    from preloop.services.flow_execution_limits import GatewayAttemptOutcome

    return GatewayAttemptOutcome(
        status_code=status_code,
        error_class=error_class,
        request_fingerprint=fingerprint,
    )


def test_failure_streak_threshold_defaults_and_ignores_junk():
    from preloop.services.flow_execution_limits import (
        DEFAULT_MAX_CONSECUTIVE_IDENTICAL_FAILURES,
        parse_failure_streak_threshold,
    )

    key = "max_consecutive_identical_upstream_failures"
    assert DEFAULT_MAX_CONSECUTIVE_IDENTICAL_FAILURES == 3
    assert parse_failure_streak_threshold(None) == 3
    assert parse_failure_streak_threshold({}) == 3
    assert parse_failure_streak_threshold({"limits": {key: 5}}) == 5
    assert parse_failure_streak_threshold({"limits": {key: "4"}}) == 4
    # Malformed values fall back to the default; they never disable the breaker.
    for junk in (0, -2, "many", None, True, 2.5, [], 1):
        assert parse_failure_streak_threshold({"limits": {key: junk}}) == 3, junk


def test_failure_streak_trips_after_n_identical_failures():
    from preloop.services.flow_execution_limits import evaluate_failure_streak

    assert evaluate_failure_streak([_outcome()] * 2, threshold=3) is None
    streak = evaluate_failure_streak([_outcome()] * 3, threshold=3)
    assert streak is not None
    assert (streak.error_class, streak.status_code, streak.count) == (
        "upstream_error",
        500,
        3,
    )


def test_terminal_error_class_trips_on_its_first_repeat():
    from preloop.services.flow_execution_limits import evaluate_failure_streak

    terminal = _outcome(status_code=500, error_class="gateway_translation_error")
    assert evaluate_failure_streak([terminal], threshold=3) is None
    streak = evaluate_failure_streak([terminal, terminal], threshold=3)
    assert streak is not None and streak.count == 2


@pytest.mark.parametrize(
    "older",
    [
        _outcome(status_code=502),
        _outcome(error_class="network"),
        _outcome(fingerprint="fp-b"),
        _outcome(status_code=200, error_class=None),
    ],
    ids=["status", "class", "fingerprint", "success"],
)
def test_differing_failure_or_success_resets_the_streak(older):
    from preloop.services.flow_execution_limits import evaluate_failure_streak

    # Newest first: two identical failures, then something different.
    outcomes = [_outcome(), _outcome(), older, _outcome(), _outcome()]
    assert evaluate_failure_streak(outcomes, threshold=3) is None


@pytest.mark.parametrize(
    "error_class",
    ["upstream_rate_limited", "upstream_overloaded", "client_cancelled", None],
)
def test_transient_or_non_upstream_failures_never_trip(error_class):
    from preloop.services.flow_execution_limits import evaluate_failure_streak

    outcomes = [_outcome(status_code=429, error_class=error_class)] * 10
    assert evaluate_failure_streak(outcomes, threshold=3) is None


def test_unfingerprinted_failures_never_trip():
    from preloop.services.flow_execution_limits import evaluate_failure_streak

    assert (
        evaluate_failure_streak([_outcome(fingerprint=None)] * 5, threshold=3) is None
    )


def _log_failure(
    db_session: Session,
    test_user,
    flow,
    execution,
    *,
    status_code=500,
    error_class="upstream_error",
    fingerprint="fp-a",
):
    return crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/openai/v1/chat/completions",
        method="POST",
        status_code=status_code,
        duration=0.1,
        user_id=str(test_user.id),
        account_id=str(test_user.account_id),
        flow_id=str(flow.id),
        flow_execution_id=str(execution.id),
        model_alias="openai/gpt-5",
        provider_name="openai",
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        error_class=error_class,
        meta_data={"request_fingerprint": fingerprint, "error_class": error_class},
    )


def _milestones(db_session: Session, execution):
    from preloop.models.models import FlowExecutionLog

    return (
        db_session.query(FlowExecutionLog)
        .filter(
            FlowExecutionLog.execution_id == execution.id,
            FlowExecutionLog.log_type == "milestone",
        )
        .all()
    )


def test_repeated_identical_failures_fail_the_execution_once(
    db_session: Session, test_user
):
    from preloop.services.flow_execution_limits import (
        RepeatedUpstreamFailureError,
        enforce_failure_streak_for_id,
    )
    from preloop.services.flow_failure_category import (
        FAILURE_CATEGORY_REPEATED_UPSTREAM_FAILURE,
    )

    flow = _create_flow(db_session, test_user)
    execution = _create_execution(db_session, flow)
    for _ in range(2):
        _log_failure(db_session, test_user, flow, execution)
    db_session.flush()
    # Two identical failures are under the default of three.
    enforce_failure_streak_for_id(db_session, execution_id=execution.id)

    _log_failure(db_session, test_user, flow, execution)
    db_session.flush()
    with pytest.raises(RepeatedUpstreamFailureError) as excinfo:
        enforce_failure_streak_for_id(db_session, execution_id=execution.id)
    assert "upstream_error" in str(excinfo.value)
    assert "3" in str(excinfo.value)

    db_session.refresh(execution)
    assert execution.status == "FAILED"
    assert execution.failure_category == FAILURE_CATEGORY_REPEATED_UPSTREAM_FAILURE
    assert "upstream_error" in execution.error_message

    # Still refused on the terminal row, but no second milestone.
    with pytest.raises(RepeatedUpstreamFailureError):
        enforce_failure_streak_for_id(db_session, execution_id=execution.id)
    milestones = _milestones(db_session, execution)
    assert len(milestones) == 1
    meta = milestones[0].metadata_
    assert meta["milestone"] == "repeated_upstream_failure"
    assert meta["error_class"] == "upstream_error"
    assert meta["attempts"] == 3


def test_failure_streak_reads_the_flow_threshold(db_session: Session, test_user):
    from preloop.services.flow_execution_limits import enforce_failure_streak_for_id

    flow = _create_flow(
        db_session,
        test_user,
        limits={"max_consecutive_identical_upstream_failures": 5},
    )
    execution = _create_execution(db_session, flow)
    for _ in range(4):
        _log_failure(db_session, test_user, flow, execution)
    db_session.flush()
    enforce_failure_streak_for_id(db_session, execution_id=execution.id)
    db_session.refresh(execution)
    assert execution.status == "RUNNING"


def test_interleaved_success_keeps_the_execution_running(
    db_session: Session, test_user
):
    from preloop.services.flow_execution_limits import enforce_failure_streak_for_id

    flow = _create_flow(db_session, test_user)
    execution = _create_execution(db_session, flow)
    _log_failure(db_session, test_user, flow, execution)
    _log_failure(db_session, test_user, flow, execution)
    _log_usage(db_session, test_user, flow, execution)
    _log_failure(db_session, test_user, flow, execution)
    _log_failure(db_session, test_user, flow, execution)
    db_session.flush()
    enforce_failure_streak_for_id(db_session, execution_id=execution.id)
    db_session.refresh(execution)
    assert execution.status == "RUNNING"
    assert _milestones(db_session, execution) == []


def test_repeated_upstream_failure_message_classifies():
    from preloop.services.flow_failure_category import (
        FAILURE_CATEGORIES,
        FAILURE_CATEGORY_MAX_LENGTH,
        FAILURE_CATEGORY_REPEATED_UPSTREAM_FAILURE,
    )

    assert FAILURE_CATEGORY_REPEATED_UPSTREAM_FAILURE in FAILURE_CATEGORIES
    assert len(FAILURE_CATEGORY_REPEATED_UPSTREAM_FAILURE) <= (
        FAILURE_CATEGORY_MAX_LENGTH
    )
    message = (
        "OpenAI error: Repeated upstream failure: 3 identical upstream_error "
        "(HTTP 500) failures in a row"
    )
    assert (
        derive_failure_category(status="FAILED", error_message=message)
        == FAILURE_CATEGORY_REPEATED_UPSTREAM_FAILURE
    )


def test_flow_schema_accepts_the_failure_streak_threshold(test_user):
    from preloop.models.schemas.flow import FlowExecutionLimits

    limits = FlowExecutionLimits(max_consecutive_identical_upstream_failures=4)
    assert limits.max_consecutive_identical_upstream_failures == 4
    with pytest.raises(ValueError):
        FlowExecutionLimits(max_consecutive_identical_upstream_failures=1)


@pytest.mark.parametrize(
    ("error_factory", "failed_requests"),
    [
        # upstream_auth is terminal: the breaker trips on its first repeat.
        (
            lambda: __import__("litellm").AuthenticationError(
                message="invalid api key", llm_provider="openai", model="x"
            ),
            2,
        ),
        # A plain upstream 500 trips after the default of three.
        (
            lambda: __import__("litellm").InternalServerError(
                message="boom", llm_provider="openai", model="x"
            ),
            3,
        ),
    ],
    ids=["terminal-auth", "upstream-500"],
)
def test_gateway_stops_calling_upstream_after_repeated_identical_failures(
    db_session: Session, test_user, monkeypatch, error_factory, failed_requests
):
    from unittest.mock import patch

    from fastapi.testclient import TestClient

    from preloop.api.app import create_app
    from preloop.api.deps import get_budget_enforcer
    from preloop.api.endpoints.openai_gateway import get_model_gateway_auth_context
    from preloop.config import settings
    from preloop.models.crud import crud_ai_model
    from preloop.models.db.session import get_db_session
    from preloop.plugins.base import PluginManager
    from preloop.services.flow_failure_category import (
        FAILURE_CATEGORY_REPEATED_UPSTREAM_FAILURE,
    )
    from preloop.services.model_runtime_resolver import resolve_ai_model_runtime

    monkeypatch.setenv("PRELOOP_SERVICE_ROLE", "gateway")
    monkeypatch.setattr(settings, "disable_rbac", True)
    monkeypatch.setattr("preloop.plugins.get_plugin_manager", PluginManager)
    monkeypatch.setattr("preloop.plugins.base._plugin_manager", None)
    monkeypatch.setattr(
        "preloop.services.openai_gateway._sleep_before_upstream_retry",
        lambda *a, **k: None,
    )

    ai_model = crud_ai_model.create_with_account(
        db_session,
        account_id=test_user.account_id,
        obj_in={
            "name": "Failing Gateway Model",
            "provider_name": "openai",
            "model_identifier": "synthetic-failing-model",
            "api_key": "unused-synthetic-key",
            "meta_data": {"gateway": {"enabled": True}, "pricing": {}},
        },
    )
    requested_alias = resolve_ai_model_runtime(ai_model).model_gateway_model_alias
    from preloop.models.crud import crud_api_key
    from preloop.services.model_gateway_auth import ModelGatewayAuthContext

    flow = _create_flow(db_session, test_user)
    execution = _create_execution(db_session, flow)
    # A real runtime key: recorded usage rows reference it.
    runtime_key, _ = crud_api_key.create_runtime_key(
        db_session,
        name="Flow Execution synthetic",
        account_id=test_user.account_id,
        user_id=test_user.id,
        context_data={"flow_execution_id": str(execution.id)},
    )
    db_session.commit()

    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: db_session
    app.dependency_overrides[get_model_gateway_auth_context] = lambda: (
        ModelGatewayAuthContext(token="synthetic", user=test_user, api_key=runtime_key)
    )
    app.dependency_overrides[get_budget_enforcer] = lambda: None

    statuses = []
    calls_after = []
    with (
        patch(
            "preloop.services.openai_gateway.litellm.completion",
            side_effect=lambda **_: (_ for _ in ()).throw(error_factory()),
        ) as provider,
        TestClient(app) as client,
    ):
        for _ in range(6):
            response = client.post(
                "/openai/v1/chat/completions",
                json={
                    "model": requested_alias,
                    "messages": [{"role": "user", "content": "hello"}],
                },
            )
            statuses.append(response.status_code)
            calls_after.append(provider.call_count)

    # The failing requests reached the provider; every later one was refused
    # before any upstream call.
    assert all(code != 424 for code in statuses[:failed_requests]), statuses
    assert all(code == 424 for code in statuses[failed_requests:]), statuses
    assert calls_after[failed_requests - 1] > 0
    assert len(set(calls_after[failed_requests - 1 :])) == 1, calls_after
    assert response.json()["error"]["code"] == "repeated_upstream_failure"
    db_session.refresh(execution)
    assert execution.status == "FAILED"
    assert execution.failure_category == (
        "model_auth"
        if failed_requests == 2
        else FAILURE_CATEGORY_REPEATED_UPSTREAM_FAILURE
    )
    assert len(_milestones(db_session, execution)) == 1


def test_fail_if_active_moves_a_running_execution_exactly_once(
    db_session: Session, test_user
):
    """The conditional update is what makes the breaker's milestone single."""
    flow = _create_flow(db_session, test_user)
    execution = _create_execution(db_session, flow)
    kwargs = dict(
        execution_id=execution.id,
        error_message="Repeated upstream failure: synthetic",
        failure_category="repeated_upstream_failure",
    )
    assert crud_flow_execution.fail_if_active(db_session, **kwargs) is True
    assert crud_flow_execution.fail_if_active(db_session, **kwargs) is False
    db_session.refresh(execution)
    assert execution.status == "FAILED"


def test_token_stop_message_shows_the_cached_split():
    """Cached input counts toward the token ceiling and the message says so."""
    limits = ExecutionLimits(max_total_tokens=1000)
    usage = ExecutionUsage(
        total_tokens=1200, cost_usd=None, turns=3, cache_read_tokens=900
    )
    violation = evaluate_execution_limits(limits, usage)
    assert violation is not None
    assert "1200 tokens used of 1000 allowed" in violation.message
    assert "900 cached input, 300 uncached" in violation.message


def test_token_stop_message_without_cache_reads_has_no_split():
    limits = ExecutionLimits(max_total_tokens=1000)
    violation = evaluate_execution_limits(limits, ExecutionUsage(total_tokens=1000))
    assert violation is not None
    assert "cached" not in violation.message
