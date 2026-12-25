"""Session summaries as an account setting, from the gateway to the console.

The gateway tests post real requests with a stubbed provider and then run the
queued summary attempts on the test's own thread.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from litellm import ModelResponse
from openai import InternalServerError
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    console_inbox,
    crud_account,
    crud_ai_model,
    crud_api_key,
    crud_session_summary_setting,
)
from preloop.models.crud.attention_dismissal import crud_attention_dismissal
from preloop.services.session_summary_queue import get_session_summary_queue
from preloop.services.subject_governance import set_subject_governance
from tests.endpoints.test_agent_sessions import _session
from tests.gateway_calls import conversation, record_session

URL = "/api/v1/runtime-sessions/settings/summaries"
NOTICE = "session_summaries:off"
SUMMARY_TEXT = "Reviewed the example change"


class Provider:
    """Stubbed model host: answers agents, and summaries as told."""

    def __init__(self) -> None:
        """Start healthy, with no call seen."""
        self.agent_calls: list[dict[str, Any]] = []
        self.summary_calls: list[dict[str, Any]] = []
        self.summary_error: Exception | None = None
        self.summary_text = SUMMARY_TEXT
        self.summary_seconds = 0.0

    def __call__(self, **kwargs: Any) -> ModelResponse:
        """Answer one ``litellm.completion`` call."""
        text = "Hello"
        if kwargs["messages"][0]["role"] == "system":
            self.summary_calls.append(kwargs)
            time.sleep(self.summary_seconds)
            if self.summary_error is not None:
                raise self.summary_error
            text = self.summary_text
        else:
            self.agent_calls.append(kwargs)
        return ModelResponse(
            choices=[
                {
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }
            ],
            usage={"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
        )

    def fail(self) -> None:
        """Answer every later summary with a bad gateway."""
        self.summary_error = InternalServerError(
            "Origin unavailable",
            response=httpx.Response(  # type: ignore[arg-type]
                502, request=httpx.Request("POST", "https://models.example.com/v1")
            ),
            body=None,
        )

    def recover(self) -> None:
        """Answer later summaries again."""
        self.summary_error = None


@pytest.fixture(autouse=True)
def account_owner(db_session: Session, test_user: models.User) -> None:
    """Make the caller the account's owner, whom the OSS check lets through."""
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    account.primary_user_id = test_user.id
    db_session.flush()


@pytest.fixture
def provider() -> Iterator[Provider]:
    """Replace the provider, the retry waits and the cadence.

    Every agent call makes a summary due, so a test needs no tenth call.
    """
    stub = Provider()
    with (
        patch("preloop.services.openai_gateway.litellm.completion", side_effect=stub),
        patch("preloop.services.openai_gateway._sleep_before_upstream_retry"),
        patch(
            "preloop.services.openai_gateway.crud_api_usage"
            ".count_successful_gateway_calls_for_session",
            return_value=1,
        ),
    ):
        yield stub


def _model(
    db: Session, account_id: Any, alias: str, *, default: bool = False
) -> models.AIModel:
    """Store one language model with its own credentials."""
    return crud_ai_model.create_with_account(
        db=db,
        obj_in={
            "name": f"Example {alias}",
            "provider_name": "openai",
            "model_identifier": alias,
            "api_key": "synthetic-key",
            "is_default": default,
            "meta_data": {"gateway": {"enabled": True, "model_alias": alias}},
        },
        account_id=account_id,
    )


@pytest.fixture
def main_model(db_session: Session, test_user: models.User) -> models.AIModel:
    """The account's default model, which its agents use too."""
    return _model(db_session, test_user.account_id, "main-model", default=True)


@pytest.fixture
def token(
    db_session: Session, test_user: models.User, main_model: models.AIModel
) -> str:
    """A gateway key bound to one runtime session."""
    return _token(db_session, test_user)


def _token(db: Session, user: models.User, **context: Any) -> str:
    runtime = _session(db, user)
    _, value = crud_api_key.create_runtime_key(
        db,
        name="Example agent",
        account_id=user.account_id,
        user_id=user.id,
        context_data={"runtime_session_id": str(runtime.id), **context},
    )
    return value


