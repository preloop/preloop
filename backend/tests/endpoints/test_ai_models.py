from tests.credential_fixtures import ai_model_with_secret

import uuid
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from preloop.api.endpoints import ai_models
from preloop.models import models
from preloop.models.crud import crud_ai_model
from preloop.schemas.ai_model import (
    AIModelCreate,
    AIModelRead,
    AIModelUpdate,
    AvailableModelsResponse,
)
from preloop.models.models.account import Account
from preloop.models.models.user import User
from preloop.schemas.ai_model_pricing import AIModelPrice, AIModelPricingResponse
from preloop.services.ai_model_pricing import (
    PriceFetchUnavailableError,
    PriceFetchUnsupportedError,
)

from tests.conftest import maybe_await


@pytest.fixture
def mock_account(mocker: MockerFixture) -> Account:
    """Provides a mock Account object for testing."""
    account = MagicMock(spec=Account)
    account.id = uuid.uuid4()
    account.account_id = uuid.uuid4()
    account.email = "test@example.com"
    return account


@pytest.mark.asyncio
async def test_create_ai_model(mock_account: Account, mocker: MockerFixture):
    """Tests that an AI model is created correctly."""
    # Arrange
    ai_model_in = AIModelCreate(
        name="Test AI Model",
        description="A test AI model",
        provider_name="openai",
        model_identifier="gpt-5.4",
        api_key="test_key",
    )

    mock_crud_ai_model = mocker.patch(
        "preloop.api.endpoints.ai_models.crud_ai_model",
        new_callable=MagicMock,
    )
    mock_crud_ai_model.create_with_account.return_value = AIModelRead(
        id=uuid.uuid4(),
        name=ai_model_in.name,
        description=ai_model_in.description,
        provider_name=ai_model_in.provider_name,
        model_identifier=ai_model_in.model_identifier,
        api_endpoint=ai_model_in.api_endpoint,
        is_default=False,
        model_parameters=None,
        meta_data=None,
        account_id=str(mock_account.id),
        credentials_secret_id=uuid.uuid4(),
        credentials_backend_type="local_encrypted",
        has_api_key=True,
    )

    # Act
    result = await maybe_await(
        ai_models.create_ai_model(
            db=MagicMock(),
            ai_model_in=ai_model_in,
            current_user=mock_account,
        )
    )

    # Assert
    assert result.name == ai_model_in.name
    mock_crud_ai_model.create_with_account.assert_called_once_with(
        db=mocker.ANY,
        obj_in=ai_model_in.model_dump(),
        account_id=mock_account.account_id,
    )


@pytest.mark.asyncio
async def test_list_ai_models(mock_account: Account, mocker: MockerFixture):
    """Tests that AI models are listed correctly."""
    # Arrange
    mock_crud_ai_model = mocker.patch(
        "preloop.api.endpoints.ai_models.crud_ai_model",
        new_callable=MagicMock,
    )
    mock_crud_ai_model.get_selectable_for_account.return_value = []

    # Act
    result = await maybe_await(
        ai_models.list_ai_models(db=MagicMock(), current_user=mock_account)
    )

    # Assert
    assert isinstance(result, list)
    mock_crud_ai_model.get_selectable_for_account.assert_called_once_with(
        db=mocker.ANY, account_id=mock_account.account_id, include_built_in=False
    )


@pytest.mark.asyncio
async def test_get_ai_model(mock_account: Account, mocker: MockerFixture):
    """Tests that a single AI model is read correctly."""
    # Arrange
    model_id = uuid.uuid4()
    mock_crud_ai_model = mocker.patch(
        "preloop.api.endpoints.ai_models.crud_ai_model",
        new_callable=MagicMock,
    )
    mock_db_model = MagicMock()
    mock_db_model.provider_name = "openrouter"
    mock_db_model.model_identifier = "vendor/model"
    mock_db_model.api_endpoint = None
    mock_db_model.model_parameters = {}
    mock_db_model.credentials_secret_id = uuid.uuid4()
    mock_db_model.account_id = mock_account.account_id
    mock_crud_ai_model.get.return_value = mock_db_model

    # Act
    result = await maybe_await(
        ai_models.get_ai_model(
            db=MagicMock(), model_id=model_id, current_user=mock_account
        )
    )

    # Assert
    assert result == mock_db_model
    assert result.route.endpoint_host == "openrouter.ai"
    assert result.route.credential_source == "account"
    mock_crud_ai_model.get.assert_called_once_with(db=mocker.ANY, id=model_id)


@pytest.mark.asyncio
async def test_update_ai_model(mock_account: Account, mocker: MockerFixture):
    """Tests that an AI model is updated correctly."""
    # Arrange
    model_id = uuid.uuid4()
    ai_model_update = AIModelUpdate(name="Updated Model Name")
    mock_crud_ai_model = mocker.patch(
        "preloop.api.endpoints.ai_models.crud_ai_model",
        new_callable=MagicMock,
    )
    mock_ai_model = MagicMock(account_id=mock_account.account_id)
    mock_crud_ai_model.get.return_value = mock_ai_model
    mock_crud_ai_model.update.return_value = AIModelRead(
        id=model_id,
        name=ai_model_update.name,
        description="A test AI model",
        provider_name="openai",
        model_identifier="gpt-5.4",
        api_endpoint=None,
        is_default=False,
        model_parameters=None,
        meta_data=None,
        account_id=str(mock_account.account_id),
        credentials_secret_id=uuid.uuid4(),
        credentials_backend_type="local_encrypted",
        has_api_key=True,
    )

    # Act
    result = await maybe_await(
        ai_models.update_ai_model(
            db=MagicMock(),
            model_id=model_id,
            ai_model_in=ai_model_update,
            current_user=mock_account,
        )
    )

    # Assert
    assert result.name == ai_model_update.name
    mock_crud_ai_model.get.assert_called_once_with(db=mocker.ANY, id=model_id)
    mock_crud_ai_model.update.assert_called_once_with(
        db=mocker.ANY,
        db_obj=mock_ai_model,
        obj_in=ai_model_update.model_dump(exclude_unset=True),
    )


@pytest.mark.asyncio
async def test_update_ai_model_repoint_foreign_secret_is_400(
    mock_account: Account, mocker: MockerFixture
):
    """Cross-account secret reuse is a 400, not a silent no-op."""
    model_id = uuid.uuid4()
    ai_model_update = AIModelUpdate(credentials_secret_id=uuid.uuid4())
    mock_crud_ai_model = mocker.patch(
        "preloop.api.endpoints.ai_models.crud_ai_model",
        new_callable=MagicMock,
    )
    mock_ai_model = MagicMock(account_id=mock_account.account_id)
    mock_crud_ai_model.get.return_value = mock_ai_model
    mock_crud_ai_model.update.side_effect = ValueError(
        "Referenced credential secret belongs to a different account"
    )

    with pytest.raises(HTTPException) as exc_info:
        await maybe_await(
            ai_models.update_ai_model(
                db=MagicMock(),
                model_id=model_id,
                ai_model_in=ai_model_update,
                current_user=mock_account,
            )
        )

    assert exc_info.value.status_code == 400
    assert "different account" in str(exc_info.value.detail)


