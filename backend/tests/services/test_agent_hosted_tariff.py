"""Agent admission and accounting with inert model and permission metadata."""

from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from preloop.models import models
from preloop.models.crud import agent_reservation, agent_settings, flow_conversation
from preloop.services import builtin_conversation as agent
from preloop.services import model_gateway_budget_enforcer as budget
from preloop.services.gateway_execution import GatewayModelSnapshot
from preloop.services.model_gateway_denials import BudgetDenialError

CHEAP = {"price_per_1k": 0.000001}
#: An empty body: the template allowance plus the model's own output limit.
MAXIMUM = Decimal("0.0317200002")
#: The same request when its body does not bound its input.
WHOLE_WINDOW = Decimal("0.0419600002")


@pytest.fixture
def model() -> models.AIModel:
    """A fixed text adapter with no generic price or account override."""
    return models.AIModel(
        id=uuid4(),
        name="Example",
        account_id=None,
        provider_name="example",
        model_identifier="sample",
        api_endpoint="https://example.com/v1/",
        endpoint_type="direct",
        is_default=True,
        model_parameters={"context_window": 4096, "max_output_tokens": 1024},
        meta_data={
            "gateway": {"enabled": True},
            "provider_runtime": {"ambient_credentials": True},
            "hosted_metering": {
                "text_context_bound_verified": True,
                "fixed_provider": "example",
                "fixed_api_base": "https://example.com/v1",
                "fixed_model_identifier": "sample",
                "max_input_tokens": 8192,
                "max_output_tokens": 2048,
                "input_usd_per_million": "2.50000000001",
                "output_usd_per_million": "10",
                "request_usd": "0.00100000001",
            },
        },
    )


def test_tariff_only_default_and_scope(model: models.AIModel) -> None:
    """A visible system default still needs permission and an unshadowed alias."""
    user = models.User(id=uuid4(), account_id=uuid4())
    db = Mock()
    with (
        patch(
            "preloop.services.built_in_models.built_in_models_enabled",
            return_value=True,
        ),
        patch.object(agent, "user_holds_permission", return_value=False) as allowed,
        patch.object(agent, "filter_viewable", side_effect=lambda *args: args[-1]),
        patch.object(agent.crud_ai_model, "get_selectable_for_account") as selectable,
        patch(
            "preloop.services.pricing_overrides.resolve_pricing_override",
            return_value=None,
        ) as override,
    ):
        assert agent.default_model(db, user) == (None, "inaccessible")
        selectable.assert_not_called()
        allowed.return_value = True
        selectable.return_value = [model]
        with patch(
            "preloop.services.hosted_spend_guard.hosted_model_selectable",
            return_value=False,
        ):
            assert agent.default_model(db, user) == (None, "unpriced")
        assert agent.default_model(db, user) == (model, "ready")
        override.assert_not_called()
        assert all(
            c.kwargs["account_id"] == user.account_id for c in selectable.call_args_list
        )
        shadow = models.AIModel(
            account_id=user.account_id,
            provider_name=model.provider_name,
            model_identifier=model.model_identifier,
            meta_data={"gateway": {"enabled": True}},
        )
        selectable.return_value = [model, shadow]
        assert agent.default_model(db, user) == (None, "incompatible")
        selectable.return_value = [model]
        model.meta_data["hosted_metering"]["fixed_provider"] = "different"
        override.return_value = CHEAP
        assert agent.default_model(db, user) == (None, "unpriced")


