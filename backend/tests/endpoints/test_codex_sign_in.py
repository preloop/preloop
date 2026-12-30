"""One lapsed Codex login: one Inbox row, one notice, one step to restore it."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.api.endpoints import subscriptions
from preloop.models import models
from preloop.models.crud import (
    crud_ai_model,
    crud_attention_dismissal,
    crud_audit_log,
    provider_subscription,
)
from preloop.models.crud import console_inbox as inbox
from preloop.services import codex_device_sign_in as device
from preloop.services import model_credential_alerts as alerts
from preloop.services.model_gateway_errors import SUBSCRIPTION_RECONNECT_ERROR
from tests.api.test_console_advisories import fail, flow
from tests.fake_openai_auth import FakeOpenAIAuth, fake_openai_auth

ACCESS = inbox.InboxAccess(
    view_flows=True, view_cost=True, manage_agents=True, manage_models=True
)


@pytest.fixture
def openai(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeOpenAIAuth]:
    with fake_openai_auth() as fake:
        monkeypatch.setattr(device, "OPENAI_AUTH_ISSUER", fake.url)
        yield fake


@pytest.fixture
def model(
    db_session: Session, test_user: models.User, openai: FakeOpenAIAuth
) -> models.AIModel:
    row = crud_ai_model.create_with_account(
        db_session,
        account_id=test_user.account_id,
        obj_in={
            "name": "Codex example",
            "provider_name": "openai-codex",
            "model_identifier": "gpt-5.4",
            "credential_type": "oauth_openai_codex",
            "credential_payload": {
                key: value for key, value in openai.bundle().items() if key != "type"
            },
        },
    )
    provider_subscription.attach_login(
        db_session,
        test_user.account_id,
        row.credentials_secret_id,
        provider_subscription.ProviderIdentity(
            "openai",
            "team",
            "example-account",
            "jane@example.com",
            "provider_profile",
            "ChatGPT Plus",
        ),
    )
    db_session.commit()
    return row


def lapse(db: Session, model: models.AIModel, *, ago: timedelta = timedelta(0)) -> None:
    """End the login as the renewal does."""
    secret = model.credentials_secret
    secret.status = "error"
    secret.meta_data = {
        **secret.meta_data,
        "last_refresh_code": "refresh_token_reused",
        "last_refresh_failed_at": (datetime.now(UTC) - ago).isoformat(),
    }
    db.commit()


def rows(db: Session, user: models.User) -> dict[str, dict]:
    found, _ = inbox.read_page(db, user, ACCESS, kind="failures")
    return {row["id"]: row for row in found}


def refused(db: Session, model: models.AIModel, run: models.FlowExecution) -> None:
    """Record the request that found the login ended."""
    db.add(
        models.ApiUsage(
            account_id=model.account_id,
            endpoint="/v1/responses",
            method="POST",
            duration=0.1,
            status_code=401,
            action_type="model_gateway",
            provider_name="openai-codex",
            model_alias="openai-codex/gpt-5.4",
            ai_model_id=model.id,
            flow_id=run.flow_id,
            flow_execution_id=run.id,
            error_class=SUBSCRIPTION_RECONNECT_ERROR,
            timestamp=run.start_time,
        )
    )
    db.flush()


def test_one_inbox_row_carries_the_failures_and_waiting_flows(
    db_session: Session, test_user: models.User, model: models.AIModel
) -> None:
    assert not [key for key in rows(db_session, test_user) if "sign_in" in key]
    lapse(db_session, model, ago=timedelta(minutes=30))
    failing = flow(db_session, test_user, "Caused by the login")
    refused(db_session, model, fail(db_session, failing, "model_auth"))
    # A failure of the same kind that the login did not cause stays.
    other = flow(db_session, test_user, "Another problem")
    fail(db_session, other, "model_auth")
    for name in ("Nightly one", "Nightly two"):
        held = flow(db_session, test_user, name)
        held.agent_type = "codex"
        for _ in range(2):
            fail(
                db_session, held, None, status="PENDING"
            ).routing_reason = "harness_signed_out"
    db_session.flush()

    found = rows(db_session, test_user)
    key = f"sign_in:{model.credentials_secret_id}"
    assert set(found) == {key, f"failure:{other.id}:model_auth"}
    row = found[key]
    assert row["title"] == "Codex sign-in expired. 2 flows are waiting"
    assert row["evidence"]["failed_runs"] == 1
    assert row["evidence"]["failed_requests"] == 1
    assert row["evidence"]["login_id"] == str(model.credentials_secret_id)

    # Hiding the row does not bring its failures back.
    crud_attention_dismissal.upsert(
        db_session,
        account_id=test_user.account_id,
        item_id=key,
        fingerprint=row["fingerprint"],
        reason="known",
        dismissed_by_user_id=test_user.id,
    )
    assert set(rows(db_session, test_user)) == {f"failure:{other.id}:model_auth"}


def test_somebody_who_cannot_sign_in_keeps_the_failures(
    db_session: Session, test_user: models.User, model: models.AIModel
) -> None:
    lapse(db_session, model)
    failing = flow(db_session, test_user)
    refused(db_session, model, fail(db_session, failing, "model_auth"))
    found, _ = inbox.read_page(
        db_session, test_user, inbox.InboxAccess(view_flows=True), kind="failures"
    )
    assert [row["id"] for row in found] == [f"failure:{failing.id}:model_auth"]


def test_owners_are_told_with_the_waiting_flows(
    db_session: Session, test_user: models.User, model: models.AIModel
) -> None:
    held = flow(db_session, test_user)
    held.agent_type = "codex"
    fail(db_session, held, None, status="PENDING").routing_reason = "harness_signed_out"
    db_session.flush()
    data = alerts.rejection_notice_data(
        model,
        {
            "provider": "openai-codex",
            "status_code": 401,
            "credential_kind": "subscription",
            "first_rejected_at": "2026-01-01T00:00:00+00:00",
        },
    )
    from preloop.models.crud import (
        notification_delivery as ledger,
        notification_preferences,
    )
    from preloop.services import inbox_notifications
    from contextlib import nullcontext

    lapse(db_session, model)
    notification_preferences.create(
        db_session,
        test_user.id,
        enable_mobile_push=True,
        mobile_device_tokens=[{"platform": "ios", "token": "fake"}],
    )
    alerts.deliver_rejection_notice(
        db_session, account_id=test_user.account_id, data=data
    )
    item = f"sign_in:{model.credentials_secret_id}"
    event = ledger.next_event(db_session)
    assert event.item == item
    with (
        patch.object(
            inbox_notifications,
            "get_session_factory",
            return_value=lambda: nullcontext(db_session),
        ),
        patch("preloop.utils.email.send_email", return_value=True) as email,
        patch(
            "preloop.services.policy_notice_delivery.send_push_to_owners",
            return_value=1,
        ) as push,
    ):
        assert inbox_notifications.route()
        for channel in ("mobile_push", "email"):
            job = ledger.claim(
                db_session,
                datetime.utcnow() + timedelta(minutes=2),
                item=item,
                user_id=test_user.id,
                channel=channel,
            )
            assert job
            assert inbox_notifications.send(job, "https://example.com")["sent"]
    title = "Codex sign-in expired. 1 flow is waiting"
    assert email.call_args.args[1] == title
    assert "/console/settings/subscriptions" in email.call_args.args[2]
    assert push.call_args.kwargs["title"] == title


def test_sign_in_with_a_code_restores_the_login(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    model: models.AIModel,
    openai: FakeOpenAIAuth,
) -> None:
    secret_id = model.credentials_secret_id
    base = f"/api/v1/account/subscriptions/logins/{secret_id}/sign-in"
    lapse(db_session, model)
    listed = client.get("/api/v1/account/subscriptions").json()["subscriptions"]
    assert [row["sign_in"] for row in listed] == ["required"]
    marker_url = f"/api/v1/ai-models/{model.id}/credentials/marker"
    marker = client.get(marker_url).json()
    assert marker["sign_in_required_since"]
    assert marker["login_id"] == str(secret_id)

    started = client.post(base)
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["user_code"] == "ABCD-12345"
    assert body["verification_url"] == f"{openai.url}/codex/device"
    assert "synthetic-device-id" not in started.text
    check = {"handle": body["handle"]}
    assert client.post(f"{base}/check", json=check).json() == {"status": "pending"}
    assert client.get(marker_url).json()["sign_in_required_since"]

    openai.device_approved = True
    openai.device_account = "someone-else"
    wrong = client.post(f"{base}/check", json=check)
    assert wrong.status_code == 409
    assert "different ChatGPT account" in wrong.json()["detail"]

    openai.device_account = "example-account"
    done = client.post(f"{base}/check", json=check)
    assert done.json() == {"status": "done"}
    assert client.get(marker_url).json()["sign_in_required_since"] is None
    assert not [key for key in rows(db_session, test_user) if "sign_in" in key]
    listed = client.get("/api/v1/account/subscriptions").json()["subscriptions"]
    assert [row["sign_in"] for row in listed] == [None]
    db_session.expire_all()
    assert model.credentials_secret_id == secret_id
    logged = crud_audit_log.get_by_account(db_session, account_id=test_user.account_id)
    assert any((entry.details or {}).get("new_value", {}) for entry in logged)


def test_sign_in_needs_the_right_login_handle_and_permission(
    client: TestClient,
    db_session: Session,
    model: models.AIModel,
    openai: FakeOpenAIAuth,
) -> None:
    lapse(db_session, model)
    missing = "00000000-0000-4000-8000-000000000001"
    path = "/api/v1/account/subscriptions/logins"
    assert client.post(f"{path}/{missing}/sign-in").status_code == 404
    base = f"{path}/{model.credentials_secret_id}/sign-in"
    forged = client.post(f"{base}/check", json={"handle": "not-a-handle"})
    assert forged.status_code == 409
    openai.device_enabled = False
    refused_start = client.post(base)
    assert refused_start.status_code == 502
    assert "codex login" in refused_start.json()["detail"]
    with patch.object(
        subscriptions,
        "ensure_permission_in_oss",
        side_effect=HTTPException(403, detail="edit_ai_models"),
    ) as guard:
        for path in (base, f"{base}/check"):
            answer = client.post(path, json={"handle": "x"})
            assert answer.status_code == 403
    assert {call.args[2] for call in guard.call_args_list} == {"edit_ai_models"}