@pytest.mark.asyncio
async def test_delete_ai_model(
    db_session: Session, test_user: models.User, mocker: MockerFixture
) -> None:
    """An unused model in the caller's account can be removed."""
    # Arrange
    model_id = uuid.uuid4()
    mock_crud_ai_model = mocker.patch(
        "preloop.api.endpoints.ai_models.crud_ai_model",
        new_callable=MagicMock,
    )
    mock_crud_ai_model.get.return_value = models.AIModel(
        id=model_id, account_id=test_user.account_id, model_identifier="example"
    )

    from preloop.models.crud import crud_flow

    dependency = mocker.spy(crud_flow, "has_unsupported_dependency")

    # Act
    response = await maybe_await(
        ai_models.delete_ai_model(
            db=db_session, model_id=model_id, current_user=test_user
        )
    )

    # Assert
    dependency.assert_any_call(
        db_session,
        account_id=test_user.account_id,
        model_ids={str(model_id)},
        fallback_keys={str(model_id)},
    )
    dependency.assert_any_call(
        db_session, account_id=test_user.account_id, fallback_keys={"example"}
    )
    assert response.status_code == 204
    mock_crud_ai_model.get.assert_called_once_with(db=db_session, id=model_id)
    mock_crud_ai_model.remove.assert_called_once_with(db=db_session, id=model_id)


def test_available_models_post_route_declares_provenance_response_model():
    """The POST discovery route publishes {models, source, error}."""
    route = next(
        r
        for r in ai_models.router.routes
        if r.path == "/ai-models/providers/{provider}/available-models"
        and "POST" in r.methods
    )
    assert route.response_model is AvailableModelsResponse


def test_available_models_response_defaults_and_shape():
    response = AvailableModelsResponse(models=["kimi-k3"], source="live")
    dumped = response.model_dump()
    assert dumped == {
        "models": ["kimi-k3"],
        "source": "live",
        "error": None,
        "warnings": [],
    }


def test_available_models_response_rejects_unknown_source():
    with pytest.raises(ValidationError):
        AvailableModelsResponse(models=[], source="hardcoded")


def test_ai_model_schema_rejects_mixed_inline_and_external_credentials():
    """Schema validation should reject mixing api_key with external secret fields."""
    with pytest.raises(ValidationError) as create_error:
        AIModelCreate(
            name="Mixed Credentials Model",
            provider_name="openai",
            model_identifier="gpt-5.4",
            api_key="inline-key",
            credentials_backend_type="vault_kv_v2",
            credentials_external_ref="providers/openai/team-a",
        )

    with pytest.raises(ValidationError) as update_error:
        AIModelUpdate(
            api_key="inline-key",
            credentials_backend_type="vault_kv_v2",
            credentials_external_ref="providers/openai/team-a",
        )

    assert "api_key cannot be combined with other credential fields" in str(
        create_error.value
    )
    assert "api_key cannot be combined with other credential fields" in str(
        update_error.value
    )


def test_ai_model_schema_accepts_reused_credentials_secret_id():
    """Reusing an existing secret is the supported multi-model-per-key path."""
    secret_id = uuid.uuid4()

    model = AIModelCreate(
        name="Claude Haiku",
        provider_name="anthropic",
        model_identifier="claude-haiku-4-5",
        credentials_secret_id=secret_id,
    )

    assert model.credentials_secret_id == secret_id
    assert model.api_key is None

    update = AIModelUpdate(credentials_secret_id=secret_id)
    assert update.credentials_secret_id == secret_id
    assert update.model_dump(exclude_unset=True)["credentials_secret_id"] == secret_id


@pytest.mark.parametrize(
    "extra",
    [
        {"api_key": "inline-key"},
        {"credential_type": "oauth_openai_codex", "credential_payload": {}},
        {
            "credentials_backend_type": "vault_kv_v2",
            "credentials_external_ref": "providers/anthropic/team-a",
        },
    ],
)
def test_ai_model_schema_rejects_secret_reuse_with_new_credentials(extra):
    """Reusing a secret and supplying new credential material is contradictory."""
    with pytest.raises(ValidationError) as error:
        AIModelCreate(
            name="Confused Model",
            provider_name="anthropic",
            model_identifier="claude-haiku-4-5",
            credentials_secret_id=uuid.uuid4(),
            **extra,
        )

    expected = (
        "invalid credential_payload"
        if extra.get("credential_type") == "oauth_openai_codex"
        else "credentials_secret_id cannot be combined with new credential material"
    )
    assert expected in str(error.value)


@pytest.mark.parametrize(
    "extra",
    [
        {"api_key": "inline-key"},
        {"credential_type": "oauth_openai_codex", "credential_payload": {}},
        {
            "credentials_backend_type": "vault_kv_v2",
            "credentials_external_ref": "providers/anthropic/team-a",
        },
    ],
)
def test_ai_model_update_schema_rejects_secret_repoint_with_new_credentials(extra):
    """Repointing a secret and supplying new credential material is contradictory."""
    with pytest.raises(ValidationError) as error:
        AIModelUpdate(
            credentials_secret_id=uuid.uuid4(),
            **extra,
        )

    expected = (
        "invalid credential_payload"
        if extra.get("credential_type") == "oauth_openai_codex"
        else "credentials_secret_id cannot be combined with new credential material"
    )
    assert expected in str(error.value)


@pytest.mark.asyncio
async def test_fetch_provider_models_500_does_not_leak_exception_text(
    mocker: MockerFixture,
):
    """Regression: an unexpected exception in _fetch_provider_models must
    return a fixed 500 message, never the raw exception text, which can
    contain endpoint URLs or key material."""
    from fastapi import HTTPException

    secret_detail = "Connection to https://api.example.com?key=sk-SUPERSECRET failed"

    mocker.patch(
        "preloop.api.endpoints.ai_models.get_available_models_for_provider",
        side_effect=RuntimeError(secret_detail),
    )

    with pytest.raises(HTTPException) as exc_info:
        await ai_models._fetch_provider_models(
            provider="openai",
            api_key="test-key",
            model_kind="llm",
            api_endpoint=None,
        )

    http_exc = exc_info.value
    assert http_exc.status_code == 500
    assert secret_detail not in http_exc.detail
    assert "Check server logs for details" in http_exc.detail


@pytest.mark.asyncio
async def test_fetch_provider_models_validation_error_is_400():
    """An SSRF-blocked or otherwise invalid api_endpoint is a bad request,
    not an authentication failure: it must map to 400, not 401."""
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        await ai_models._fetch_provider_models(
            provider="openai-compatible",
            api_key="sk-SUPERSECRET-KEY",
            model_kind="llm",
            api_endpoint="http://169.254.169.254/latest/meta-data",
        )

    http_exc = exc_info.value
    assert http_exc.status_code == 400
    assert "link-local" in http_exc.detail
    assert "sk-SUPERSECRET-KEY" not in http_exc.detail