def test_exact_verified_maximum(model: models.AIModel) -> None:
    """Round each USD rate up first, then the total, using the request's bounds."""
    assert budget.maximum_agent_cost(model, {}) == MAXIMUM
    model.meta_data["pricing"] = CHEAP
    model.model_parameters = {}
    snapshot = GatewayModelSnapshot.from_model(model)
    with patch("preloop.services.model_context_limits.catalog_limits") as catalog:
        limited = budget.maximum_agent_cost(snapshot, {"max_tokens": 7}, CHEAP)
        # 17 bytes of JSON with the template allowance, and 7 output tokens.
        assert limited == Decimal("0.0113525002")
        unknown = budget.maximum_agent_cost(snapshot, {"stored": "id"}, CHEAP)
        assert unknown == WHOLE_WINDOW
        catalog.assert_not_called()
    model.meta_data["hosted_metering"].update(
        input_usd_per_million=0, output_usd_per_million=0
    )
    assert budget.maximum_agent_cost(model, {}) == Decimal("0.0010000001")


@pytest.mark.parametrize(
    ("key", "invalid"),
    [
        ("text_context_bound_verified", 1),
        ("fixed_provider", "other"),
        ("fixed_api_base", "https://example.com/v2"),
        ("fixed_model_identifier", "other"),
        ("max_input_tokens", False),
        ("max_input_tokens", 0),
        ("max_input_tokens", "8192"),
        ("max_output_tokens", True),
        ("max_output_tokens", -1),
        ("max_output_tokens", 1.5),
        ("input_usd_per_million", -1),
        ("input_usd_per_million", "NaN"),
        ("output_usd_per_million", "Infinity"),
        ("request_usd", None),
        ("request_usd", False),
        ("request_usd", "-0.01"),
        ("request_usd", "Infinity"),
        ("request_usd", "unknown"),
    ],
)
def test_invalid_tariff_never_falls_back(
    model: models.AIModel, key: str, invalid: Any
) -> None:
    """Neither a configured price nor an override repairs a broken contract."""
    model.meta_data["pricing"] = CHEAP
    model.meta_data["hosted_metering"][key] = invalid
    with pytest.raises(ValueError):
        budget.maximum_agent_cost(model, {}, CHEAP)


@pytest.mark.parametrize("identifier", ["", "auto", "example/Router"])
def test_fixed_route_required(model: models.AIModel, identifier: str) -> None:
    """Even matching values must name a single route."""
    model.model_identifier = identifier
    model.meta_data["hosted_metering"]["fixed_model_identifier"] = identifier
    with pytest.raises(ValueError):
        budget.maximum_agent_cost(model, {}, CHEAP)


@pytest.mark.parametrize("endpoint", ["", " ", "https://", "relative/path"])
def test_invalid_endpoint(model: models.AIModel, endpoint: str) -> None:
    """A matching string alone cannot establish a fixed endpoint."""
    model.api_endpoint = endpoint
    model.meta_data["hosted_metering"]["fixed_api_base"] = endpoint
    with pytest.raises(ValueError):
        budget.maximum_agent_cost(model, {}, CHEAP)


@pytest.mark.parametrize(
    "payload",
    [
        {"max_tokens": True},
        {"max_completion_tokens": 0},
        {"best_of": 2},
        {"n": 2},
        {"n": True},
        {"audio": {"format": "wav"}},
        {"service_tier": "priority"},
        {"tools": [{"type": "web_search"}]},
    ],
)
def test_unsupported_request(model: models.AIModel, payload: dict[str, Any]) -> None:
    """Only one bounded text generation is covered."""
    with pytest.raises(ValueError):
        budget.maximum_agent_cost(model, payload, CHEAP)


def test_account_metadata_cannot_supply_a_tariff(model: models.AIModel) -> None:
    """Own models still use ordinary prices and cache-aware upper bounds."""
    model.account_id = uuid4()
    with pytest.raises(ValueError):
        budget.maximum_agent_cost(model, {})
    model.meta_data["pricing"] = {"price_per_1k": 0.01}
    assert budget.maximum_agent_cost(model, {}) == Decimal("0.0512")
    override = {"price_per_1k": 0.01, "cache_read_input_price_per_1k": 0.02}
    assert budget.maximum_agent_cost(model, {}, override) == Decimal("0.09216")