def _call(client: TestClient, token: str) -> int:
    """Make one agent call, then run what it queued. Returns the attempts."""
    response = client.post(
        "/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "model": "main-model",
            "messages": [{"role": "user", "content": "Hello"}],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["choices"][0]["message"]["content"] == "Hello"
    return get_session_summary_queue().drain()


def _summary_rows(db: Session, user: models.User) -> list[models.ApiUsage]:
    return (
        db.query(models.ApiUsage)
        .filter(
            models.ApiUsage.account_id == user.account_id,
            models.ApiUsage.endpoint == "session-summary",
        )
        .all()
    )


def _stored(db: Session, user: models.User) -> models.SessionSummarySetting:
    setting = crud_session_summary_setting.get_for_account(
        db, account_id=user.account_id
    )
    assert setting is not None
    return setting


def _notices(db: Session, user: models.User, **access: bool) -> list[dict[str, Any]]:
    page, _ = console_inbox.read_page(
        db,
        user,
        console_inbox.InboxAccess(**{"manage_models": True, **access}),
        kind="failures",
        limit=50,
    )
    return [row for row in page if row["id"] == NOTICE]


# --- the gateway -----------------------------------------------------------


def test_summaries_are_on_with_the_default_model_until_someone_decides(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    provider: Provider,
    token: str,
) -> None:
    """An account without a row behaves as before."""
    assert _call(client, token) == 1
    assert len(provider.summary_calls) == 1
    assert provider.summary_calls[0]["model"].endswith("main-model")
    assert len(_summary_rows(db_session, test_user)) == 1
    written = (
        db_session.query(models.RuntimeSession.summary)
        .filter(models.RuntimeSession.account_id == test_user.account_id)
        .scalar()
    )
    assert written == SUMMARY_TEXT


def test_off_makes_no_call_and_writes_no_usage_row(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    provider: Provider,
    token: str,
) -> None:
    """Off stops the attempt before the queue, the model and the usage log."""
    assert client.put(URL, json={"enabled": False}).status_code == 200

    assert _call(client, token) == 0
    assert len(provider.agent_calls) == 1
    assert provider.summary_calls == []
    assert _summary_rows(db_session, test_user) == []


def test_switching_off_also_stops_an_attempt_that_already_waits(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    provider: Provider,
    token: str,
) -> None:
    """The worker reads the setting again before it calls the model."""
    drain = get_session_summary_queue().drain
    with patch.object(get_session_summary_queue(), "drain", return_value=0):
        _call(client, token)
    client.put(URL, json={"enabled": False})

    assert drain() == 1
    assert provider.summary_calls == []
    assert _summary_rows(db_session, test_user) == []


@pytest.mark.parametrize("legacy", [True, False], ids=["old form", "new form"])
def test_the_summary_reads_calls_stored_in_either_form(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    main_model: models.AIModel,
    provider: Provider,
    legacy: bool,
) -> None:
    """Content kept in ``gateway_call_body`` reaches the summary model.

    Calls written before that table existed carry it on the activity row.
    """
    runtime = _session(db_session, test_user)
    _, value = crud_api_key.create_runtime_key(
        db_session,
        name="Example agent",
        account_id=test_user.account_id,
        user_id=test_user.id,
        context_data={"runtime_session_id": str(runtime.id)},
    )
    rows = record_session(
        db_session,
        runtime,
        conversation(3, prompt="Fix the example login page"),
        legacy=legacy,
    )
    # The premise: only the old form has the content on the row itself.
    assert all(("request" in row.metadata_) is legacy for row in rows)
    db_session.commit()

    assert _call(client, value) == 1

    (call,) = provider.summary_calls
    context = json.loads(call["messages"][1]["content"])
    earlier = json.dumps(context["recent_interactions"])
    assert "Fix the example login page" in earlier
    assert "Step 2. I read the next file." in earlier
    # The prompt sent to the summary model is not stored as session content.
    summary_ids = [row.id for row in _summary_rows(db_session, test_user)]
    assert len(summary_ids) == 1
    assert (
        db_session.query(models.GatewayCallBody)
        .filter(models.GatewayCallBody.id.in_(summary_ids))
        .count()
        == 0
    )


def test_the_chosen_model_writes_and_a_deleted_one_falls_back(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    provider: Provider,
    token: str,
) -> None:
    """Deleting the chosen model brings the default back and says so."""
    chosen = _model(db_session, test_user.account_id, "small-model")
    body = client.put(URL, json={"ai_model_id": str(chosen.id)}).json()
    assert body["model_state"] == "chosen"
    assert body["effective_model_name"] == "Example small-model"
    assert body["default_model_name"] == "Example main-model"

    _call(client, token)
    assert provider.summary_calls[-1]["model"].endswith("small-model")
    assert provider.agent_calls[-1]["model"].endswith("main-model")

    db_session.delete(chosen)
    db_session.commit()
    _call(client, token)
    assert provider.summary_calls[-1]["model"].endswith("main-model")
    body = client.get(URL).json()
    assert body["model_state"] == "deleted"
    assert body["ai_model_id"] is None
    assert body["chosen_model_name"] == "Example small-model"
    assert body["effective_model_name"] == "Example main-model"

    # Choosing the default again clears the note about the lost model.
    body = client.put(URL, json={"ai_model_id": None}).json()
    assert body["model_state"] == "default"
    assert body["chosen_model_name"] is None


def test_an_allowlist_does_not_stop_the_chosen_summary_model(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    provider: Provider,
    token: str,
) -> None:
    """The queued attempt keeps the exemption; the agent stays bound."""
    chosen = _model(db_session, test_user.account_id, "small-model")
    client.put(URL, json={"ai_model_id": str(chosen.id)})
    key = crud_api_key.get_by_key(db_session, key=token)
    account = crud_account.get(db_session, id=test_user.account_id)
    assert key is not None and account is not None
    meta = set_subject_governance(
        account.meta_data,
        subject_type="api_keys",
        subject_id=str(key.id),
        config={"allowed_models": ["main-model"]},
    )
    crud_account.update(db_session, db_obj=account, obj_in={"meta_data": meta})

    assert _call(client, token) == 1
    assert provider.summary_calls[-1]["model"].endswith("small-model")
    assert [row.status_code for row in _summary_rows(db_session, test_user)] == [200]
    refused = client.post(
        "/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "model": "small-model",
            "messages": [{"role": "user", "content": "Hello"}],
        },
    )
    assert refused.status_code == 403


