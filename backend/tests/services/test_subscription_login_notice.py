"""An expired subscription login is announced like an expired API key.

Same audit action, webhook event, owner email and one-notice-per-episode rule.
"""

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_ai_model, crud_managed_agent_ai_model_binding
from preloop.models.crud.secret_reference import LOCAL_RENEWAL_GRACE
from preloop.services.model_credential_alerts import (
    build_credential_rejection_message,
)
from preloop.services.model_credential_health import (
    record_gateway_credential_outcome,
)
from preloop.services.model_gateway_errors import (
    CLAUDE_SUBSCRIPTION_RECONNECT_ERROR,
    SUBSCRIPTION_RECONNECT_ERROR,
    SUBSCRIPTION_RENEWING_ERROR,
)
from preloop.services.secret_service import CredentialRefreshError
from tests.endpoints.test_account_agents import _seed_pauseable_agent

_CLOCK = "preloop.services.model_credential_health.datetime"
_START = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def notices() -> Iterator[MagicMock]:
    with patch(
        "preloop.services.model_credential_alerts.enqueue_credential_rejection_notice"
    ) as send:
        yield send


def _model(
    db: Session, user: models.User, provider: str = "anthropic", **payload: object
) -> models.AIModel:
    claude = provider == "anthropic"
    return crud_ai_model.create_with_account(
        db=db,
        obj_in={
            "name": "Subscription model",
            "provider_name": provider,
            "model_identifier": "claude-sonnet-4-5" if claude else "gpt-5.4",
            "credential_type": "oauth_anthropic_claude_code"
            if claude
            else "oauth_openai_codex",
            "credential_payload": {
                "access": "synthetic-access",
                "refresh": "synthetic-refresh",
                "expires": 4102444800000,
                **payload,
            },
            "meta_data": {
                "gateway": {
                    "enabled": True,
                    "model_alias": f"{provider}/claude-sonnet-4-5",
                }
            },
        },
        account_id=user.account_id,
    )


def _outcome(
    db: Session,
    model: models.AIModel,
    *,
    after: timedelta = timedelta(0),
    status: int = 401,
    error_class: str | None = CLAUDE_SUBSCRIPTION_RECONNECT_ERROR,
    renewed_locally: bool = False,
) -> None:
    with patch(_CLOCK) as clock:
        clock.now.return_value = _START + after
        record_gateway_credential_outcome(
            db,
            ai_model=model,
            status_code=status,
            error_class=error_class,
            error_detail="Model credentials could not be refreshed.",
            credential_type="oauth",
            renewed_locally=renewed_locally,
        )
    db.refresh(model)


@pytest.mark.parametrize(
    ("provider", "status_code", "error_class", "sign_in"),
    [
        ("anthropic", 401, CLAUDE_SUBSCRIPTION_RECONNECT_ERROR, "claude auth login"),
        ("openai-codex", 403, SUBSCRIPTION_RECONNECT_ERROR, "codex login"),
    ],
)
def test_expired_login_is_announced_once_until_a_new_sign_in(
    db_session: Session,
    test_user: models.User,
    notices: MagicMock,
    provider: str,
    status_code: int,
    error_class: str,
    sign_in: str,
) -> None:
    model = _model(db_session, test_user, provider)
    for hours in (0, 1, 30):
        _outcome(
            db_session,
            model,
            after=timedelta(hours=hours),
            status=status_code,
            error_class=error_class,
        )
    assert notices.call_count == 1
    assert model.credentials_status == "error"
    assert "subscription login" in str(model.credentials_last_error)

    message = build_credential_rejection_message(notices.call_args.kwargs["data"])
    assert message["subject"] == (
        "Subscription login expired for model 'Subscription model'"
        if provider == "anthropic"
        else "Codex sign-in expired."
    )
    assert sign_in in message["text"]
    assert "API key" not in message["text"]
    assert "synthetic" not in message["text"]

    # Syncing the refused login again is not a new sign-in.
    for access, expires, status in (
        ("synthetic-access", 4102444800000, "error"),
        ("synthetic-new", 4102444900000, "active"),
    ):
        crud_ai_model.update(
            db_session,
            db_obj=model,
            obj_in={
                "credential_type": model.credential_type,
                "credential_payload": {
                    "access": access,
                    "refresh": access.replace("access", "refresh"),
                    "expires": expires,
                },
            },
        )
        db_session.refresh(model)
        assert model.credentials_status == status
    _outcome(db_session, model, after=timedelta(days=9), error_class=error_class)
    assert notices.call_count == 2