@pytest.mark.asyncio
async def test_fetch_provider_models_auth_error_is_400(mocker: MockerFixture):
    """A provider-rejected key is invalid configuration, not console-session expiry."""
    from fastapi import HTTPException

    from preloop.services.ai_model_provider import ProviderAuthError

    mocker.patch(
        "preloop.api.endpoints.ai_models.get_available_models_for_provider",
        side_effect=ProviderAuthError(
            "Invalid OpenAI API key. Please check your API key and try again."
        ),
    )

    with pytest.raises(HTTPException) as exc_info:
        await ai_models._fetch_provider_models(
            provider="openai",
            api_key="sk-SUPERSECRET-KEY",
            model_kind="llm",
            api_endpoint=None,
        )

    http_exc = exc_info.value
    assert http_exc.status_code == 400
    assert "Invalid OpenAI API key" in http_exc.detail
    assert "sk-SUPERSECRET-KEY" not in http_exc.detail


@pytest.mark.asyncio
async def test_fetch_provider_models_bare_value_error_is_400(mocker: MockerFixture):
    """Regression: an unexpected internal ValueError used to be mislabeled as
    401 unauthorized. Validation (400) is the safer default."""
    from fastapi import HTTPException

    mocker.patch(
        "preloop.api.endpoints.ai_models.get_available_models_for_provider",
        side_effect=ValueError("some internal invariant broke"),
    )

    with pytest.raises(HTTPException) as exc_info:
        await ai_models._fetch_provider_models(
            provider="openai",
            api_key="sk-SUPERSECRET-KEY",
            model_kind="llm",
            api_endpoint=None,
        )

    http_exc = exc_info.value
    assert http_exc.status_code == 400
    assert "sk-SUPERSECRET-KEY" not in http_exc.detail


@pytest.mark.asyncio
async def test_fetch_provider_models_forwards_aws_credentials(
    mocker: MockerFixture,
):
    """Bedrock discovery forwards AWS credential fields to the service layer."""
    from fastapi import HTTPException

    from preloop.schemas.ai_model import AvailableModelsRequest

    mock = mocker.patch(
        "preloop.api.endpoints.ai_models.get_available_models_for_provider",
        side_effect=ValueError("stop here"),
    )
    request_in = AvailableModelsRequest(
        model_kind="llm",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="shhh",
        aws_session_token="tok",
        aws_region_name="eu-west-1",
    )

    with pytest.raises(HTTPException):
        await ai_models._fetch_provider_models(
            provider="bedrock",
            api_key=None,
            model_kind="llm",
            api_endpoint=None,
            aws_auth=ai_models._aws_auth_from_request(request_in),
        )

    assert mock.call_args.kwargs["aws_auth"] == {
        "aws_access_key_id": "AKIAIOSFODNN7EXAMPLE",
        "aws_secret_access_key": "shhh",
        "aws_session_token": "tok",
        "aws_region_name": "eu-west-1",
    }


def test_available_models_request_masks_aws_secrets():
    """AWS credential material never survives serialization (logs, traces)."""
    from preloop.schemas.ai_model import AvailableModelsRequest

    request_in = AvailableModelsRequest(
        api_key="sk-live-key",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="shhh",
        aws_session_token="tok",
    )
    dumped = request_in.model_dump()
    assert dumped["api_key"] == "***"
    serialized = request_in.model_dump_json()
    assert "AKIAIOSFODNN7EXAMPLE" not in serialized
    assert "shhh" not in serialized
    assert '"***"' in serialized


@pytest.mark.asyncio
async def test_sync_ai_model_catalog_endpoint_maps_service_results(
    mock_account: Account, mocker: MockerFixture
):
    """The sync endpoint forwards the provider filter / dry_run flag to the
    service and maps its per-provider results into the response schema."""
    from preloop.schemas.ai_model import AIModelCatalogSyncRequest
    from preloop.services.ai_model_catalog_sync import (
        CatalogSyncSummary,
        ProviderCatalogSyncResult,
    )

    mock_sync = mocker.patch(
        "preloop.api.endpoints.ai_models.sync_account_model_catalog",
        return_value=CatalogSyncSummary(
            providers=[
                ProviderCatalogSyncResult(
                    provider="anthropic",
                    source="live",
                    discovered=3,
                    added=["anthropic/claude-fable-5-1-20260901"],
                    skipped_existing=2,
                )
            ],
            dry_run=True,
        ),
    )

    result = await maybe_await(
        ai_models.sync_ai_model_catalog(
            request=MagicMock(),
            request_in=AIModelCatalogSyncRequest(provider="anthropic", dry_run=True),
            db=MagicMock(),
            current_user=mock_account,
        )
    )

    assert result.dry_run is True
    assert result.providers[0].provider == "anthropic"
    assert result.providers[0].added == ["anthropic/claude-fable-5-1-20260901"]
    assert result.providers[0].skipped_existing == 2
    kwargs = mock_sync.call_args.kwargs
    assert kwargs["provider"] == "anthropic"
    assert kwargs["dry_run"] is True


@pytest.mark.asyncio
async def test_available_models_on_subscription_oauth_model_never_calls_provider(
    mock_account: Account, mocker: MockerFixture
):
    """Founder repro: fetching available models on a Claude Code
    subscription-OAuth model must not 401 with an API-key error. The server
    never initiates provider calls with a principal-bound OAuth token
    (Anthropic fingerprints Claude Code OAuth traffic and can invalidate the
    subscription); it answers from the account catalog with an honest
    fallback reason instead."""
    from preloop.schemas.ai_model import AvailableModelsRequest

    oauth_model = MagicMock()
    oauth_model.provider_name = "anthropic"
    oauth_model.api_endpoint = ""
    oauth_model.is_principal_bound_oauth = True

    catalog_sibling = MagicMock()
    catalog_sibling.provider_name = "anthropic"
    catalog_sibling.model_identifier = "claude-fable-5-20260415"
    other_provider = MagicMock()
    other_provider.provider_name = "openai"
    other_provider.model_identifier = "gpt-5.4"

    mock_crud = mocker.patch(
        "preloop.api.endpoints.ai_models.crud_ai_model", new_callable=MagicMock
    )
    mock_crud.get_for_account.return_value = oauth_model
    mock_crud.get_by_account.return_value = [catalog_sibling, other_provider]
    mock_discovery = mocker.patch(
        "preloop.api.endpoints.ai_models.get_available_models_for_provider"
    )

    result = await maybe_await(
        ai_models.list_provider_available_models(
            provider="anthropic",
            request_in=AvailableModelsRequest(ai_model_id=uuid.uuid4()),
            db=MagicMock(),
            current_user=mock_account,
        )
    )

    assert result.source == "fallback"
    assert result.error == "subscription_oauth"
    assert result.models == ["claude-fable-5-20260415"]
    # The hard constraint: no upstream call, and the OAuth secret is never
    # even decrypted for listing.
    mock_discovery.assert_not_called()
    mock_crud.resolve_listing_secret.assert_not_called()


