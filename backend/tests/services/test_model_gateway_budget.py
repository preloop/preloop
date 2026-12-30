"""Tests for model gateway budget enforcement."""

import math
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from sqlalchemy.orm import Session

from preloop.models import models

from preloop.models.crud import (
    crud_account,
    crud_ai_model,
    crud_api_key,
    crud_api_usage,
)
from preloop.models.crud.plan import plan as crud_plan
from preloop.models.crud.plan import subscription as crud_subscription
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_budget import (
    ModelGatewayBudgetService,
    _chars_per_token,
)
from preloop.services.model_gateway_denials import BudgetDenialError
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.subject_governance import (
    SUBJECT_TYPE_API_KEYS,
    set_subject_governance,
)


@pytest.fixture(autouse=True)
def hosted_billing_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Existing cap tests describe hosted Cloud behavior explicitly."""
    monkeypatch.setenv("PRELOOP_HOSTED", "true")


def test_enforce_or_raise_reports_trial_hosted_model_limit(db_session, test_user):
    """Trial hosted-model hard caps should return the specific BYOK guidance."""
    now = datetime.now(timezone.utc)
    crud_plan.create(
        db_session,
        obj_in={
            "id": "teams",
            "name": "Teams",
            "price_monthly": 0.0,
            "price_annually": 0.0,
            "is_active": True,
            "features": {},
            "is_custom": False,
        },
    )
    crud_subscription.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "plan_id": "teams",
            "status": "trialing",
            "current_period_start": now - timedelta(days=1),
            "current_period_end": now + timedelta(days=13),
        },
    )
    ai_model = crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": "Hosted Gateway Model",
            "provider_name": "openai",
            "model_identifier": "gpt-5",
            "meta_data": {
                "hosted": True,
                "pricing": {"price_per_1k": 100.0},
            },
        },
        account_id=test_user.account_id,
    )
    service = ModelGatewayBudgetService(
        db_session,
        ModelGatewayAuthContext(token="trial-token", user=test_user),
    )

    with pytest.raises(BudgetDenialError) as exc_info:
        service.enforce_or_raise(ai_model, {"model": "openai/gpt-5", "input": "Hi"})

    assert exc_info.value.status_code == 429
    assert exc_info.value.response_headers()["x-should-retry"] == "false"
    assert exc_info.value.message == (
        "Preloop trial limit for hosted model reached. Please configure your own "
        "OpenAI/Anthropic API key."
    )


def test_budget_preflight_uses_account_model_price_override(
    db_session, test_user, monkeypatch
):
    """Account-scoped pricing overrides should drive preflight cost estimates."""
    ai_model = crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": "Negotiated GPT",
            "provider_name": "openai",
            "model_identifier": "gpt-4o",
            "meta_data": {"gateway": {"model_alias": "openai/gpt-4o"}},
        },
        account_id=test_user.account_id,
    )
    service = ModelGatewayBudgetService(
        db_session,
        ModelGatewayAuthContext(token="override-token", user=test_user),
    )
    monkeypatch.setattr(
        service,
        "_pricing_override_for_request",
        lambda *_args, **_kwargs: {
            "currency": "USD",
            "input_price_per_1k": 1.0,
            "output_price_per_1k": 2.0,
        },
    )

    result = service.preflight_check(
        ai_model,
        {"model": "openai/gpt-4o", "input": "hello", "max_tokens": 1000},
    )

    assert result.pricing_available is True
    assert result.estimated_request_cost_usd == 2.002


def _hosted_model(db_session, test_user):
    return crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": "Hosted Gateway Model",
            "provider_name": "openai",
            "model_identifier": "gpt-5",
            "meta_data": {
                "hosted": True,
                "pricing": {"price_per_1k": 100.0},
            },
        },
        account_id=test_user.account_id,
    )


def test_free_account_hosted_model_is_capped(db_session, test_user):
    """No-subscription (card-free) accounts hit the free hosted cap.

    Regression for the open faucet: before T23, only ``trialing``
    subscriptions were capped, so free accounts spent unmetered.
    """
    ai_model = _hosted_model(db_session, test_user)
    service = ModelGatewayBudgetService(
        db_session,
        ModelGatewayAuthContext(token="free-token", user=test_user),
    )

    with pytest.raises(BudgetDenialError) as exc_info:
        service.enforce_or_raise(ai_model, {"model": "openai/gpt-5", "input": "Hi"})

    assert exc_info.value.status_code == 429
    assert "free-tier limit" in exc_info.value.message


def test_free_account_non_hosted_model_not_capped(db_session, test_user):
    """The free cap only applies to built-in hosted models (BYOK is free)."""
    ai_model = crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": "BYOK Model",
            "provider_name": "openai",
            "model_identifier": "gpt-5",
            "meta_data": {"pricing": {"price_per_1k": 100.0}},
        },
        account_id=test_user.account_id,
    )
    service = ModelGatewayBudgetService(
        db_session,
        ModelGatewayAuthContext(token="free-token", user=test_user),
    )

    result = service.enforce_or_raise(
        ai_model, {"model": "openai/gpt-5", "input": "Hi"}
    )
    assert result.hard_limit_exceeded is False


def test_free_cap_skipped_when_enforcement_disabled(db_session, test_user, monkeypatch):
    """Self-hosted EE (paywall off) keeps hosted models uncapped."""
    from preloop.config import settings

    monkeypatch.setattr(settings, "billing_enforce_entitlements", False)
    ai_model = _hosted_model(db_session, test_user)
    service = ModelGatewayBudgetService(
        db_session,
        ModelGatewayAuthContext(token="free-token", user=test_user),
    )

    result = service.enforce_or_raise(
        ai_model, {"model": "openai/gpt-5", "input": "Hi"}
    )
    assert result.hard_limit_exceeded is False


def test_active_subscription_not_hit_by_free_cap(db_session, test_user):
    """Paying accounts never enter the free-cap branch."""
    now = datetime.now(timezone.utc)
    crud_plan.create(
        db_session,
        obj_in={
            "id": "teams",
            "name": "Teams",
            "price_monthly": 0.0,
            "price_annually": 0.0,
            "is_active": True,
            "features": {},
            "is_custom": False,
        },
    )
    crud_subscription.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "plan_id": "teams",
            "status": "active",
            "current_period_start": now - timedelta(days=1),
            "current_period_end": now + timedelta(days=29),
        },
    )
    ai_model = _hosted_model(db_session, test_user)
    service = ModelGatewayBudgetService(
        db_session,
        ModelGatewayAuthContext(token="paid-token", user=test_user),
    )

    result = service.enforce_or_raise(
        ai_model, {"model": "openai/gpt-5", "input": "Hi"}
    )
    assert result.hard_limit_exceeded is False
    assert result.enforcement_reason is None


def test_free_cap_spend_includes_expensive_hosted_model_behind_cheap_traffic(
    db_session, test_user
):
    """Hosted spend must survive high-volume cheap BYOK traffic.

    Regression: the cap summed only the top-N models *by request count*, so
    thousands of cheap BYOK calls pushed a low-volume, high-cost hosted model
    past the row cutoff. Its spend was never summed and the account counted as
    $0 against the hosted hard cap — silent non-enforcement of the paywall.
    """
    hosted_model = _hosted_model(db_session, test_user)
    for index in range(25):
        cheap_model = crud_ai_model.create_with_account(
            db=db_session,
            obj_in={
                "name": f"Cheap BYOK Model {index}",
                "provider_name": "anthropic",
                "model_identifier": f"claude-haiku-{index}",
                "meta_data": {"pricing": {"price_per_1k": 0.001}},
            },
            account_id=test_user.account_id,
        )
        for _ in range(5):
            crud_api_usage.log_gateway_request(
                db_session,
                endpoint="/anthropic/v1/messages",
                method="POST",
                status_code=200,
                duration=0.1,
                user_id=str(test_user.id),
                account_id=str(test_user.account_id),
                ai_model_id=str(cheap_model.id),
                model_alias=f"anthropic/claude-haiku-{index}",
                provider_name="anthropic",
                prompt_tokens=10,
                completion_tokens=5,
                total_tokens=15,
                estimated_cost=0.001,
            )

    # Two expensive hosted calls: lowest request count, highest spend.
    for _ in range(2):
        crud_api_usage.log_gateway_request(
            db_session,
            endpoint="/openai/v1/responses",
            method="POST",
            status_code=200,
            duration=0.1,
            user_id=str(test_user.id),
            account_id=str(test_user.account_id),
            ai_model_id=str(hosted_model.id),
            model_alias="openai/gpt-5",
            provider_name="openai",
            prompt_tokens=1000,
            completion_tokens=1000,
            total_tokens=2000,
            estimated_cost=5.0,
        )

    service = ModelGatewayBudgetService(
        db_session,
        ModelGatewayAuthContext(token="free-token", user=test_user),
    )
    now = datetime.now(timezone.utc)
    spend = service._get_trial_hosted_model_spend(
        account_id=str(test_user.account_id),
        start=now - timedelta(days=1),
        end=now + timedelta(days=1),
    )

    assert spend == pytest.approx(10.0)


def _governed_model(db_session, test_user, **overrides):
    """Create a gateway-enabled model whose canonical alias is prefixed."""
    obj_in = {
        "name": "Governed Opus",
        "provider_name": "anthropic",
        "model_identifier": "claude-opus-4-1",
        "meta_data": {
            "gateway": {"enabled": True},
            "pricing": {"input_price_per_1k": 0.01, "output_price_per_1k": 0.02},
        },
    }
    obj_in.update(overrides)
    return crud_ai_model.create_with_account(
        db=db_session,
        obj_in=obj_in,
        account_id=test_user.account_id,
    )


def _key_scoped_allowlist(db_session, test_user, allowed_models):
    """Attach a per-API-key allowed_models policy and return the key."""
    api_key, _ = crud_api_key.create_runtime_key(
        db_session,
        name="Governed Runtime Token",
        account_id=test_user.account_id,
        user_id=test_user.id,
        context_data={},
    )
    account = crud_account.get(db_session, id=test_user.account_id)
    crud_account.update(
        db_session,
        db_obj=account,
        obj_in={
            "meta_data": set_subject_governance(
                account.meta_data or {},
                subject_type=SUBJECT_TYPE_API_KEYS,
                subject_id=str(api_key.id),
                config={"allowed_models": list(allowed_models)},
            )
        },
    )
    return api_key


def _governed_service(db_session, test_user, api_key):
    return ModelGatewayBudgetService(
        db_session,
        ModelGatewayAuthContext(
            token="governed-token", user=test_user, api_key=api_key
        ),
    )


@pytest.mark.parametrize("wire_model", ["anthropic/claude-opus-4-1", "claude-opus-4-1"])
def test_allowlist_governs_every_spelling_of_the_same_model(
    db_session, test_user, wire_model
):
    """Both spellings resolve to one model, so one allowlist entry covers both."""
    ai_model = _governed_model(db_session, test_user)
    api_key = _key_scoped_allowlist(
        db_session, test_user, ["anthropic/claude-opus-4-1"]
    )
    service = _governed_service(db_session, test_user, api_key)

    result = service.preflight_check(ai_model, {"model": wire_model, "input": "hi"})

    assert result.hard_limit_exceeded is False
    assert result.enforcement_reason is None


@pytest.mark.parametrize("wire_model", ["anthropic/claude-opus-4-1", "claude-opus-4-1"])
def test_allowlist_denies_every_spelling_of_a_disallowed_model(
    db_session, test_user, wire_model
):
    """A model absent from the allowlist is denied however the client spells it."""
    ai_model = _governed_model(db_session, test_user)
    api_key = _key_scoped_allowlist(db_session, test_user, ["openai/gpt-4o"])
    service = _governed_service(db_session, test_user, api_key)

    result = service.preflight_check(ai_model, {"model": wire_model, "input": "hi"})

    assert result.hard_limit_exceeded is True
    assert result.enforcement_reason == "subject_model_not_allowed"


def test_allowlist_accepts_bare_identifier_entry_for_prefixed_request(
    db_session, test_user
):
    """Legacy allowlists holding bare ids still cover prefixed wire spellings."""
    ai_model = _governed_model(db_session, test_user)
    api_key = _key_scoped_allowlist(db_session, test_user, ["claude-opus-4-1"])
    service = _governed_service(db_session, test_user, api_key)

    result = service.preflight_check(
        ai_model, {"model": "anthropic/claude-opus-4-1", "input": "hi"}
    )

    assert result.hard_limit_exceeded is False


def test_blank_wire_model_still_enforces_allowlist(db_session, test_user):
    """A payload without a model must not skip the allowlist check."""
    ai_model = _governed_model(db_session, test_user, model_identifier="")
    api_key = _key_scoped_allowlist(db_session, test_user, ["openai/gpt-4o"])
    service = _governed_service(db_session, test_user, api_key)

    result = service.preflight_check(ai_model, {"input": "hi"})

    assert result.hard_limit_exceeded is True
    assert result.enforcement_reason == "subject_model_not_allowed"


def test_blank_wire_model_resolves_to_allowed_model(db_session, test_user):
    """Omitting the wire model is fine when the resolved model is allowed."""
    ai_model = _governed_model(db_session, test_user)
    api_key = _key_scoped_allowlist(
        db_session, test_user, ["anthropic/claude-opus-4-1"]
    )
    service = _governed_service(db_session, test_user, api_key)

    result = service.preflight_check(ai_model, {"input": "hi"})

    assert result.hard_limit_exceeded is False


def test_account_without_allowlist_is_unaffected(db_session, test_user):
    """No configured allowed_models means no model governance at all."""
    ai_model = _governed_model(db_session, test_user)
    api_key, _ = crud_api_key.create_runtime_key(
        db_session,
        name="Ungoverned Runtime Token",
        account_id=test_user.account_id,
        user_id=test_user.id,
        context_data={},
    )
    service = _governed_service(db_session, test_user, api_key)

    for payload in ({"model": "anthropic/claude-opus-4-1"}, {"model": ""}, {}):
        result = service.preflight_check(ai_model, {**payload, "input": "hi"})
        assert result.hard_limit_exceeded is False
        assert result.enforcement_reason is None


def test_allowlist_accepts_display_name_entry(db_session, test_user):
    """The console stored display names; ``Alpha Chat`` must govern its row."""
    ai_model = _governed_model(
        db_session,
        test_user,
        name="Alpha Chat",
        provider_name="acme",
        model_identifier="alpha-chat",
    )
    api_key = _key_scoped_allowlist(db_session, test_user, ["Beta Flash", "Alpha Chat"])
    service = _governed_service(db_session, test_user, api_key)

    result = service.preflight_check(
        ai_model, {"model": "acme/alpha-chat", "input": "hi"}
    )

    assert result.hard_limit_exceeded is False
    assert result.enforcement_reason is None


def test_allowlist_display_name_match_is_case_insensitive_and_trimmed(
    db_session, test_user
):
    """Hand-typed names differ in case and whitespace from the stored row."""
    ai_model = _governed_model(db_session, test_user, name="Alpha Chat")
    api_key = _key_scoped_allowlist(db_session, test_user, ["  alpha chat "])
    service = _governed_service(db_session, test_user, api_key)

    result = service.preflight_check(ai_model, {"model": "claude-opus-4-1"})

    assert result.hard_limit_exceeded is False


def test_allowlist_accepts_model_id_entry(db_session, test_user):
    """The deploy wizard persists AIModel ids; those must govern too."""
    ai_model = _governed_model(db_session, test_user)
    api_key = _key_scoped_allowlist(db_session, test_user, [str(ai_model.id)])
    service = _governed_service(db_session, test_user, api_key)

    result = service.preflight_check(
        ai_model, {"model": "anthropic/claude-opus-4-1", "input": "hi"}
    )

    assert result.hard_limit_exceeded is False


def test_allowlist_accepts_configured_gateway_alias_entry(db_session, test_user):
    """An explicit ``meta_data.gateway.model_alias`` is the preferred key."""
    ai_model = _governed_model(
        db_session,
        test_user,
        meta_data={
            "gateway": {"enabled": True, "model_alias": "team/opus"},
            "pricing": {"input_price_per_1k": 0.01, "output_price_per_1k": 0.02},
        },
    )
    api_key = _key_scoped_allowlist(db_session, test_user, ["team/opus"])
    service = _governed_service(db_session, test_user, api_key)

    result = service.preflight_check(ai_model, {"model": "team/opus", "input": "hi"})

    assert result.hard_limit_exceeded is False


def test_allowlist_unrelated_display_name_still_denies(db_session, test_user):
    """Naming a different model by display name must not open the gate."""
    ai_model = _governed_model(db_session, test_user, name="Governed Opus")
    _governed_model(
        db_session,
        test_user,
        name="Alpha Chat",
        provider_name="acme",
        model_identifier="alpha-chat",
    )
    api_key = _key_scoped_allowlist(db_session, test_user, ["Alpha Chat"])
    service = _governed_service(db_session, test_user, api_key)

    result = service.preflight_check(
        ai_model, {"model": "anthropic/claude-opus-4-1", "input": "hi"}
    )

    assert result.hard_limit_exceeded is True
    assert result.enforcement_reason == "subject_model_not_allowed"
    assert result.allowed_models == ("Alpha Chat",)
    assert result.requested_model == "anthropic/claude-opus-4-1"


def test_allowlist_denial_names_alias_when_request_omits_model(db_session, test_user):
    """Without a wire model the denial quotes the resolved gateway alias."""
    ai_model = _governed_model(db_session, test_user)
    api_key = _key_scoped_allowlist(db_session, test_user, ["Alpha Chat"])
    service = _governed_service(db_session, test_user, api_key)

    result = service.preflight_check(ai_model, {"input": "hi"})

    assert result.hard_limit_exceeded is True
    assert result.requested_model == "anthropic/claude-opus-4-1"


def test_empty_allowlist_allows_every_model(db_session, test_user):
    """An empty list is "unrestricted", not "nothing allowed"."""
    ai_model = _governed_model(db_session, test_user)
    api_key = _key_scoped_allowlist(db_session, test_user, [])
    service = _governed_service(db_session, test_user, api_key)

    result = service.preflight_check(
        ai_model, {"model": "anthropic/claude-opus-4-1", "input": "hi"}
    )

    assert result.hard_limit_exceeded is False
    assert result.enforcement_reason is None
    assert result.allowed_models is None


def test_display_name_of_a_sibling_row_does_not_cover_a_different_import(
    db_session, test_user
):
    """A display name covers one inventory row, not a second import of the same identifier.

    Two account rows can share a model identifier while using different
    provider names and gateway aliases. Governance keys on rows, so listing
    the first row's display name must not admit a request that resolved to
    the sibling.
    """
    _governed_model(
        db_session,
        test_user,
        name="Alpha Chat",
        provider_name="acme",
        model_identifier="alpha-chat",
    )
    sibling_import = _governed_model(
        db_session,
        test_user,
        name="Imported alpha-chat",
        provider_name="vendor",
        model_identifier="alpha-chat",
        meta_data={
            "gateway": {"enabled": True, "model_alias": "vendor/alpha-chat"},
            "pricing": {"input_price_per_1k": 0.01, "output_price_per_1k": 0.02},
        },
    )
    api_key = _key_scoped_allowlist(db_session, test_user, ["Beta Flash", "Alpha Chat"])
    service = _governed_service(db_session, test_user, api_key)

    result = service.preflight_check(
        sibling_import, {"model": "vendor/alpha-chat", "input": "hi"}
    )

    assert result.hard_limit_exceeded is True
    assert result.enforcement_reason == "subject_model_not_allowed"


def test_enforce_or_raise_names_model_and_allowlist_when_not_allowed(
    db_session, test_user
):
    """The bare "budget exceeded" message is gone: the 403 says what to fix."""
    ai_model = _governed_model(
        db_session,
        test_user,
        name="Imported alpha-chat",
        provider_name="vendor",
        model_identifier="alpha-chat",
        meta_data={
            "gateway": {"enabled": True, "model_alias": "vendor/alpha-chat"},
            "pricing": {"input_price_per_1k": 0.01, "output_price_per_1k": 0.02},
        },
    )
    api_key = _key_scoped_allowlist(db_session, test_user, ["Beta Flash", "Alpha Chat"])
    service = _governed_service(db_session, test_user, api_key)

    with pytest.raises(ModelGatewayAPIError) as exc_info:
        service.enforce_or_raise(
            ai_model, {"model": "vendor/alpha-chat", "input": "hi"}
        )

    # An allowlist denial is policy, not spend: it stays 403 (#1447).
    assert exc_info.value.status_code == 403
    assert exc_info.value.code == "model_not_allowed"
    assert exc_info.value.message == (
        "Model 'vendor/alpha-chat' is not in this API key's allowed models. "
        "Allowed now: none. It can be changed in the key's settings in the "
        "Preloop console."
    )


def test_enforce_or_raise_elides_long_allowlists(db_session, test_user):
    """More than five usable models collapse to five plus a count."""
    ai_model = _governed_model(db_session, test_user)
    names = [f"model-{index}" for index in range(8)]
    for name in names:
        _governed_model(
            db_session,
            test_user,
            name=name,
            provider_name="vendor",
            model_identifier=name,
            meta_data={"gateway": {"enabled": True, "model_alias": f"vendor/{name}"}},
        )
    api_key = _key_scoped_allowlist(db_session, test_user, names)
    service = _governed_service(db_session, test_user, api_key)

    with pytest.raises(ModelGatewayAPIError) as exc_info:
        service.enforce_or_raise(ai_model, {"model": "claude-opus-4-1"})

    message = exc_info.value.message
    assert message.count("vendor/model-") == 5
    assert "(+3 more)" in message
    assert len(exc_info.value.allowed_models) == 8


@pytest.mark.parametrize("pricing_override", [None, {"price_per_1k": 1.0}])
def test_enforcer_estimate_passes_explicit_pricing_override(
    pricing_override: dict[str, float] | None,
) -> None:
    """Decorated or mocked estimators retain the explicit pricing contract."""
    from preloop.services.model_gateway_budget_enforcer import (
        _estimate_request_cost_with_optional_override,
    )

    service = Mock(spec=ModelGatewayBudgetService)
    service._pricing_override_for_request.return_value = pricing_override
    service._estimate_request_cost.return_value = 0.5
    model = Mock()
    payload = {"max_tokens": 10}

    assert _estimate_request_cost_with_optional_override(service, model, payload) == 0.5
    service._pricing_override_for_request.assert_called_once_with(model, payload)
    service._estimate_request_cost.assert_called_once_with(
        model, payload, pricing_override=pricing_override
    )


def test_enforcer_estimator_type_error_is_not_retried_without_override() -> None:
    """Estimator failures must propagate without a fallback that drops pricing."""
    from preloop.services.model_gateway_budget_enforcer import (
        _estimate_request_cost_with_optional_override,
    )

    service = Mock(spec=ModelGatewayBudgetService)
    override = {"price_per_1k": 1.0}
    service._pricing_override_for_request.return_value = override
    service._estimate_request_cost.side_effect = TypeError("invalid pricing data")
    model = Mock()
    payload = {"max_tokens": 10}

    with pytest.raises(TypeError, match="invalid pricing data"):
        _estimate_request_cost_with_optional_override(service, model, payload)
    service._estimate_request_cost.assert_called_once_with(
        model, payload, pricing_override=override
    )


def test_estimate_input_tokens_counts_embedding_string_batches() -> None:
    """OpenAI embeddings batches are a list of strings, not content dicts."""
    chunks = ["first chunk", "second chunk"]
    tokens = ModelGatewayBudgetService._estimate_input_tokens({"input": chunks})
    expected = math.ceil(sum(len(chunk) for chunk in chunks) / _chars_per_token())
    assert tokens == expected
    assert tokens > 0


def test_estimate_input_tokens_still_counts_responses_dict_items() -> None:
    """Responses-style list input is still counted via content dicts."""
    tokens = ModelGatewayBudgetService._estimate_input_tokens(
        {"input": [{"role": "user", "content": "hello world"}]}
    )
    assert tokens == math.ceil(len("hello world") / _chars_per_token())


def test_estimate_input_tokens_counts_embedding_token_arrays() -> None:
    """OpenAI embeddings token arrays are a list of ints, one token each."""
    token_ids = [101, 102, 103, 104]
    tokens = ModelGatewayBudgetService._estimate_input_tokens({"input": token_ids})
    assert tokens == len(token_ids)


def test_preflight_embedding_string_batch_is_priced_from_input_tokens(
    db_session, test_user
):
    """A list-of-strings embeddings payload must not preflight at $0."""
    ai_model = crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": "Embedding Batch",
            "provider_name": "openai",
            "model_identifier": "text-embedding-fixture",
            "meta_data": {
                "gateway": {"model_alias": "openai/text-embedding-fixture"},
                "pricing": {
                    "input_price_per_1k": 1.0,
                    "output_price_per_1k": 0.0,
                },
            },
        },
        account_id=test_user.account_id,
    )
    service = ModelGatewayBudgetService(
        db_session,
        ModelGatewayAuthContext(token="embed-token", user=test_user),
    )
    payload = {
        "model": "openai/text-embedding-fixture",
        "input": ["first chunk", "second chunk"],
    }
    result = service.preflight_check(ai_model, payload)
    tokens = ModelGatewayBudgetService._estimate_input_tokens(payload)
    assert tokens > 0
    assert result.pricing_available is True
    assert result.estimated_request_cost_usd == pytest.approx(tokens / 1000.0)


def test_preflight_embedding_token_array_is_priced_from_input_tokens(
    db_session, test_user
):
    """A token-array embeddings payload must not preflight at $0."""
    ai_model = crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": "Embedding Token Array",
            "provider_name": "openai",
            "model_identifier": "text-embedding-token-array",
            "meta_data": {
                "gateway": {"model_alias": "openai/text-embedding-token-array"},
                "pricing": {
                    "input_price_per_1k": 1.0,
                    "output_price_per_1k": 0.0,
                },
            },
        },
        account_id=test_user.account_id,
    )
    service = ModelGatewayBudgetService(
        db_session,
        ModelGatewayAuthContext(token="embed-token-ids", user=test_user),
    )
    payload = {
        "model": "openai/text-embedding-token-array",
        "input": [101, 102, 103, 104],
    }
    result = service.preflight_check(ai_model, payload)
    tokens = ModelGatewayBudgetService._estimate_input_tokens(payload)
    assert tokens == 4
    assert result.pricing_available is True
    assert result.estimated_request_cost_usd == pytest.approx(tokens / 1000.0)


@pytest.mark.parametrize("trial", [True, False])
def test_owner_allowlist_denial_precedes_consumer_and_hosted_caps(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    trial: bool,
) -> None:
    from types import SimpleNamespace
    from preloop.models.crud.resource_share import crud_resource_share
    from preloop.config import settings

    model = _hosted_model(db_session, test_user)
    key = _key_scoped_allowlist(db_session, test_user, ["consumer-only-model"])
    service = _governed_service(db_session, test_user, key)
    monkeypatch.setattr(
        crud_resource_share,
        "shared_agent_governance",
        lambda *args, **kwargs: {"allowed_models": ["owner-only-model"]},
    )
    monkeypatch.setattr(
        crud_subscription,
        "get_active_for_account",
        lambda *args, **kwargs: SimpleNamespace(status="trialing") if trial else None,
    )
    monkeypatch.setattr(
        "preloop.services.model_gateway_budget.is_live_trial", lambda subscription: True
    )
    monkeypatch.setattr(settings, "billing_enforce_entitlements", True)
    cap_probe = Mock(side_effect=AssertionError("owner denial must decide first"))
    monkeypatch.setattr(service, "_get_trial_hosted_model_spend", cap_probe)
    result = service.preflight_check(model, {"model": "openai/gpt-5", "input": "hi"})
    assert result.hard_limit_exceeded
    assert result.enforcement_reason == "subject_model_not_allowed"
    assert result.allowed_models == ("owner-only-model",)
    cap_probe.assert_not_called()


@pytest.mark.parametrize("hosted,expected_calls", [(True, 1), (False, 0)])
def test_free_preflight_resolves_enforcement_once_only_for_hosted_models(
    db_session, test_user, monkeypatch, hosted, expected_calls
):
    from unittest.mock import Mock
    from preloop.config import settings
    from preloop.services import billing_enforcement

    monkeypatch.setenv("PRELOOP_HOSTED", "true")
    monkeypatch.setattr(settings, "billing_enforce_entitlements", True)
    resolver = Mock(return_value=False)
    monkeypatch.setitem(
        billing_enforcement.get_plugin_manager()._services,
        "entitlement_enforcement",
        resolver,
    )
    model = _hosted_model(db_session, test_user)
    if not hosted:
        model.meta_data = {"pricing": {"price_per_1k": 100.0}}
        db_session.flush()
    service = ModelGatewayBudgetService(
        db_session, ModelGatewayAuthContext(token="test-token", user=test_user)
    )
    result = service.preflight_check(model, {"model": "openai/gpt-5", "input": "Hi"})
    assert result.hard_limit_exceeded is False
    assert resolver.call_count == expected_calls


def _trial(db_session, test_user) -> None:
    """Put the account on a live trial, one day in."""
    now = datetime.now(timezone.utc)
    crud_plan.create(
        db_session,
        obj_in={
            "id": "teams",
            "name": "Teams",
            "price_monthly": 0.0,
            "price_annually": 0.0,
            "is_active": True,
            "features": {},
            "is_custom": False,
        },
    )
    crud_subscription.create(
        db_session,
        obj_in={
            "account_id": test_user.account_id,
            "plan_id": "teams",
            "status": "trialing",
            "current_period_start": now - timedelta(days=1),
            "current_period_end": now + timedelta(days=13),
        },
    )


@pytest.mark.parametrize("trial", [False, True])
@pytest.mark.parametrize("refusing", [True, False])
def test_hosted_caps_refuse_only_while_refusals_are_on(
    db_session, test_user, monkeypatch, trial, refusing
):
    """While billing only observes, neither cap refuses or reads usage.

    Both caps sum the account's recorded usage for the period, so on the day
    the hosted switch reaches the gateway they would count everything used
    while nothing was metered.
    """
    from preloop.services import billing_enforcement

    if trial:
        _trial(db_session, test_user)
    resolver = Mock(return_value=refusing)
    monkeypatch.setitem(
        billing_enforcement.get_plugin_manager()._services,
        "hosted_refusals",
        resolver,
    )
    model = _hosted_model(db_session, test_user)
    service = ModelGatewayBudgetService(
        db_session, ModelGatewayAuthContext(token="test-token", user=test_user)
    )
    spend = Mock(return_value=0.0)
    monkeypatch.setattr(service, "_get_trial_hosted_model_spend", spend)

    result = service.preflight_check(model, {"model": "openai/gpt-5", "input": "Hi"})

    resolver.assert_called_once_with(test_user.account_id)
    assert result.hard_limit_exceeded is refusing
    assert spend.call_count == int(refusing)
    if refusing:
        assert result.enforcement_reason == (
            "trial_hosted_model_budget_exceeded"
            if trial
            else "free_hosted_model_budget_exceeded"
        )
    else:
        assert result.enforcement_reason is None
        assert result.trial_hosted_model_limit_usd is None


def _cheap_hosted_model(db_session, test_user):
    """A built-in model on which one short request costs next to nothing."""
    model = _hosted_model(db_session, test_user)
    model.meta_data = {"hosted": True, "pricing": {"price_per_1k": 0.0001}}
    db_session.flush()
    return model


def _used(db_session, test_user, model, cost, when):
    """Record one call on the model, made at ``when``."""
    row = crud_api_usage.log_gateway_request(
        db_session,
        endpoint="/openai/v1/responses",
        method="POST",
        status_code=200,
        duration=0.1,
        user_id=str(test_user.id),
        account_id=str(test_user.account_id),
        ai_model_id=str(model.id),
        model_alias="openai/gpt-5",
        provider_name="openai",
        prompt_tokens=10,
        completion_tokens=10,
        total_tokens=20,
        estimated_cost=cost,
    )
    row.timestamp = when
    db_session.flush()


@pytest.mark.parametrize("trial", [False, True], ids=["card-free", "trial"])
@pytest.mark.parametrize(
    ("since_hours_ago", "refused"),
    [(None, True), (1, False), (3, True), (-24, True)],
    ids=["no day named", "used before the day", "used after the day", "day to come"],
)
def test_hosted_caps_count_from_the_day_refusals_began(
    db_session, test_user, monkeypatch, trial, since_hours_ago, refused
):
    """What an account used while nothing was refused is not held against it.

    Both caps sum recorded usage for a period. The account here used more than
    either cap two hours ago. When billing says refusals began after that, the
    next small call is let through; in every other case it is refused, as it
    was before billing could say.
    """
    from preloop.config import settings
    from preloop.services import billing_enforcement

    if trial:
        _trial(db_session, test_user)
    monkeypatch.setenv("PRELOOP_HOSTED", "true")
    monkeypatch.setattr(settings, "billing_enforce_entitlements", True)
    now = datetime.now(timezone.utc)
    if now.day == 1 and now.hour < 2:
        pytest.skip("the calendar month began less than two hours ago")
    since = None if since_hours_ago is None else now - timedelta(hours=since_hours_ago)
    resolver = Mock(return_value=since)
    services = billing_enforcement.get_plugin_manager()._services
    monkeypatch.setitem(services, "hosted_refusals_since", resolver)
    monkeypatch.setitem(services, "hosted_refusals", Mock(return_value=True))
    model = _cheap_hosted_model(db_session, test_user)
    _used(db_session, test_user, model, 5.0, now - timedelta(hours=2))
    service = ModelGatewayBudgetService(
        db_session, ModelGatewayAuthContext(token="test-token", user=test_user)
    )

    result = service.preflight_check(model, {"model": "openai/gpt-5", "input": "Hi"})

    resolver.assert_called_once_with(str(test_user.account_id))
    assert result.hard_limit_exceeded is refused
    if not refused:
        assert result.enforcement_reason is None
        # Use since the day still counts: enough of it is refused again.
        _used(db_session, test_user, model, 5.0, now - timedelta(minutes=5))
        again = service.preflight_check(model, {"model": "openai/gpt-5", "input": "Hi"})
        assert again.hard_limit_exceeded is True


def test_observed_account_with_its_own_model_is_never_asked(
    db_session, test_user, monkeypatch
):
    """The refusal policy is only consulted for a built-in model."""
    from preloop.services import billing_enforcement

    resolver = Mock(return_value=True)
    monkeypatch.setitem(
        billing_enforcement.get_plugin_manager()._services,
        "hosted_refusals",
        resolver,
    )
    model = _hosted_model(db_session, test_user)
    model.meta_data = {"pricing": {"price_per_1k": 100.0}}
    db_session.flush()
    service = ModelGatewayBudgetService(
        db_session, ModelGatewayAuthContext(token="test-token", user=test_user)
    )

    result = service.preflight_check(model, {"model": "openai/gpt-5", "input": "Hi"})

    assert result.hard_limit_exceeded is False
    resolver.assert_not_called()


@pytest.mark.parametrize("trial", [False, True])
def test_prepaid_meter_owns_included_limit(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    trial: bool,
) -> None:
    """Paid overage is checked by the atomic meter at physical dispatch."""
    from preloop.services import billing_enforcement

    if trial:
        _trial(db_session, test_user)
    services = billing_enforcement.get_plugin_manager()._services
    monkeypatch.setitem(services, "hosted_refusals", lambda _: True)
    meter = Mock()
    meter.covers_included_limit.return_value = True
    monkeypatch.setitem(services, "hosted_spend", meter)
    model = _hosted_model(db_session, test_user)
    service = ModelGatewayBudgetService(
        db_session, ModelGatewayAuthContext(token="test-token", user=test_user)
    )
    result = service.preflight_check(model, {"model": "openai/gpt-5", "input": "Hi"})
    assert not result.hard_limit_exceeded
    meter.covers_included_limit.assert_called_once()


@pytest.mark.parametrize("trial", [True, False])
def test_meter_failure_keeps_usage_guard(
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    trial: bool,
) -> None:
    """Unverified plugin capability cannot waive the default cap."""
    from preloop.services import billing_enforcement

    if trial:
        _trial(db_session, test_user)
    services = billing_enforcement.get_plugin_manager()._services
    monkeypatch.setitem(services, "hosted_refusals", lambda _: True)
    meter = Mock()
    meter.covers_included_limit.side_effect = RuntimeError("unavailable")
    monkeypatch.setitem(services, "hosted_spend", meter)
    service = ModelGatewayBudgetService(
        db_session, ModelGatewayAuthContext(token="synthetic", user=test_user)
    )
    result = service.preflight_check(
        _hosted_model(db_session, test_user), {"model": "openai/gpt-5", "input": "Hi"}
    )
    meter.covers_included_limit.assert_called_once()
    assert result.hard_limit_exceeded