def test_login_that_renews_itself_is_not_announced(
    db_session: Session, test_user: models.User, notices: MagicMock
) -> None:
    """Claude Code renews a copied login; only one that stays refused counts."""
    model = _model(db_session, test_user, refresh="", expires=1)
    renewing = {"status": 503, "error_class": SUBSCRIPTION_RENEWING_ERROR}
    _outcome(db_session, model, **renewing)
    _outcome(db_session, model, after=LOCAL_RENEWAL_GRACE / 2, renewed_locally=True)
    assert model.credentials_status == "active"
    notices.assert_not_called()

    _outcome(db_session, model, after=LOCAL_RENEWAL_GRACE, **renewing)
    assert model.credentials_status == "error"
    assert notices.call_count == 1
    _outcome(db_session, model, after=LOCAL_RENEWAL_GRACE * 3, **renewing)
    assert notices.call_count == 1


def test_accepted_request_clears_the_mark(
    db_session: Session, test_user: models.User, notices: MagicMock
) -> None:
    model = _model(db_session, test_user)
    _outcome(db_session, model)
    assert model.credentials_status == "error"
    _outcome(db_session, model, status=200, error_class=None)
    assert model.credentials_status == "active"


@pytest.mark.parametrize("error_class", [None, "upstream_rate_limited", "network"])
def test_passing_failures_are_not_announced(
    db_session: Session,
    test_user: models.User,
    notices: MagicMock,
    error_class: str | None,
) -> None:
    model = _model(db_session, test_user)
    _outcome(db_session, model, status=503, error_class=error_class)
    assert model.credentials_status == "active"
    notices.assert_not_called()


def test_rejected_refresh_through_the_gateway_is_announced(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    notices: MagicMock,
) -> None:
    """The whole path: request, rejected refresh, audit row and one notice."""
    agent_id, api_key = _seed_pauseable_agent(
        client, db_session, test_user, source_id=f"expired-{uuid4()}"
    )
    model = _model(db_session, test_user, expires=1, refresh_owner="gateway")
    crud_managed_agent_ai_model_binding.replace_for_agent(
        db_session,
        account_id=str(test_user.account_id),
        agent_id=agent_id,
        bindings=[
            {
                "config_key": "primary",
                "gateway_alias": "anthropic/claude-sonnet-4-5",
                "ai_model_id": model.id,
            }
        ],
    )
    with patch(
        "preloop.services.secret_service.SecretService."
        "_refresh_anthropic_claude_code_token",
        side_effect=CredentialRefreshError(
            "rejected", provider="anthropic", status_code=400, code="invalid_grant"
        ),
    ):
        for _ in range(2):
            response = client.post(
                "/anthropic/v1/messages",
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
                json={
                    "model": "anthropic/claude-sonnet-4-5",
                    "messages": [{"role": "user", "content": "Hello"}],
                    "max_tokens": 16,
                },
            )
            assert response.status_code == 401
    rows = (
        db_session.query(models.AuditLog)
        .filter_by(resource_id=str(model.id), action="ai_model.credential_rejected")
        .all()
    )
    assert len(rows) == 1
    assert rows[0].details["credential_kind"] == "subscription"
    assert notices.call_count == 1
    db_session.refresh(model)
    # The provider's own refresh code stays visible.
    assert model.credentials_last_error_code == "invalid_grant"