@pytest.mark.asyncio
async def test_available_models_typed_key_wins_over_subscription_oauth_model(
    mock_account: Account, mocker: MockerFixture
):
    """A user-typed API key on an OAuth model's edit form still lists live:
    the constraint covers the stored OAuth token, not explicit keys."""
    from preloop.schemas.ai_model import AvailableModelsRequest
    from preloop.services.ai_model_provider import ModelDiscoveryResult

    oauth_model = MagicMock()
    oauth_model.provider_name = "anthropic"
    oauth_model.api_endpoint = ""
    oauth_model.is_principal_bound_oauth = True

    mock_crud = mocker.patch(
        "preloop.api.endpoints.ai_models.crud_ai_model", new_callable=MagicMock
    )
    mock_crud.get_for_account.return_value = oauth_model
    mock_discovery = mocker.patch(
        "preloop.api.endpoints.ai_models.get_available_models_for_provider",
        return_value=ModelDiscoveryResult(
            models=["claude-fable-5-1-20260901"], source="live"
        ),
    )

    result = await maybe_await(
        ai_models.list_provider_available_models(
            provider="anthropic",
            request_in=AvailableModelsRequest(
                ai_model_id=uuid.uuid4(), api_key="sk-ant-typed"
            ),
            db=MagicMock(),
            current_user=mock_account,
        )
    )

    assert result.source == "live"
    assert result.models == ["claude-fable-5-1-20260901"]
    assert mock_discovery.call_args.args[1] == "sk-ant-typed"
    mock_crud.resolve_listing_secret.assert_not_called()


@pytest.mark.asyncio
async def test_get_ai_model_pricing_returns_the_effective_price(
    mock_account: Account, mocker: MockerFixture
):
    """The pricing endpoint answers for the account's own model only."""
    model_id = uuid.uuid4()
    db_model = MagicMock()
    db_model.id = model_id
    db_model.account_id = mock_account.account_id
    mock_crud = mocker.patch(
        "preloop.api.endpoints.ai_models.crud_ai_model", new_callable=MagicMock
    )
    mock_crud.get.return_value = db_model
    resolved = AIModelPricingResponse(
        ai_model_id=str(model_id),
        source="catalog",
        price=AIModelPrice(input_per_1m=3.0, output_per_1m=15.0),
        catalog_key="openrouter/anthropic/claude-sonnet-4",
        fetch_supported=True,
        fetch_provider_label="OpenRouter",
    )
    mocker.patch(
        "preloop.api.endpoints.ai_models.get_effective_pricing", return_value=resolved
    )

    result = await maybe_await(
        ai_models.get_ai_model_pricing(
            model_id=model_id, db=MagicMock(), current_user=mock_account
        )
    )

    assert result.source == "catalog"
    assert result.price.input_per_1m == 3.0


@pytest.mark.asyncio
async def test_fetch_ai_model_pricing_maps_provider_failures(
    mock_account: Account, mocker: MockerFixture
):
    """A provider with no price list is a 400; one that cannot answer is a 502."""
    model_id = uuid.uuid4()
    db_model = MagicMock()
    db_model.id = model_id
    db_model.account_id = mock_account.account_id
    mock_crud = mocker.patch(
        "preloop.api.endpoints.ai_models.crud_ai_model", new_callable=MagicMock
    )
    mock_crud.get.return_value = db_model

    mocker.patch(
        "preloop.api.endpoints.ai_models.fetch_provider_pricing",
        side_effect=PriceFetchUnsupportedError("Anthropic does not publish prices"),
    )
    with pytest.raises(HTTPException) as unsupported:
        await maybe_await(
            ai_models.fetch_ai_model_pricing(
                model_id=model_id, db=MagicMock(), current_user=mock_account
            )
        )
    assert unsupported.value.status_code == 400
    assert "Anthropic" in unsupported.value.detail

    mocker.patch(
        "preloop.api.endpoints.ai_models.fetch_provider_pricing",
        side_effect=PriceFetchUnavailableError("price list unreachable"),
    )
    with pytest.raises(HTTPException) as unavailable:
        await maybe_await(
            ai_models.fetch_ai_model_pricing(
                model_id=model_id, db=MagicMock(), current_user=mock_account
            )
        )
    assert unavailable.value.status_code == 502


def test_ai_models_credential_health_and_secret_redaction(mock_account, mocker):
    """GET /api/v1/ai-models and /ai-models/{id} return the five new credential health fields.

    Also asserts that no secret material (access, refresh, encrypted_value,
    external_ref, api_key) appears in any response.
    """
    from datetime import datetime, timezone
    from fastapi.testclient import TestClient
    from preloop.api.app import create_app
    from preloop.models.db.session import get_db_session
    from preloop.api.auth import get_current_active_user
    from preloop.models.models.ai_model import AIModel
    from preloop.models.models.secret_reference import SecretReference

    now = datetime.now(timezone.utc)
    failed_iso = now.isoformat()

    secret_error = SecretReference(
        id=uuid.uuid4(),
        account_id=mock_account.account_id,
        name="Codex Secret Error",
        backend_type="local_encrypted",
        secret_kind="ai_model_credentials",
        status="error",
        encrypted_value="secret-token-payload",
        external_ref="secret/vault/path",
        last_verified_at=now,
        meta_data={
            "credential_type": "oauth_openai_codex",
            "last_refresh_error": "openai refresh failed (status=401, code=invalid_grant)",
            "last_refresh_code": "invalid_grant",
            "last_refresh_status_code": 401,
            "last_refresh_failed_at": failed_iso,
        },
    )

    model_error = AIModel(
        endpoint_type="direct",
        id=uuid.uuid4(),
        account_id=mock_account.account_id,
        name="Codex Model Error",
        provider_name="openai",
        model_identifier="gpt-5.5",
        is_default=False,
        created_at=now,
        updated_at=now,
    )
    model_error.credentials_secret = secret_error

    secret_active = SecretReference(
        id=uuid.uuid4(),
        account_id=mock_account.account_id,
        name="Claude Secret Active",
        backend_type="local_encrypted",
        secret_kind="ai_model_credentials",
        status="active",
        encrypted_value="active-token-payload",
        external_ref="secret/vault/active",
        last_verified_at=now,
        meta_data={
            "credential_type": "oauth_anthropic_claude_code",
        },
    )

    model_active = AIModel(
        endpoint_type="direct",
        id=uuid.uuid4(),
        account_id=mock_account.account_id,
        name="Claude Model Active",
        provider_name="anthropic",
        model_identifier="claude-sonnet-4",
        is_default=False,
        created_at=now,
        updated_at=now,
    )
    model_active.credentials_secret = secret_active

    mock_crud = mocker.patch("preloop.api.endpoints.ai_models.crud_ai_model")
    mock_crud.get_selectable_for_account.return_value = [model_error, model_active]
    mock_crud.get.side_effect = lambda db, id: (
        model_error
        if id == model_error.id
        else (model_active if id == model_active.id else None)
    )

    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: mocker.MagicMock()
    app.dependency_overrides[get_current_active_user] = lambda: mock_account

    client = TestClient(app)

    # 1. GET /api/v1/ai-models
    res_list = client.get("/api/v1/ai-models")
    assert res_list.status_code == 200
    list_json = res_list.json()
    assert len(list_json) == 2

    error_row = next(m for m in list_json if m["id"] == str(model_error.id))
    active_row = next(m for m in list_json if m["id"] == str(model_active.id))

    assert error_row["credentials_status"] == "error"
    assert (
        error_row["credentials_last_error"]
        == "openai refresh failed (status=401, code=invalid_grant)"
    )
    assert error_row["credentials_last_error_code"] == "invalid_grant"
    assert error_row["credentials_last_failed_at"] is not None
    assert error_row["credentials_last_verified_at"] is not None

    assert active_row["credentials_status"] == "active"
    assert active_row["credentials_last_error"] is None
    assert active_row["credentials_last_error_code"] is None
    assert active_row["credentials_last_failed_at"] is None
    assert active_row["credentials_last_verified_at"] is not None

    # 2. GET /api/v1/ai-models/{id} (error)
    res_detail_err = client.get(f"/api/v1/ai-models/{model_error.id}")
    assert res_detail_err.status_code == 200
    detail_err_json = res_detail_err.json()

    assert detail_err_json["credentials_status"] == "error"
    assert (
        detail_err_json["credentials_last_error"]
        == "openai refresh failed (status=401, code=invalid_grant)"
    )
    assert detail_err_json["credentials_last_error_code"] == "invalid_grant"
    assert detail_err_json["credentials_last_failed_at"] is not None
    assert detail_err_json["credentials_last_verified_at"] is not None

    # 3. GET /api/v1/ai-models/{id} (active)
    res_detail_act = client.get(f"/api/v1/ai-models/{model_active.id}")
    assert res_detail_act.status_code == 200
    detail_act_json = res_detail_act.json()

    assert detail_act_json["credentials_status"] == "active"
    assert detail_act_json["credentials_last_error"] is None
    assert detail_act_json["credentials_last_error_code"] is None
    assert detail_act_json["credentials_last_failed_at"] is None
    assert detail_act_json["credentials_last_verified_at"] is not None

    # 4. Assert no secret keys appear in any payload
    forbidden_keys = {"access", "refresh", "encrypted_value", "external_ref", "api_key"}
    for payload in list_json + [detail_err_json, detail_act_json]:
        present = forbidden_keys.intersection(payload.keys())
        assert not present, f"Forbidden keys appeared in response: {present}"