def test_a_chosen_model_without_credentials_falls_back(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    main_model: models.AIModel,
) -> None:
    """A model that exists but cannot be called is unavailable, not deleted."""
    chosen = _model(db_session, test_user.account_id, "small-model")
    client.put(URL, json={"ai_model_id": str(chosen.id)})
    with patch.object(
        type(crud_ai_model), "list_server_side_models", return_value=[main_model]
    ):
        body = client.get(URL).json()
    assert body["model_state"] == "unavailable"
    assert body["chosen_model_name"] == "Example small-model"
    assert body["effective_model_name"] == "Example main-model"


def test_five_failures_in_a_row_switch_summaries_off(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    provider: Provider,
    token: str,
) -> None:
    """The fifth failure turns them off, whichever session it came from."""
    other = _token(db_session, test_user)
    provider.fail()
    for attempt in range(4):
        _call(client, token if attempt % 2 else other)
    assert _stored(db_session, test_user).enabled
    assert _stored(db_session, test_user).consecutive_failures == 4
    assert _notices(db_session, test_user) == []

    _call(client, token)

    body = client.get(URL).json()
    assert body["enabled"] is False and body["auto_disabled"] is True
    assert body["off_since"] is not None
    assert body["last_failure_model"] == "Example main-model"
    assert body["off_reason"] == (
        "the summary model did not answer 5 times in a row "
        "(bad gateway from the model host)"
    )
    # Off for good: nothing is queued, called or recorded any more.
    calls, rows = len(provider.summary_calls), len(_summary_rows(db_session, test_user))
    assert rows == 5
    assert _call(client, token) == 0
    assert len(provider.summary_calls) == calls
    assert len(_summary_rows(db_session, test_user)) == rows