@pytest.fixture
def row() -> models.FlowConversation:
    """Unpersisted owner and execution references for the admission checks."""
    return models.FlowConversation(
        id=uuid4(),
        account_id=uuid4(),
        owner_user_id=uuid4(),
        flow_id=uuid4(),
        execution_id=uuid4(),
        state="working",
    )


def test_owner_reservation_and_daily_refusal(
    model: models.AIModel, row: models.FlowConversation
) -> None:
    """Check execution, owner, attempt and model before reserving the full price."""
    db = Mock()
    attempt = uuid4()
    metadata = {
        "builtin_agent": True,
        "flow_execution_id": str(row.execution_id),
        "flow_id": str(row.flow_id),
        "runtime_attempt_id": str(attempt),
        "conversation_id": str(row.id),
        "conversation_owner_user_id": str(row.owner_user_id),
        "ai_model_id": str(model.id),
    }
    auth = Mock(
        account_id=row.account_id,
        user=SimpleNamespace(id=row.owner_user_id, account_id=row.account_id),
        api_key=SimpleNamespace(context_data=metadata),
    )
    with (
        patch.object(agent_settings, "by_execution", return_value=row) as lookup,
        patch.object(agent, "live_owner") as owner,
        patch.object(
            budget.ModelGatewayBudgetService,
            "_pricing_override_for_request",
            return_value=CHEAP,
        ) as override,
        patch.object(agent_reservation, "reserve", return_value=uuid4()) as reserve,
        patch.object(flow_conversation, "count_turn", return_value=True) as count,
    ):
        assert budget.reserve_agent_request(db, auth, model, {}) == reserve.return_value
        lookup.assert_called_once_with(db, row.account_id, row.execution_id)
        owner.assert_called_once_with(db, row, attempt_id=attempt)
        reserve.assert_called_once_with(db, row, MAXIMUM, extend=None)
        override.assert_not_called()
        # Each request counts against the turn before any money is reserved.
        count.assert_called_once_with(db, row.id, row.turns, "model_requests", limit=12)
        count.return_value = False
        with pytest.raises(BudgetDenialError, match="limit of model requests"):
            budget.reserve_agent_request(db, auth, model, {})
        assert reserve.call_count == 1
        count.return_value = True
        reserve.side_effect = ValueError("daily limit")
        with pytest.raises(BudgetDenialError, match="daily limit"):
            budget.reserve_agent_request(db, auth, model, {})
        for key in ("ai_model_id", "conversation_owner_user_id", "flow_id"):
            with (
                patch.dict(metadata, {key: str(uuid4())}),
                pytest.raises(BudgetDenialError),
            ):
                budget.reserve_agent_request(db, auth, model, {})
        owner.side_effect = HTTPException(403, "The runtime attempt changed.")
        with pytest.raises(BudgetDenialError, match="authorized"):
            budget.reserve_agent_request(db, auth, model, {})
        assert reserve.call_count == 2


@pytest.fixture
def gateway() -> Any:
    """Only bookkeeping runs. The dummy backend must never be reached."""
    from preloop.services.openai_gateway import OpenAIGatewayService

    backend = Mock()
    backend.completion.side_effect = AssertionError("Unexpected dispatch")
    service = OpenAIGatewayService(
        Mock(), Mock(account_id=uuid4()), upstream_backend=backend
    )
    service._begin_request_accounting()
    service._agent_reservation = uuid4()
    service._agent_bound = (8192, 2048)
    return service


def prepare_attempt(gateway: Any, model: models.AIModel, meter: Mock) -> None:
    """Stop at a synthetic metering boundary without credentials or provider I/O."""
    with (
        patch("preloop.plugins.get_plugin_manager") as manager,
        patch.object(gateway, "_build_completion_kwargs", return_value={}),
        patch.object(gateway, "_optimize_request_context", return_value=([], {})),
        patch.object(gateway, "_check_context_window"),
    ):
        manager.return_value.get_service.return_value = meter
        gateway._call_litellm(
            model,
            messages=[],
            payload={},
            provider="openai",
            stream=True,
            retry_transient=False,
        )
        gateway.upstream_backend.completion.assert_not_called()


