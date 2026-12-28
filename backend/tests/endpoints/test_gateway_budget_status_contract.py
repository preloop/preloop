"""One denial status contract across every gateway router (#1447).

Per router (OpenAI, Anthropic, Gemini): a budget denial is ``429`` with the
provider-shaped body, an integer ``retry-after`` and ``x-should-retry:
false``; a model allowlist denial stays ``403`` on the OpenAI and Gemini
routers and is ``400 invalid_request_error`` on the Anthropic router (#2590);
a rate limit is ``429`` without ``x-should-retry: false``.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from unittest.mock import patch

import litellm
import pytest

from preloop.api.endpoints.anthropic_gateway import get_anthropic_gateway_auth_context
from preloop.api.endpoints.gemini_gateway import get_gemini_gateway_auth_context
from preloop.api.endpoints.openai_gateway import get_model_gateway_auth_context
from preloop.models.crud import crud_ai_model
from preloop.models.models.api_usage import ApiUsage
from preloop.plugins import get_plugin_manager
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_budget import BudgetCheckResult
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.openai_gateway import OpenAIGatewayService

COMPLETION = "preloop.services.openai_gateway.litellm.completion"
BUDGET_MESSAGE = "Model gateway budget exceeded: account monthly limit reached"


def _result(reason: str, *, reset_in: int | None = 600) -> BudgetCheckResult:
    return BudgetCheckResult(
        account_limit_usd=0.00001,
        account_soft_limit_usd=None,
        account_current_spend_usd=0.0,
        account_estimated_total_usd=1.0,
        flow_limit_usd=None,
        flow_soft_limit_usd=None,
        flow_current_spend_usd=0.0,
        flow_estimated_total_usd=None,
        estimated_request_cost_usd=1.0,
        trial_hosted_model_limit_usd=None,
        trial_hosted_model_current_spend_usd=None,
        trial_hosted_model_estimated_total_usd=None,
        hard_limit_exceeded=True,
        soft_limit_exceeded=False,
        enforcement_reason=reason,
        pricing_available=True,
        reset_at=(
            datetime.now(timezone.utc) + timedelta(seconds=reset_in)
            if reset_in is not None
            else None
        ),
        requested_model="contract-model",
        allowed_models=("other-model",)
        if reason == "subject_model_not_allowed"
        else None,
    )


def _model(db_session, account_id, *, provider: str, alias: str) -> None:
    crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": f"Contract {alias}",
            "provider_name": provider,
            "model_identifier": alias.split("/")[-1],
            "api_key": "provider-secret",
            "meta_data": {
                "gateway": {
                    "enabled": True,
                    "model_alias": alias,
                    "provider_adapter": "preloop",
                    "responses_api": "transcode",
                },
                "pricing": {"input_price_per_1k": 0.01, "output_price_per_1k": 0.02},
            },
            "is_default": True,
        },
        account_id=account_id,
    )


def _openai(app, client, db_session, user, *, stream: bool = False):
    _model(db_session, user.account_id, provider="openai", alias="openai/contract")
    app.dependency_overrides[get_model_gateway_auth_context] = lambda: (
        ModelGatewayAuthContext(token="runtime-token", user=user)
    )
    body: dict[str, Any] = {
        "model": "openai/contract",
        "messages": [{"role": "user", "content": "hi"}],
    }
    if stream:
        body["stream"] = True
    return client.post("/openai/v1/chat/completions", json=body)


def _anthropic(app, client, db_session, user, *, stream: bool = False):
    _model(
        db_session, user.account_id, provider="anthropic", alias="anthropic/contract"
    )
    app.dependency_overrides[get_anthropic_gateway_auth_context] = lambda: (
        ModelGatewayAuthContext(token="runtime-token", user=user)
    )
    body: dict[str, Any] = {
        "model": "anthropic/contract",
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 16,
    }
    if stream:
        body["stream"] = True
    return client.post(
        "/anthropic/v1/messages",
        headers={"x-api-key": "ignored", "anthropic-version": "2023-06-01"},
        json=body,
    )


def _gemini(app, client, db_session, user, *, stream: bool = False):
    _model(db_session, user.account_id, provider="openai", alias="gemini-contract")
    app.dependency_overrides[get_gemini_gateway_auth_context] = lambda: (
        ModelGatewayAuthContext(token="gateway-token", user=user)
    )
    action = "streamGenerateContent" if stream else "generateContent"
    return client.post(
        f"/gemini/v1beta/models/gemini-contract:{action}",
        headers={"x-goog-api-key": "ignored"},
        json={"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
    )


ROUTERS: dict[str, Callable[..., Any]] = {
    "openai": _openai,
    "anthropic": _anthropic,
    "gemini": _gemini,
}


def _error_kind(router: str, body: dict[str, Any]) -> str:
    error = body["error"]
    return error["status"] if router == "gemini" else error["type"]


@pytest.mark.parametrize(
    ("router", "expected_kind"),
    [
        ("openai", "insufficient_quota"),
        ("anthropic", "billing_error"),
        ("gemini", "RESOURCE_EXHAUSTED"),
    ],
)
def test_budget_denial_is_429_on_every_router(
    app, client, db_session, test_user, router, expected_kind
):
    with (
        patch(COMPLETION) as upstream,
        patch.object(
            OpenAIGatewayService,
            "_check_budget",
            return_value=_result("account_budget_exceeded"),
        ),
    ):
        response = ROUTERS[router](app, client, db_session, test_user)

    assert response.status_code == 429, response.text
    body = response.json()
    assert _error_kind(router, body) == expected_kind
    assert body["error"]["message"].startswith("Model gateway budget exceeded")
    if router == "openai":
        assert body["error"]["code"] == "insufficient_quota"
        assert body["error"]["preloop_code"] == "budget_limit_exceeded"
    if router == "gemini":
        # Gemini CLI turns a RetryInfo delay above 300 s into a terminal error.
        retry_info = body["error"]["details"][1]
        assert retry_info["@type"] == "type.googleapis.com/google.rpc.RetryInfo"
        assert retry_info["retryDelay"] == f"{response.headers['retry-after']}s"
    retry_after = int(response.headers["retry-after"])
    assert 1 <= retry_after <= 600
    assert response.headers["x-should-retry"] == "false"
    upstream.assert_not_called()
    rows = (
        db_session.query(ApiUsage)
        .filter(ApiUsage.account_id == test_user.account_id)
        .all()
    )
    assert [row.status_code for row in rows] == [429]
    # Recorded as Preloop's budget, never as an upstream rate limit.
    assert rows[0].error_class == "budget_exceeded"
    assert not (rows[0].meta_data or {}).get("rate_limit")


def test_budget_429_keeps_budget_audit_vocabulary():
    """Usage and audit rows keep ``budget_limit_exceeded`` on the 429."""
    assert (
        OpenAIGatewayService._audit_error_type(429, BUDGET_MESSAGE)
        == "budget_limit_exceeded"
    )
    hosted = "Preloop trial limit for hosted model reached. Configure a key."
    assert (
        OpenAIGatewayService._audit_error_type(429, hosted) == "budget_limit_exceeded"
    )
    assert (
        OpenAIGatewayService._audit_error_type(429, "x", "budget_exceeded")
        == "budget_limit_exceeded"
    )
    assert OpenAIGatewayService._audit_error_type(429, "slow down") != (
        "budget_limit_exceeded"
    )
    assert OpenAIGatewayService._audit_outcome(429, BUDGET_MESSAGE) == "budget_denied"
    # A plain rate limit is not a budget denial.
    assert OpenAIGatewayService._audit_outcome(429, "slow down") == "failed"


def test_budget_denial_without_reset_defaults_retry_after(
    app, client, db_session, test_user
):
    with (
        patch(COMPLETION),
        patch.object(
            OpenAIGatewayService,
            "_check_budget",
            return_value=_result("flow_budget_exceeded", reset_in=None),
        ),
    ):
        response = _openai(app, client, db_session, test_user)

    assert response.status_code == 429
    assert response.headers["retry-after"] == "3600"


@pytest.mark.parametrize(
    ("router", "expected_kind"),
    [
        ("openai", "permission_error"),
        ("gemini", "PERMISSION_DENIED"),
    ],
)
def test_allowlist_denial_stays_403(
    app, client, db_session, test_user, router, expected_kind
):
    with (
        patch(COMPLETION) as upstream,
        patch.object(
            OpenAIGatewayService,
            "_check_budget",
            return_value=_result("subject_model_not_allowed"),
        ),
    ):
        response = ROUTERS[router](app, client, db_session, test_user)

    assert response.status_code == 403, response.text
    assert _error_kind(router, response.json()) == expected_kind
    assert "x-should-retry" not in response.headers
    upstream.assert_not_called()


@pytest.mark.parametrize("stream", [False, True])
def test_anthropic_allowlist_denial_is_400_invalid_request(
    app, client, db_session, test_user, stream
):
    """Claude Code reads any gateway 403 as a login failure (#2590).

    It prefixes a 403 with ``Failed to authenticate`` / ``Please run /login``
    and replaces a 404 with its own "issue with the selected model" text, but
    prints a 400 ``API Error: 400 <message>`` verbatim. The Anthropic router
    therefore answers an allowlist denial with 400 ``invalid_request_error``
    and keeps the policy message.
    """
    with (
        patch(COMPLETION) as upstream,
        patch.object(
            OpenAIGatewayService,
            "_check_budget",
            return_value=_result("subject_model_not_allowed"),
        ),
    ):
        response = _anthropic(app, client, db_session, test_user, stream=stream)

    assert response.status_code == 400, response.text
    error = response.json()["error"]
    assert error["type"] == "invalid_request_error"
    assert "allowed models" in error["message"]
    assert "login" not in error["message"].lower()
    assert "x-should-retry" not in response.headers
    upstream.assert_not_called()


@pytest.mark.parametrize(
    ("router", "expected_kind"),
    [
        ("openai", "rate_limit_error"),
        ("anthropic", "rate_limit_error"),
        ("gemini", "RESOURCE_EXHAUSTED"),
    ],
)
def test_rate_limit_is_429_without_should_retry_false(
    app, client, db_session, test_user, router, expected_kind
):
    error = litellm.RateLimitError(
        message="Rate limit reached, please slow down",
        llm_provider="openai",
        model="contract",
    )
    with (
        patch(COMPLETION, side_effect=error),
        patch.object(OpenAIGatewayService, "_check_budget", return_value=None),
    ):
        response = ROUTERS[router](app, client, db_session, test_user)

    assert response.status_code == 429, response.text
    assert _error_kind(router, response.json()) == expected_kind
    assert response.headers.get("x-should-retry") != "false"


@pytest.mark.parametrize("router", ["openai", "anthropic", "gemini"])
def test_streaming_budget_denial_is_json_429_before_stream_opens(
    app, client, db_session, test_user, router
):
    with (
        patch(COMPLETION) as upstream,
        patch.object(
            OpenAIGatewayService,
            "_check_budget",
            return_value=_result("account_budget_exceeded"),
        ),
    ):
        response = ROUTERS[router](app, client, db_session, test_user, stream=True)

    assert response.status_code == 429, response.text
    assert response.headers["content-type"].startswith("application/json")
    assert response.headers["x-should-retry"] == "false"
    assert response.json()["error"]["message"] == BUDGET_MESSAGE
    upstream.assert_not_called()


ALLOWANCE_MESSAGE = (
    "Monthly hosted allowance cannot cover this request's worst-case reservation."
)


SHAPE_MESSAGE = "Hosted model m cannot take this request as written."


class _SpentAllowance:
    """A hosted meter whose account has used its allowance.

    It refuses the way the real one does: before anything is sent, with an
    error built for the one protocol it knows.
    """

    refusal = ModelGatewayAPIError(
        provider="openai",
        status_code=402,
        message=ALLOWANCE_MESSAGE,
        code="hosted_credit_exhausted",
        error_class="upstream_quota_exhausted",
        terminal=True,
    )

    def __getattr__(self, name: str) -> Callable[..., Any]:
        """Admit every model; refuse only the hold."""
        return lambda *args, **kwargs: True

    def prepare(self, db: Any, **kwargs: Any) -> None:
        """Refuse the hold for a request the allowance cannot cover."""
        raise self.refusal


class _UnbookableRequest(_SpentAllowance):
    """A hosted meter that cannot book the request as it is written."""

    refusal = ModelGatewayAPIError(
        provider="openai",
        status_code=400,
        message=SHAPE_MESSAGE,
        code="hosted_tariff_unconfigured",
        error_class="hosted_tariff_unconfigured",
        terminal=True,
    )


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("router", ["openai", "anthropic", "gemini"])
def test_meter_refusal_is_402_in_the_shape_of_every_router(
    app, client, db_session, test_user, monkeypatch, router, stream
):
    """A client on any route can read why its call was refused.

    The meter builds one error for every caller. Rendered as it was built, a
    client of the Anthropic or Gemini route got an OpenAI error object.
    """
    manager = get_plugin_manager()
    original = type(manager).get_service.__get__(manager)
    monkeypatch.setattr(
        manager,
        "get_service",
        lambda name: _SpentAllowance() if name == "hosted_spend" else original(name),
    )
    with patch(COMPLETION) as upstream:
        response = ROUTERS[router](app, client, db_session, test_user, stream=stream)

    assert response.status_code == 402, response.text
    body = response.json()
    if router == "openai":
        assert body == {
            "error": {
                "message": ALLOWANCE_MESSAGE,
                "type": "api_error",
                "param": None,
                "code": "hosted_credit_exhausted",
            }
        }
    elif router == "anthropic":
        assert body == {
            "type": "error",
            "error": {"type": "api_error", "message": ALLOWANCE_MESSAGE},
        }
    else:
        assert body == {
            "error": {"code": 402, "message": ALLOWANCE_MESSAGE, "status": "UNKNOWN"}
        }
    # What decides how the refusal is handled is the same on every route.
    assert response.headers["x-preloop-error-class"] == "upstream_quota_exhausted"
    assert response.headers["x-preloop-retry-terminal"] == "true"
    assert "retry-after" not in response.headers
    upstream.assert_not_called()
    rows = (
        db_session.query(ApiUsage)
        .filter(ApiUsage.account_id == test_user.account_id)
        .all()
    )
    assert [(row.status_code, row.error_class) for row in rows] == [
        (402, "upstream_quota_exhausted")
    ]


def test_an_error_keeps_everything_but_its_shape_in_another_protocol():
    built = ModelGatewayAPIError(
        provider="openai",
        status_code=429,
        message="Held by outstanding calls.",
        code="hosted_credit_reserved",
        error_class="hosted_credit_reserved",
        retry_after_seconds=1,
    )
    assert built.for_provider("openai") is built
    shaped = built.for_provider("anthropic")
    assert shaped is not built
    assert shaped.to_payload() == {
        "type": "error",
        "error": {"type": "rate_limit_error", "message": "Held by outstanding calls."},
    }
    assert built.for_provider("gemini").to_payload()["error"]["status"] == (
        "RESOURCE_EXHAUSTED"
    )
    for name in ("status_code", "message", "code", "error_class", "terminal"):
        assert getattr(shaped, name) == getattr(built, name)
    assert shaped.response_headers() == built.response_headers()
    # A type the caller chose on purpose is not replaced by a default.
    chosen = ModelGatewayAPIError(
        provider="openai", status_code=429, message="x", error_type="insufficient_quota"
    )
    assert chosen.for_provider("anthropic").error_type == "insufficient_quota"


@pytest.mark.parametrize("router", ["anthropic", "gemini"])
def test_every_status_of_a_meter_refusal_is_in_the_shape_of_the_route(
    app, client, db_session, test_user, monkeypatch, router
):
    """Not only the 402: a request the meter cannot book is a 400."""
    manager = get_plugin_manager()
    original = type(manager).get_service.__get__(manager)
    monkeypatch.setattr(
        manager,
        "get_service",
        lambda name: (
            _UnbookableRequest() if name == "hosted_spend" else original(name)
        ),
    )
    with patch(COMPLETION) as upstream:
        response = ROUTERS[router](app, client, db_session, test_user, stream=False)

    assert response.status_code == 400, response.text
    assert response.json() == (
        {
            "type": "error",
            "error": {"type": "invalid_request_error", "message": SHAPE_MESSAGE},
        }
        if router == "anthropic"
        else {
            "error": {
                "code": 400,
                "message": SHAPE_MESSAGE,
                "status": "INVALID_ARGUMENT",
            }
        }
    )
    assert response.headers["x-preloop-error-class"] == "hosted_tariff_unconfigured"
    upstream.assert_not_called()


def _refuse(service: OpenAIGatewayService, provider: str) -> ModelGatewayAPIError:
    with pytest.raises(ModelGatewayAPIError) as raised:
        with service._meter_refusals(provider):  # type: ignore[arg-type]
            raise _SpentAllowance.refusal
    return raised.value


def test_a_translating_service_answers_in_the_protocol_of_its_client():
    """The Gemini service sends on the OpenAI path and answers Gemini clients."""
    from preloop.services.gemini_gateway import GeminiGatewayService

    plain = OpenAIGatewayService.__new__(OpenAIGatewayService)
    gemini = GeminiGatewayService.__new__(GeminiGatewayService)

    assert _refuse(plain, "openai") is _SpentAllowance.refusal
    assert _refuse(plain, "anthropic").provider == "anthropic"
    for provider in ("openai", "anthropic"):
        refusal = _refuse(gemini, provider)
        assert refusal.provider == "gemini"
        assert refusal.__cause__ is _SpentAllowance.refusal
        assert refusal.to_payload() == {
            "error": {"code": 402, "message": ALLOWANCE_MESSAGE, "status": "UNKNOWN"}
        }
    # Anything that is not a gateway error passes through untouched.
    with pytest.raises(RuntimeError):
        with gemini._meter_refusals("openai"):
            raise RuntimeError("not a refusal")


def test_every_call_into_the_meter_answers_in_the_route_protocol():
    """A new way into the meter cannot forget the protocol of its route.

    The meter builds each refusal for one protocol. Every call that can
    raise one has to sit inside ``_meter_refusals``.
    """
    import ast
    import inspect

    from preloop.services import openai_gateway

    entries = {"prepare", "prepare_native", "guard_unmetered"}
    guards = {"guard_unmetered_hosted_call"}
    tree = ast.parse(inspect.getsource(openai_gateway))
    guarded: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.With) and any(
            isinstance(item.context_expr, ast.Call)
            and isinstance(item.context_expr.func, ast.Attribute)
            and item.context_expr.func.attr == "_meter_refusals"
            for item in node.items
        ):
            guarded.update(id(inner) for inner in ast.walk(node))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        into_meter = (
            isinstance(function, ast.Attribute)
            and function.attr in entries
            and isinstance(function.value, ast.Name)
            and function.value.id == "meter"
        ) or (isinstance(function, ast.Name) and function.id in guards)
        if into_meter:
            found.append(node.lineno)
            assert id(node) in guarded, f"openai_gateway.py:{node.lineno}"
    assert found, "no call into the meter was found"