def test_a_success_in_between_resets_the_count(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    provider: Provider,
    token: str,
) -> None:
    """Four failures, a summary, four failures: still on."""
    for _ in range(2):
        provider.fail()
        for _ in range(4):
            _call(client, token)
        provider.recover()
        _call(client, token)
        assert _stored(db_session, test_user).consecutive_failures == 0
    assert client.get(URL).json()["enabled"] is True


def test_empty_output_counts_as_a_failure(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    provider: Provider,
    token: str,
) -> None:
    """An answer without text is no summary."""
    provider.summary_text = ""
    _call(client, token)
    setting = _stored(db_session, test_user)
    assert setting.consecutive_failures == 1
    assert setting.last_failure_reason == "empty_output"


def test_turning_on_resets_the_count(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    provider: Provider,
    token: str,
) -> None:
    """After turning on it takes five new failures, not one."""
    provider.fail()
    for _ in range(5):
        _call(client, token)
    assert client.get(URL).json()["enabled"] is False

    body = client.put(URL, json={"enabled": True}).json()
    assert body["enabled"] is True
    assert body["off_since"] is None and body["off_reason"] is None
    assert _stored(db_session, test_user).consecutive_failures == 0
    for _ in range(4):
        assert _call(client, token) == 1
    assert client.get(URL).json()["enabled"] is True


def test_the_notice_is_created_once(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    provider: Provider,
    token: str,
) -> None:
    """One Inbox row for those who manage models; a dismissal stays."""
    provider.fail()
    for _ in range(8):
        _call(client, token)
    found = _notices(db_session, test_user)
    assert len(found) == 1
    assert found[0]["title"] == "Session summaries turned themselves off"
    assert found[0]["detail"].startswith("The summary model did not answer 5 times")
    assert found[0]["evidence"]["model"] == "Example main-model"
    assert _notices(db_session, test_user, manage_models=False) == []

    crud_attention_dismissal.upsert(
        db_session,
        account_id=test_user.account_id,
        item_id=NOTICE,
        fingerprint=found[0]["fingerprint"],
        reason="noted",
        dismissed_by_user_id=test_user.id,
    )
    assert _notices(db_session, test_user) == []

    # A person turning them on ends the notice; a later streak is a new one.
    client.put(URL, json={"enabled": True})
    assert _notices(db_session, test_user) == []
    for _ in range(5):
        _call(client, token)
    assert len(_notices(db_session, test_user)) == 1