_CODEX_EXPORT_SHAPE = {
    "access": "codex-access",
    "refresh": "codex-refresh",
    "account_id": "chatgpt-account",
    "expires": 1893456000000,
}
_CODEX_AUTH_JSON_SHAPE = {
    "access_token": "codex-access",
    "refresh_token": "codex-refresh",
    "id_token": "codex-id",
    "account_id": "chatgpt-account",
}


def _credential_payload_client(mock_account, mocker: MockerFixture):
    """Build a TestClient with the model CRUD and secret service mocked.

    Returns the client, the mocked endpoint CRUD, the mocked secret service
    the real CRUD would write through, and an existing model for PUT.
    """
    from fastapi.testclient import TestClient

    from preloop.api.app import create_app
    from preloop.api.auth import get_current_active_user
    from preloop.models.db.session import get_db_session

    existing = AIModelRead(
        id=uuid.uuid4(),
        name="Codex",
        provider_name="openai-codex",
        model_identifier="gpt-5.5",
        account_id=str(mock_account.account_id),
        credentials_secret_id=uuid.uuid4(),
        credential_type="oauth_openai_codex",
        credentials_status="active",
        has_api_key=True,
    )
    mock_crud = mocker.patch("preloop.api.endpoints.ai_models.crud_ai_model")
    mock_crud.get.return_value = mocker.MagicMock(
        id=existing.id, account_id=mock_account.account_id
    )
    mock_crud.create_with_account.return_value = existing
    mock_crud.update.return_value = existing
    secret_service = mocker.MagicMock()
    mocker.patch(
        "preloop.models.crud.ai_model.get_secret_service",
        return_value=secret_service,
    )

    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: mocker.MagicMock()
    app.dependency_overrides[get_current_active_user] = lambda: mock_account
    return TestClient(app), mock_crud, secret_service, existing


def _create_body(payload: dict) -> dict:
    return {
        "name": "Codex",
        "provider_name": "openai-codex",
        "model_identifier": "gpt-5.5",
        "credential_type": "oauth_openai_codex",
        "credential_payload": payload,
    }


def _assert_payload_422(response, *fragments: str) -> None:
    assert response.status_code == 422, response.text
    messages = " ".join(item["msg"] for item in response.json()["detail"])
    assert "invalid credential_payload for oauth_openai_codex" in messages
    for fragment in fragments:
        assert fragment in messages


def test_post_ai_model_rejects_auth_json_key_names_without_storing(
    mock_account, mocker: MockerFixture
):
    """POST with Codex's own auth.json names is a 422 and writes nothing."""
    client, crud, secrets, _ = _credential_payload_client(mock_account, mocker)

    response = client.post(
        "/api/v1/ai-models", json=_create_body(_CODEX_AUTH_JSON_SHAPE)
    )

    _assert_payload_422(
        response,
        "missing keys: access, refresh, expires",
        "unexpected key 'access_token': use 'access'",
        "unexpected key 'refresh_token': use 'refresh'",
    )
    crud.create_with_account.assert_not_called()
    secrets.create_local_secret_reference.assert_not_called()


def test_put_ai_model_rejects_incomplete_payload_without_touching_secret(
    mock_account, mocker: MockerFixture
):
    """The reproduced case: PUT used to answer 200 and mark the model active."""
    client, crud, secrets, existing = _credential_payload_client(mock_account, mocker)

    response = client.put(
        f"/api/v1/ai-models/{existing.id}",
        json={
            "credential_type": "oauth_openai_codex",
            "credential_payload": _CODEX_AUTH_JSON_SHAPE,
        },
    )

    _assert_payload_422(response, "missing keys: access, refresh, expires")
    crud.update.assert_not_called()
    secrets.create_local_secret_reference.assert_not_called()


def test_put_ai_model_rejects_expires_in_seconds(mock_account, mocker: MockerFixture):
    client, crud, _, existing = _credential_payload_client(mock_account, mocker)

    response = client.put(
        f"/api/v1/ai-models/{existing.id}",
        json={
            "credential_type": "oauth_openai_codex",
            "credential_payload": dict(_CODEX_EXPORT_SHAPE, expires=1893456000),
        },
    )

    _assert_payload_422(response, "expires looks like epoch seconds")
    crud.update.assert_not_called()


