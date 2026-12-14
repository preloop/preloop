"""Public route summaries are independent of credentials and runtime policy."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from preloop.services.model_route import credential_reference, model_route, route_host


def test_reference_is_stable_and_opaque() -> None:
    identifier = uuid4()
    reference = credential_reference(identifier)
    assert reference and reference.startswith("cred-")
    assert str(identifier) not in reference
    assert reference == credential_reference(str(identifier).upper())
    assert reference != credential_reference(uuid4())
    assert credential_reference(None) is None
    assert credential_reference("arbitrary material") is None


def test_openrouter_request_and_preferences() -> None:
    model = SimpleNamespace(
        account_id=uuid4(),
        credentials_secret_id=uuid4(),
        provider_name="custom",
        api_endpoint="https://user:private@OpenRouter.ai:443/private?key=private#private",
        model_identifier="openrouter/vendor/model",
        model_parameters={
            "provider": {"only": ["provider-a"], "allow_fallbacks": False},
            "private": True,
        },
    )
    route = model_route(model)
    assert route.requested_model == "vendor/model"
    assert route.endpoint_host == "openrouter.ai"
    assert route.credential_source == "account"
    assert route.openrouter_preferences == model.model_parameters["provider"]
    assert "private" not in route.model_dump_json()
    assert str(model.credentials_secret_id) not in route.model_dump_json()
    model.model_identifier = "openrouter/auto"
    model.model_parameters = {}
    assert model_route(model).requested_model == "openrouter/auto"
    assert model_route(model).openrouter_preferences == {}
    model.model_parameters = {"provider": {"private": True}}
    assert model_route(model).openrouter_preferences is None


def test_managed_route_hides_operator_policy_and_private_endpoint() -> None:
    model = SimpleNamespace(
        account_id=None,
        credentials_secret_id=uuid4(),
        provider_name="openrouter",
        model_identifier="vendor/model",
        api_endpoint="https://private.example/api",
        model_parameters={"provider": {"only": ["private"]}},
    )
    route = model_route(model)
    assert route.credential_source == "managed"
    assert route.credential_reference == credential_reference(
        model.credentials_secret_id
    )
    assert "private" not in route.model_dump_json()
    assert route.endpoint_host is None
    model.provider_name = "deepseek"
    model.api_endpoint = "https://api.deepseek.com/v1"
    assert route_host(model) == "api.deepseek.com"


@pytest.mark.parametrize(
    "endpoint",
    ["https://[bad", "file:///private", "https://bad%20host", "https://host:bad"],
)
def test_invalid_endpoint(endpoint: str) -> None:
    assert (
        route_host(SimpleNamespace(account_id=uuid4(), api_endpoint=endpoint)) is None
    )