def test_turning_off_by_hand_is_no_notice(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Nobody needs telling about their own choice."""
    body = client.put(URL, json={"enabled": False}).json()
    assert body["auto_disabled"] is False
    assert body["off_reason"] == "turned off in the account settings"
    assert _notices(db_session, test_user) == []


def test_the_key_flag_still_wins(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    provider: Provider,
    main_model: models.AIModel,
) -> None:
    """A key that says no gets no summary while the account says yes."""
    quiet = _token(db_session, test_user, disable_session_summaries=True)
    assert client.put(URL, json={"enabled": True}).json()["enabled"] is True

    assert _call(client, quiet) == 0
    assert provider.summary_calls == []
    assert _summary_rows(db_session, test_user) == []
    # It is not a failure either.
    assert _stored(db_session, test_user).consecutive_failures == 0


def test_a_slow_summary_model_delays_nobody_and_is_cut_off(
    client: TestClient,
    db_session: Session,
    test_user: models.User,
    provider: Provider,
    token: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The agent has its answer first; the attempt ends at its time limit."""
    monkeypatch.setattr(settings, "session_summary_timeout_seconds", 0.3)
    provider.summary_seconds = 3.0
    queue = get_session_summary_queue()
    drain = queue.drain
    with patch.object(queue, "drain", return_value=0):
        _call(client, token)
    # The agent was answered and the slow model was not even asked yet.
    assert provider.summary_calls == []
    assert queue.pending == 1

    started = time.monotonic()
    assert drain() == 1
    assert time.monotonic() - started < 2.5
    # One try used up the time, so there was no retry.
    assert len(provider.summary_calls) == 1
    assert _stored(db_session, test_user).last_failure_reason == "timeout"
    assert [row.status_code for row in _summary_rows(db_session, test_user)] == [504]


# --- the stored count ------------------------------------------------------


def _fail(db: Session, account_id: Any, **fields: Any) -> bool:
    values: dict[str, Any] = {
        "reason": "timeout",
        "model_name": "Example model",
        "threshold": 2,
        "started_at": datetime.now(UTC),
        **fields,
    }
    return crud_session_summary_setting.record_failure(
        db, account_id=account_id, **values
    )


def test_late_attempts_do_not_count(db_session: Session, test_user: Any) -> None:
    """Neither after the switch-off nor from before a person turned it on."""
    account_id = test_user.account_id
    before = datetime.now(UTC) - timedelta(minutes=1)
    assert [_fail(db_session, account_id) for _ in range(3)] == [False, True, False]
    assert _stored(db_session, test_user).consecutive_failures == 2

    crud_session_summary_setting.set_enabled(
        db_session, account_id=account_id, enabled=True
    )
    assert _fail(db_session, account_id, started_at=before) is False
    assert _stored(db_session, test_user).consecutive_failures == 0
    # A success that ends after a switch-off does not turn summaries on.
    crud_session_summary_setting.set_enabled(
        db_session, account_id=account_id, enabled=False
    )
    crud_session_summary_setting.record_success(db_session, account_id=account_id)
    assert not crud_session_summary_setting.is_enabled(
        db_session, account_id=account_id
    )


# --- the API ---------------------------------------------------------------


def test_an_untouched_account_reads_on_with_its_default_model(
    client: TestClient, main_model: models.AIModel
) -> None:
    """The help text with the allowlist rule comes with the setting."""
    body = client.get(URL).json()
    assert body["enabled"] is True and body["model_state"] == "default"
    assert body["effective_model_name"] == "Example main-model"
    assert body["failure_threshold"] == 5
    assert body["can_edit"] is True
    assert str(main_model.id) in {model["id"] for model in body["models"]}
    assert body["model_help"] == (
        "Summaries use the model chosen here, whatever models an agent is "
        "allowed to use."
    )


def test_a_model_of_another_account_is_refused(
    client: TestClient, db_session: Session
) -> None:
    """A foreign id reads like an unknown one, and nothing is stored."""
    other = crud_account.create(
        db_session, obj_in={"organization_name": "Example Org", "is_active": True}
    )
    foreign = _model(db_session, other.id, "foreign-model")
    for model_id in (foreign.id, uuid4()):
        response = client.put(
            URL, json={"ai_model_id": str(model_id), "enabled": False}
        )
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "model_not_usable"
    body = client.get(URL).json()
    assert body["enabled"] is True and body["model_state"] == "default"


def test_changing_needs_the_model_permission(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A member who may not change account models can read, not save."""
    account = crud_account.get(db_session, id=test_user.account_id)
    assert account is not None
    account.primary_user_id = None
    db_session.flush()
    checks = "preloop.utils.permissions"
    with (
        patch(f"{checks}.members_have_full_access", return_value=False),
        patch(f"{checks}.user_holds_permission", return_value=False),
    ):
        body = client.get(URL).json()
        refused = client.put(URL, json={"enabled": False})
    assert body["can_edit"] is False and body["models"] == []
    assert refused.status_code == 403
    assert client.get(URL).json()["enabled"] is True


def test_a_session_without_a_summary_says_why(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The reason shows only without a summary and only while they are off."""
    runtime = _session(db_session, test_user)
    db_session.commit()
    case = f"/api/v1/cases/session/{runtime.id}"
    assert client.get(case).json()["result"]["summaries_off_reason"] is None

    client.put(URL, json={"enabled": False})
    result = client.get(case).json()["result"]
    assert result["summaries_off_reason"] == "turned off in the account settings"
    assert result["summaries_off_since"] is not None

    runtime.summary = SUMMARY_TEXT
    db_session.commit()
    assert client.get(case).json()["result"]["summaries_off_reason"] is None