def test_post_ai_model_accepts_export_shape(mock_account, mocker: MockerFixture):
    client, crud, _, _ = _credential_payload_client(mock_account, mocker)

    response = client.post(
        "/api/v1/ai-models", json=_create_body(dict(_CODEX_EXPORT_SHAPE))
    )

    assert response.status_code == 201, response.text
    _, kwargs = crud.create_with_account.call_args
    assert kwargs["obj_in"]["credential_payload"] == _CODEX_EXPORT_SHAPE


def test_put_ai_model_accepts_export_shape(mock_account, mocker: MockerFixture):
    client, crud, _, existing = _credential_payload_client(mock_account, mocker)

    response = client.put(
        f"/api/v1/ai-models/{existing.id}",
        json={
            "credential_type": "oauth_openai_codex",
            "credential_payload": dict(_CODEX_EXPORT_SHAPE),
        },
    )

    assert response.status_code == 200, response.text
    _, kwargs = crud.update.call_args
    assert kwargs["obj_in"]["credential_payload"] == _CODEX_EXPORT_SHAPE


def test_bedrock_api_key_listing_inputs_are_redacted_and_restored() -> None:
    import json
    from types import SimpleNamespace
    from preloop.schemas.ai_model import AvailableModelsRequest

    request_in = AvailableModelsRequest(
        aws_bearer_token_bedrock="synthetic-bedrock-key", aws_region_name="us-east-1"
    )
    assert "synthetic-bedrock-key" not in repr(request_in)
    assert "synthetic-bedrock-key" not in request_in.model_dump_json()
    assert ai_models._aws_auth_from_request(request_in) == {
        "aws_bearer_token_bedrock": "synthetic-bedrock-key",
        "aws_region_name": "us-east-1",
    }
    model = SimpleNamespace(meta_data={"provider_runtime": {"region": "us-east-1"}})
    assert ai_models._aws_auth_from_stored_bedrock_secret(
        json.dumps({"aws_bearer_token_bedrock": "synthetic-bedrock-key"}), model
    ) == {
        "aws_bearer_token_bedrock": "synthetic-bedrock-key",
        "aws_region_name": "us-east-1",
    }


# --- Codex upstream WebSocket per-model override (#1524) ---


def _codex_db_model(meta=None, provider="openai-codex"):
    return MagicMock(provider_name=provider, meta_data=meta)


def test_codex_ws_override_set_merges_into_stored_meta_data():
    stored = {"gateway": {"enabled": True, "model_alias": "gpt-6.1-sol-gm"}}
    out = ai_models._apply_codex_ws_override(
        _codex_db_model(stored), {"codex_upstream_websocket": True}
    )
    assert out == {
        "meta_data": {
            "gateway": {"enabled": True, "model_alias": "gpt-6.1-sol-gm"},
            "codex_upstream_websocket": True,
        }
    }
    assert "codex_upstream_websocket" not in stored  # stored dict not mutated


def test_codex_ws_override_false_and_unset():
    model = _codex_db_model({"gateway": {}, "codex_upstream_websocket": True})
    out = ai_models._apply_codex_ws_override(model, {"codex_upstream_websocket": False})
    assert out["meta_data"]["codex_upstream_websocket"] is False
    out = ai_models._apply_codex_ws_override(model, {"codex_upstream_websocket": None})
    assert out["meta_data"] == {"gateway": {}}


def test_codex_ws_override_merges_with_request_meta_data():
    out = ai_models._apply_codex_ws_override(
        _codex_db_model({"old": 1}),
        {"meta_data": {"new": 2}, "codex_upstream_websocket": True},
    )
    assert out["meta_data"] == {"new": 2, "codex_upstream_websocket": True}


def test_codex_ws_override_rejected_for_non_codex_models():
    with pytest.raises(HTTPException) as exc:
        ai_models._apply_codex_ws_override(
            _codex_db_model({}, provider="openai"), {"codex_upstream_websocket": True}
        )
    assert exc.value.status_code == 400


def test_put_ai_model_sets_and_clears_codex_ws_override(
    mock_account, mocker: MockerFixture
):
    client, crud, _, existing = _credential_payload_client(mock_account, mocker)
    crud.get.return_value = mocker.MagicMock(
        id=existing.id,
        account_id=mock_account.account_id,
        provider_name="openai-codex",
        meta_data={"gateway": {"enabled": True, "model_alias": "gpt-6.1-sol-gm"}},
    )

    response = client.put(
        f"/api/v1/ai-models/{existing.id}", json={"codex_upstream_websocket": True}
    )
    assert response.status_code == 200, response.text
    _, kwargs = crud.update.call_args
    assert kwargs["obj_in"] == {
        "meta_data": {
            "gateway": {"enabled": True, "model_alias": "gpt-6.1-sol-gm"},
            "codex_upstream_websocket": True,
        }
    }

    response = client.put(
        f"/api/v1/ai-models/{existing.id}", json={"codex_upstream_websocket": None}
    )
    assert response.status_code == 200, response.text
    _, kwargs = crud.update.call_args
    assert "codex_upstream_websocket" not in kwargs["obj_in"]["meta_data"]


def test_put_ai_model_rejects_codex_ws_override_on_non_codex_model(
    mock_account, mocker: MockerFixture
):
    client, crud, _, existing = _credential_payload_client(mock_account, mocker)
    crud.get.return_value = mocker.MagicMock(
        id=existing.id,
        account_id=mock_account.account_id,
        provider_name="openai",
        meta_data={"gateway": {"enabled": True}},
    )

    response = client.put(
        f"/api/v1/ai-models/{existing.id}", json={"codex_upstream_websocket": True}
    )

    assert response.status_code == 400, response.text
    assert "openai-codex" in response.json()["detail"]
    crud.update.assert_not_called()


