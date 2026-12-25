"""The first model call of an account that fails leaves one content-free fact."""

from typing import Any
from unittest.mock import patch

import litellm
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints.openai_gateway import get_model_gateway_auth_context
from preloop.models import models
from preloop.models.crud import crud_account_milestone, crud_ai_model
from preloop.services.model_gateway_auth import ModelGatewayAuthContext

_COMPLETION = "preloop.services.openai_gateway.litellm.completion"
_ALIAS = "openai/gpt-5"
_ANSWER = {
    "id": "chatcmpl-example",
    "created": 1,
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "hi"},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
}


@pytest.fixture
def gateway(app: Any, client: TestClient, db_session: Session, test_user: models.User):
    crud_ai_model.create_with_account(
        db=db_session,
        obj_in={
            "name": "Example model",
            "provider_name": "openai",
            "model_identifier": "gpt-5",
            "api_key": "synthetic-key",
            "meta_data": {
                "gateway": {
                    "enabled": True,
                    "model_alias": _ALIAS,
                    "provider_adapter": "preloop",
                }
            },
        },
        account_id=test_user.account_id,
    )
    app.dependency_overrides[get_model_gateway_auth_context] = lambda: (
        ModelGatewayAuthContext(user=test_user, api_key=None, token="synthetic")
    )
    yield client
    app.dependency_overrides.pop(get_model_gateway_auth_context, None)


def _call(client: TestClient, upstream: Any, model: str = _ALIAS) -> int:
    with patch(_COMPLETION, side_effect=[upstream]):
        return client.post(
            "/openai/v1/chat/completions",
            json={
                "model": model,
                "messages": [{"role": "user", "content": "private question"}],
            },
        ).status_code


def _facts(db: Session, user: models.User) -> list[dict[str, Any]]:
    return [
        row.meta
        for row in crud_account_milestone.get_for_account(
            db, account_id=user.account_id
        )
        if row.milestone == "first_call_failed"
    ]


def _refused() -> Exception:
    return litellm.AuthenticationError(
        message="key sk-synthetic is wrong for private question",
        llm_provider="openai",
        model="gpt-5",
    )


def test_first_failed_call_is_recorded_once_without_content(
    gateway: TestClient, db_session: Session, test_user: models.User
) -> None:
    status = _call(gateway, _refused())
    assert status == 401
    assert _call(gateway, _refused()) == 401
    facts = _facts(db_session, test_user)
    assert len(facts) == 1
    assert set(facts[0]) == {"status_code", "error_class"}
    assert facts[0]["status_code"] == 401
    assert facts[0]["error_class"]
    assert "private" not in str(facts) and "sk-synthetic" not in str(facts)


def test_failure_after_a_working_call_is_not_a_first_call(
    gateway: TestClient, db_session: Session, test_user: models.User
) -> None:
    assert _call(gateway, _ANSWER) == 200
    assert _call(gateway, _refused()) == 401
    assert _facts(db_session, test_user) == []


def test_unknown_model_on_the_first_call_is_recorded(
    gateway: TestClient, db_session: Session, test_user: models.User
) -> None:
    assert _call(gateway, _ANSWER, model="acme/unknown") == 404
    assert _facts(db_session, test_user) == [
        {"status_code": 404, "error_class": "model_not_found"}
    ]