@pytest.mark.parametrize("estimate", [None, 0.000001])
def test_hosted_settlement_uses_confirmed_usd_only(
    gateway: Any, model: models.AIModel, estimate: float | None
) -> None:
    """A missing or discounted estimate has no authority over the daily hold."""
    meter = Mock()
    hosted_id = uuid4()
    meter.prepare.return_value.identifier = hosted_id
    prepare_attempt(gateway, model, meter)
    gateway._agent_dispatched = True
    payer = uuid4()
    actual = Decimal("0.0012400002")
    with (
        patch(
            "preloop.plugins.account_hooks.billing_account_id", return_value=payer
        ) as resolve,
        patch.object(agent_reservation, "settle") as settle,
    ):
        gateway.db.scalar.return_value = actual
        gateway._end_agent_hold(measured=estimate)
        resolve.assert_called_once_with(gateway.db, gateway.auth_context.account_id)
        query = gateway.db.scalar.call_args.args[0]
        assert set(query.compile().params.values()) == {hosted_id, payer, "settled"}
        settle.assert_called_once_with(gateway.db, gateway._agent_reservation, actual)


def test_uncertain_attempt_ends_at_its_own_bound(
    gateway: Any, model: models.AIModel
) -> None:
    """A sent attempt without a measurement is charged its bound, then retried."""
    meter = Mock()
    meter.prepare.return_value.identifier = uuid4()
    first = gateway._agent_reservation
    prepare_attempt(gateway, model, meter)
    with (
        patch.object(agent_reservation, "settle") as settle,
        patch.object(budget, "reserve_agent_request", return_value=uuid4()) as reserve,
    ):
        gateway.db.scalar.return_value = None
        gateway._agent_dispatched = True
        gateway._end_agent_hold()
        settle.assert_called_once_with(gateway.db, first, Decimal(0), unknown=True)
        settle.reset_mock()
        meter.prepare.return_value.identifier = uuid4()
        prepare_attempt(gateway, model, meter)
        reserve.assert_called_once()
        assert reserve.call_args.args[3]["max_tokens"] == 2048
        assert first != gateway._agent_reservation == reserve.return_value
        actual = Decimal("0.005")
        gateway.db.scalar.return_value = actual
        gateway._agent_dispatched = True
        gateway._end_agent_hold(measured=0.0)
        settle.assert_called_once_with(gateway.db, reserve.return_value, actual)
        gateway._end_agent_hold(measured=0.0)
        settle.assert_called_once()
        reserve.side_effect = budget.budget_denial_error("openai", None, "daily limit")
        with pytest.raises(BudgetDenialError):
            prepare_attempt(gateway, model, meter)
        assert meter.prepare.call_count == 2


def test_plan_and_invalid_meter_refusal(gateway: Any, model: models.AIModel) -> None:
    """Keep the plan refusal and refuse a charge that cannot be identified."""
    from preloop.services.model_gateway_errors import ModelGatewayAPIError

    meter = Mock()
    meter.prepare.side_effect = ModelGatewayAPIError(
        provider="openai", status_code=402, message="Plan limit"
    )
    with pytest.raises(ModelGatewayAPIError) as error:
        prepare_attempt(gateway, model, meter)
    assert error.value.status_code == 402
    meter.prepare.side_effect = None
    meter.prepare.return_value = SimpleNamespace(identifier="invalid")
    with pytest.raises(ModelGatewayAPIError):
        prepare_attempt(gateway, model, meter)
    gateway.upstream_backend.completion.assert_not_called()
    with patch.object(agent_reservation, "settle") as settle:
        gateway._end_agent_hold()
        # Nothing was sent, so nothing is charged.
        settle.assert_called_once_with(
            gateway.db, gateway._agent_reservation, Decimal(0)
        )