@pytest.fixture
def built_in_model() -> models.AIModel:
    """A system model with private operator routing metadata."""

    return ai_model_with_secret(
        endpoint_type="direct",
        id=uuid.uuid4(),
        name="DeepSeek V4.1 Flash",
        description="Preloop hosted model",
        provider_name="qwen",
        model_identifier="deepseek-v4.1-flash",
        account_id=None,
        is_default=True,
        api_key="private-operator-key",
        api_endpoint="https://operator.example.com/v1",
        credentials_secret_id=uuid.uuid4(),
        meta_data={
            "gateway": {"enabled": True, "model_alias": "example/operator-model"},
            "provider_runtime": {"private_key": "private-routing-data"},
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_builtin_catalog_uses_hosted_capability(
    mock_account: Account,
    mocker: MockerFixture,
    built_in_model: models.AIModel,
    enabled: bool,
) -> None:
    """Discovery follows the deployment capability, independent of account plan."""
    mocker.patch(
        "preloop.api.endpoints.ai_models.built_in_models_enabled", return_value=enabled
    )
    crud = mocker.patch("preloop.api.endpoints.ai_models.crud_ai_model")
    crud.get_selectable_for_account.return_value = [built_in_model] if enabled else []
    result = await maybe_await(
        ai_models.list_ai_models(db=MagicMock(), current_user=mock_account)
    )
    crud.get_selectable_for_account.assert_called_once_with(
        db=mocker.ANY, account_id=mock_account.account_id, include_built_in=enabled
    )
    assert len(result) == int(enabled)
    if enabled:
        public = result[0].model_dump()
        assert public["is_built_in"] is True
        assert public["has_api_key"] is True
        assert public["supports_server_side_generation"] is True
        assert public["credentials_secret_id"] is None
        assert public["api_endpoint"] is None
        assert "private-operator-key" not in str(public)
        assert "private-routing-data" not in str(public)


@pytest.mark.asyncio
async def test_builtin_read_does_not_allow_mutations(
    mock_account: Account, mocker: MockerFixture, built_in_model: models.AIModel
) -> None:
    """A model visible to all Cloud accounts is never owned by those accounts."""
    mocker.patch(
        "preloop.api.endpoints.ai_models.built_in_models_enabled", return_value=True
    )
    crud = mocker.patch("preloop.api.endpoints.ai_models.crud_ai_model")
    crud.get.return_value = built_in_model
    result = await maybe_await(
        ai_models.get_ai_model(
            model_id=built_in_model.id, db=MagicMock(), current_user=mock_account
        )
    )
    assert result.is_built_in
    assert result.route.credential_source == "managed"
    assert result.route.openrouter_preferences is None
    for operation in (
        lambda: ai_models.update_ai_model(
            model_id=built_in_model.id,
            ai_model_in=AIModelUpdate(name="Changed"),
            db=MagicMock(),
            current_user=mock_account,
        ),
        lambda: ai_models.delete_ai_model(
            model_id=built_in_model.id,
            db=MagicMock(),
            current_user=mock_account,
        ),
        lambda: ai_models.export_ai_model_credentials(
            model_id=built_in_model.id,
            db=MagicMock(),
            current_user=mock_account,
        ),
    ):
        with pytest.raises(HTTPException) as exc:
            await maybe_await(operation())
        assert exc.value.status_code == 404
    crud.update.assert_not_called()
    crud.remove.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "enabled, retired, alias",
    [
        (False, False, "qwen/deepseek-v4.1-flash-hosted"),
        (True, True, "qwen/deepseek-v4.1-flash-hosted"),
    ],
)
async def test_unavailable_builtin_cannot_be_read(
    mock_account: Account,
    mocker: MockerFixture,
    built_in_model: models.AIModel,
    enabled: bool,
    retired: bool,
    alias: str,
) -> None:
    mocker.patch(
        "preloop.api.endpoints.ai_models.built_in_models_enabled", return_value=enabled
    )
    built_in_model.meta_data = {
        "gateway": {"enabled": not retired, "model_alias": alias}
    }
    crud = mocker.patch("preloop.api.endpoints.ai_models.crud_ai_model")
    crud.get.return_value = built_in_model
    with pytest.raises(HTTPException) as exc:
        await maybe_await(
            ai_models.get_ai_model(
                model_id=built_in_model.id, db=MagicMock(), current_user=mock_account
            )
        )
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_builtin_catalog_preserves_shared_models(
    mock_account: Account, mocker: MockerFixture, built_in_model: models.AIModel
) -> None:
    from preloop.schemas.resource_share import SharedResourceRead

    shared = SharedResourceRead(
        id=uuid.uuid4(),
        resource_type="ai_model",
        name="Shared model",
        owner_name="Example team",
        provider="openai",
        identifier="example-model",
    )
    mocker.patch(
        "preloop.api.endpoints.ai_models.built_in_models_enabled", return_value=True
    )
    crud = mocker.patch("preloop.api.endpoints.ai_models.crud_ai_model")
    crud.get_selectable_for_account.return_value = [built_in_model]
    mocker.patch(
        "preloop.models.crud.resource_share.crud_resource_share.public_list",
        return_value=[shared],
    )
    result = await maybe_await(
        ai_models.list_ai_models(db=MagicMock(), current_user=mock_account)
    )
    assert result[0].is_built_in
    assert result[1] is shared


@pytest.mark.asyncio
@pytest.mark.parametrize("is_admin", [False, True])
async def test_unpriced_builtin_catalog_is_safe(
    mock_account: Account,
    mocker: MockerFixture,
    built_in_model: models.AIModel,
    is_admin: bool,
) -> None:
    mock_account.is_superuser = is_admin
    mocker.patch(
        "preloop.api.endpoints.ai_models.built_in_models_enabled", return_value=True
    )
    mocker.patch(
        "preloop.api.endpoints.ai_models.hosted_model_selectable", return_value=False
    )
    crud = mocker.patch("preloop.api.endpoints.ai_models.crud_ai_model")
    crud.get_selectable_for_account.return_value = [built_in_model]
    result = await maybe_await(
        ai_models.list_ai_models(db=MagicMock(), current_user=mock_account)
    )
    assert len(result) == int(is_admin)
    if is_admin:
        assert result[0].is_built_in and result[0].unpriced
        assert "private-operator-key" not in str(result[0].model_dump())
        assert "private-routing-data" not in str(result[0].model_dump())


@pytest.mark.asyncio
async def test_fetch_provider_models_exposes_safe_discovery_warnings(
    mocker: MockerFixture,
) -> None:
    from preloop.services.ai_model_provider import ModelDiscoveryResult

    mocker.patch(
        "preloop.api.endpoints.ai_models.get_available_models_for_provider",
        return_value=ModelDiscoveryResult(
            models=["actual.profile"],
            source="live",
            warnings=["bedrock_inference_profiles_unavailable"],
        ),
    )
    result = await ai_models._fetch_provider_models(
        provider="bedrock", api_key=None, model_kind="llm", api_endpoint=None
    )
    assert result.warnings == ["bedrock_inference_profiles_unavailable"]


@pytest.mark.parametrize("typed_region", ["us-west-2", " us-west-2 ", "", " \t "])
def test_stored_bedrock_listing_region_override_keeps_credentials(
    mocker: MockerFixture,
    typed_region: str,
) -> None:
    import json
    from types import SimpleNamespace
    from preloop.schemas.ai_model import AvailableModelsRequest

    model = SimpleNamespace(
        provider_name="bedrock",
        api_endpoint=None,
        is_principal_bound_oauth=False,
        meta_data={"provider_runtime": {"region": "us-east-1"}},
    )
    mocker.patch.object(ai_models.crud_ai_model, "get_for_account", return_value=model)
    mocker.patch.object(
        ai_models.crud_ai_model,
        "resolve_listing_secret",
        return_value=json.dumps({"aws_bearer_token_bedrock": "synthetic-key"}),
    )
    request_in = AvailableModelsRequest(
        ai_model_id=uuid.uuid4(), aws_region_name=typed_region
    )
    _, _, aws_auth, _, _ = ai_models._resolve_listing_inputs(
        provider="bedrock",
        request_in=request_in,
        db=MagicMock(),
        current_user=SimpleNamespace(account_id=uuid.uuid4()),
    )
    assert aws_auth == {
        "aws_bearer_token_bedrock": "synthetic-key",
        "aws_region_name": typed_region.strip() or "us-east-1",
    }


def test_ai_model_update_preserves_omitted_metadata_and_explicit_null() -> None:
    assert AIModelUpdate(model_identifier="actual.profile").model_dump(
        exclude_unset=True
    ) == {"model_identifier": "actual.profile"}
    assert AIModelUpdate(meta_data=None).model_dump(exclude_unset=True) == {
        "meta_data": None
    }


@pytest.mark.parametrize("metadata_region", [" us-west-2 ", None, ""])
def test_stored_bedrock_metadata_region_overrides_imported_secret(
    metadata_region: str | None,
) -> None:
    import json
    from types import SimpleNamespace

    model = SimpleNamespace(meta_data={"provider_runtime": {"region": metadata_region}})
    auth = ai_models._aws_auth_from_stored_bedrock_secret(
        json.dumps(
            {
                "aws_bearer_token_bedrock": "synthetic-key",
                "aws_region_name": "us-east-1",
            }
        ),
        model,
    )
    assert auth == {
        "aws_bearer_token_bedrock": "synthetic-key",
        "aws_region_name": "us-west-2" if metadata_region else "us-east-1",
    }


@pytest.mark.asyncio
async def test_list_ai_models_default_only(
    mock_account: Account, mocker: MockerFixture
) -> None:
    """The Tools list asks for the default models only, not the catalog (#1695)."""
    from types import SimpleNamespace

    own = [
        SimpleNamespace(
            id=uuid.uuid4(), account_id=mock_account.account_id, is_default=flag
        )
        for flag in (False, True, False)
    ]
    crud = mocker.patch("preloop.api.endpoints.ai_models.crud_ai_model")
    crud.get_selectable_for_account.return_value = own
    crud.configured_account_default_kinds.return_value = set()
    mocker.patch(
        "preloop.models.crud.resource_share.crud_resource_share.public_list",
        return_value=[],
    )
    mocker.patch(
        "preloop.plugins.account_hooks.filter_viewable",
        side_effect=lambda db, user, kind, rows: rows,
    )
    mocker.patch(
        "preloop.api.endpoints.ai_models._apply_tariff_visibility",
        side_effect=lambda rows, is_admin: rows,
    )

    everything = await maybe_await(
        ai_models.list_ai_models(db=MagicMock(), current_user=mock_account)
    )
    defaults = await maybe_await(
        ai_models.list_ai_models(
            db=MagicMock(), current_user=mock_account, default_only=True
        )
    )

    assert len(everything) == 3
    assert defaults == [own[1]]


def test_put_is_default_false_clears_only_an_account_owned_default(
    client: TestClient, db_session: Session, test_user: User
) -> None:
    """Clearing a default is stored for the account's row, never a built-in one."""
    own = crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": "Example default",
            "provider_name": "openai",
            "model_identifier": f"example-{uuid.uuid4()}",
            "api_key": "synthetic-key",
            "is_default": True,
        },
        account_id=test_user.account_id,
    )
    built_in = models.AIModel(
        name="Example built-in",
        provider_name="openai",
        model_identifier=f"built-in-{uuid.uuid4()}",
        account_id=None,
        is_default=True,
        meta_data={"gateway": {"enabled": True}},
    )
    db_session.add(built_in)
    db_session.commit()

    response = client.put(
        f"/api/v1/ai-models/{own.id}?model_only=true", json={"is_default": False}
    )
    assert response.status_code == 200, response.text
    assert response.json()["is_default"] is False
    read = client.get(f"/api/v1/ai-models/{own.id}")
    assert read.json()["is_default"] is False
    assert not crud_ai_model.account_default_model_exists(
        db_session, account_id=test_user.account_id, model_kind="llm"
    )

    for query in ("", "?model_only=true"):
        refused = client.put(
            f"/api/v1/ai-models/{built_in.id}{query}", json={"is_default": False}
        )
        assert refused.status_code == 404, refused.text
    db_session.refresh(built_in)
    assert built_in.is_default is True


