"""max_usd for subscription-covered and unpriced runs.

A subscription login records $0 per request and keeps the catalog price of
the same tokens as ``meta_data.api_equivalent_cost``. These pin that the USD
ceiling compares that estimate (and says so), and that a flow whose model
cannot be priced is warned that ``max_usd`` will not act.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy.orm import Session

from preloop.models.crud import crud_api_usage, crud_flow, crud_flow_execution
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.services import flow_config_warnings as warnings_module
from preloop.services.flow_execution_limits import (
    ExecutionBudgetExceededError,
    ExecutionLimits,
    ExecutionUsage,
    enforce_execution_limits_for_id,
    evaluate_execution_limits,
    get_execution_usage,
)


def _flow(db_session: Session, test_user, limits):
    return crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name="Subscription Flow",
            prompt_template="Test",
            trigger_event_source="github",
            trigger_event_types=["test"],
            agent_type="codex",
            agent_config={"limits": limits},
            allowed_mcp_servers=[],
            allowed_mcp_tools=[],
            account_id=test_user.account_id,
        ),
        account_id=test_user.account_id,
    )


def _subscription_row(db_session, test_user, flow, execution, equivalent):
    meta = {"billing_path": "subscription"}
    if equivalent is not None:
        meta["api_equivalent_cost"] = equivalent
    crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/openai/v1/responses",
        method="POST",
        status_code=200,
        duration=0.2,
        user_id=str(test_user.id),
        account_id=str(test_user.account_id),
        flow_id=str(flow.id),
        flow_execution_id=str(execution.id),
        model_alias="openai/gpt-5",
        provider_name="openai",
        prompt_tokens=1000,
        completion_tokens=100,
        total_tokens=1100,
        estimated_cost=0.0,
        cost_source="subscription",
        meta_data=meta,
    )


def test_subscription_estimate_reaches_the_usd_ceiling(db_session: Session, test_user):
    flow = _flow(db_session, test_user, {"max_usd": 1.0})
    execution = crud_flow_execution.create(
        db_session, FlowExecutionCreate(flow_id=flow.id, status="RUNNING")
    )
    _subscription_row(db_session, test_user, flow, execution, 0.75)
    _subscription_row(db_session, test_user, flow, execution, 0.5)
    _subscription_row(db_session, test_user, flow, execution, None)
    db_session.commit()

    usage = get_execution_usage(db_session, execution.id)
    assert usage.cost_usd == 0.0
    assert usage.api_equivalent_cost_usd == pytest.approx(1.25)
    assert usage.subscription_requests == 3
    assert usage.subscription_unestimated_requests == 1

    with pytest.raises(ExecutionBudgetExceededError) as raised:
        enforce_execution_limits_for_id(db_session, execution_id=execution.id)
    assert "$1.25 spent of $1.00 allowed" in raised.value.message
    assert "API-equivalent estimate" in raised.value.message


def test_subscription_estimate_under_the_ceiling_is_allowed():
    limits = ExecutionLimits(max_usd=2.0)
    usage = ExecutionUsage(10, 0.0, 1, api_equivalent_cost_usd=1.5)
    assert evaluate_execution_limits(limits, usage) is None


def test_estimate_and_recorded_spend_add_up():
    limits = ExecutionLimits(max_usd=2.0)
    usage = ExecutionUsage(10, 1.0, 2, api_equivalent_cost_usd=1.0)
    violation = evaluate_execution_limits(limits, usage)
    assert violation is not None and violation.observed == pytest.approx(2.0)


def _model(**overrides):
    values = {
        "id": "00000000-0000-0000-0000-000000000001",
        "name": "Example Model",
        "account_id": None,
        "is_principal_bound_oauth": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _warnings(model, *, price, limits=None):
    flow = SimpleNamespace(
        agent_config={"limits": limits if limits is not None else {"max_usd": 5}},
        ai_model_id=model.id,
    )
    with (
        patch.object(
            warnings_module.crud_ai_model,
            "get_by_ids",
            return_value={str(model.id): model},
        ),
        patch(
            "preloop.services.model_pricing.estimate_ai_model_usage_cost",
            return_value=price,
        ),
    ):
        return warnings_module._max_usd_pricing_warnings(None, flow, account_id=None)


def test_unpriced_model_warns_that_max_usd_cannot_act():
    found = _warnings(_model(), price=None)
    assert [item["code"] for item in found] == ["max_usd_unpriced_model"]
    assert "cannot stop" in found[0]["message"]


def test_subscription_model_warns_that_max_usd_uses_an_estimate():
    found = _warnings(_model(is_principal_bound_oauth=True), price=0.01)
    assert [item["code"] for item in found] == ["max_usd_subscription_estimate"]


def test_priced_api_key_model_or_no_max_usd_gives_no_warning():
    assert _warnings(_model(), price=0.01) == []
    assert _warnings(_model(), price=None, limits={"max_turns": 5}) == []


def test_global_model_uses_the_accounts_pricing_override():
    """An account override on a global model counts as a price."""
    model = _model()
    flow = SimpleNamespace(
        agent_config={"limits": {"max_usd": 5}}, ai_model_id=model.id
    )
    override = {"input_per_million": 1.0}
    with (
        patch.object(
            warnings_module.crud_ai_model,
            "get_by_ids",
            return_value={str(model.id): model},
        ),
        patch(
            "preloop.services.pricing_overrides.resolve_pricing_override",
            return_value=override,
        ) as resolve,
        patch(
            "preloop.services.model_pricing.estimate_ai_model_usage_cost",
            side_effect=lambda *a, pricing_override=None, **k: (
                0.01 if pricing_override else None
            ),
        ),
    ):
        found = warnings_module._max_usd_pricing_warnings(
            None, flow, account_id="acct-1"
        )
    assert found == []
    assert resolve.call_args.kwargs["account_id"] == "acct-1"