def test_declined_metering_keeps_the_daily_hold(
    gateway: Any, model: models.AIModel
) -> None:
    """An account the meter does not cover is still bounded by its daily hold."""
    gateway._bind_agent_hosted_call(model, None)
    assert gateway._agent_hosted_id is None and gateway._agent_hold_open()
    with patch.object(agent_reservation, "settle") as settle:
        gateway._agent_dispatched = True
        gateway._end_agent_hold(measured=0.0045)
        settle.assert_called_once_with(
            gateway.db, gateway._agent_reservation, Decimal("0.0045")
        )


def test_ordinary_agent_estimate(gateway: Any, model: models.AIModel) -> None:
    """An account model retains the existing measured usage path."""
    model.account_id = gateway.auth_context.account_id
    with patch.object(agent_reservation, "settle") as settle:
        gateway._agent_dispatched = True
        gateway._end_agent_hold(measured=0.125)
        settle.assert_called_once_with(
            gateway.db, gateway._agent_reservation, Decimal("0.125")
        )
        gateway.db.scalar.assert_not_called()


def test_daily_limit_includes_outstanding_holds(
    model: models.AIModel, row: models.FlowConversation
) -> None:
    """One unit over the remaining daily limit must refuse before any write."""
    db = Mock()
    policy = models.AgentSettings(daily_usd=Decimal("0.05"))
    over = Decimal("0.0182799999")
    for spent, held, refusal in (
        (over, None, agent_reservation.AgentDayFullError),
        (Decimal("0.01"), over - Decimal("0.01"), agent_reservation.AgentDayHeldError),
    ):
        db.scalar.side_effect = [row.owner_user_id, policy, row.id]
        db.execute.return_value.one.return_value = (spent, held)
        with pytest.raises(refusal, match="daily"):
            agent_reservation.reserve(
                db, row, budget.maximum_agent_cost(model, {}, CHEAP)
            )
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_plan_preflight_precedes_daily_hold(
    gateway: Any, model: models.AIModel
) -> None:
    """No personal reservation may be opened through a plan refusal."""
    gateway._begin_request_accounting()
    denial = SimpleNamespace(
        hard_limit_exceeded=True, enforcement_reason="plan_limit", model_denial=None
    )
    with (
        patch.object(gateway, "_check_context_failure"),
        patch.object(gateway, "_check_per_execution_limits"),
        patch.object(
            budget.ModelGatewayBudgetService, "preflight_check", return_value=denial
        ),
        patch.object(budget, "reserve_agent_request") as reserve,
    ):
        assert gateway._check_budget(model, {}) is denial
        reserve.assert_not_called()


def test_no_override_can_create_a_system_price(model: models.AIModel) -> None:
    """A missing operator price cannot be supplied by an account alias."""
    del model.meta_data["hosted_metering"]
    with pytest.raises(ValueError):
        budget.maximum_agent_cost(model, {}, CHEAP)
    model.meta_data["pricing"] = {"price_per_1k": 0.01}
    assert budget.maximum_agent_cost(model, {}, CHEAP) == Decimal("0.0512")
    model.meta_data["hosted"] = True
    with pytest.raises(ValueError):
        budget.maximum_agent_cost(model, {}, CHEAP)


def test_native_attempt_pins_settlement(gateway: Any, model: models.AIModel) -> None:
    """The native response path pins the charge before the upstream operation."""
    with (
        patch("preloop.plugins.get_plugin_manager") as manager,
        patch.object(
            gateway,
            "_prepare_openai_responses_passthrough",
            return_value=("https://example.com/v1/responses", {}, {}),
        ),
        patch(
            "preloop.services.openai_gateway._openai_passthrough_http_client"
        ) as upstream,
    ):
        call = manager.return_value.get_service.return_value.prepare_native.return_value
        call.identifier = uuid4()
        call.invoke.return_value = {}
        assert gateway._create_openai_responses_passthrough(model, {}) == {}
        upstream.assert_not_called()
        assert gateway._agent_hosted_id == call.identifier
        gateway._begin_request_accounting()
        assert gateway._agent_hosted_id is gateway._agent_reservation is None