def _own_model(
    db_session: Session, user: User, *, is_default: bool = False, kind: str = "llm"
) -> models.AIModel:
    """Create a synthetic model of the user's account."""
    return crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": "Example model",
            "provider_name": "openai",
            "model_identifier": f"example-{uuid.uuid4()}",
            "api_key": "synthetic-key",
            "model_kind": kind,
            "is_default": is_default,
        },
        account_id=user.account_id,
    )


def test_put_refuses_a_default_change_when_another_default_was_chosen(
    client: TestClient, db_session: Session, test_user: User
) -> None:
    """A stale expectation answers 409, names no model and changes nothing."""
    first = _own_model(db_session, test_user)
    newer = _own_model(db_session, test_user, is_default=True)

    for expected in (None, str(first.id), str(uuid.uuid4())):
        response = client.put(
            f"/api/v1/ai-models/{first.id}",
            json={
                "is_default": True,
                "expected_default_model_id": expected,
                "name": "Not stored",
            },
        )
        assert response.status_code == 409, response.text
        assert str(newer.id) not in response.text
    removal = client.put(
        f"/api/v1/ai-models/{first.id}",
        json={"is_default": False, "expected_default_model_id": str(first.id)},
    )
    assert removal.status_code == 409, removal.text

    db_session.expire_all()
    assert (first.is_default, newer.is_default) == (False, True)
    assert first.name == "Example model"


def test_put_changes_the_default_when_the_expectation_holds(
    client: TestClient, db_session: Session, test_user: User
) -> None:
    """Remove and restore apply, and a default of another kind does not count."""
    speech = _own_model(db_session, test_user, is_default=True, kind="stt")
    first = _own_model(db_session, test_user, is_default=True)
    second = _own_model(db_session, test_user)

    for model, wanted, expected in (
        (first, False, str(first.id)),
        (first, True, None),
        (second, True, str(first.id)),
    ):
        response = client.put(
            f"/api/v1/ai-models/{model.id}",
            json={"is_default": wanted, "expected_default_model_id": expected},
        )
        assert response.status_code == 200, response.text
        assert response.json()["is_default"] is wanted
        assert "expected_default_model_id" not in response.json()

    db_session.expire_all()
    assert (first.is_default, second.is_default) == (False, True)
    assert speech.is_default is True


def test_put_without_an_expectation_replaces_any_default(
    client: TestClient, db_session: Session, test_user: User
) -> None:
    """Callers that send no precondition keep the last write wins behaviour."""
    first = _own_model(db_session, test_user)
    newer = _own_model(db_session, test_user, is_default=True)

    response = client.put(f"/api/v1/ai-models/{first.id}", json={"is_default": True})

    assert response.status_code == 200, response.text
    db_session.expire_all()
    assert (first.is_default, newer.is_default) == (True, False)


def test_an_expectation_needs_a_default_change() -> None:
    """A precondition without the change it guards is a caller's mistake."""
    with pytest.raises(ValidationError, match="requires is_default"):
        AIModelUpdate(expected_default_model_id=None, name="Example")
