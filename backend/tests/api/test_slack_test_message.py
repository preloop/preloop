"""Send test message on a Slack approval workflow."""

from __future__ import annotations

from typing import Any, List
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from sqlalchemy.orm import Session
from preloop.models import models
from preloop.api.endpoints import tools as tools_endpoints

URL = "https://hooks.slack.com/services/T000/B000/XXXX"


class _FakeClient:
    """Stands in for httpx.AsyncClient; records what would be posted."""

    sent: List[dict[str, Any]] = []
    status = 200

    def __init__(self, **kwargs: Any) -> None:
        assert kwargs.get("follow_redirects") is False

    async def __aenter__(self) -> "_FakeClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    async def post(self, url: str, json: dict[str, Any]) -> httpx.Response:
        _FakeClient.sent.append({"url": url, "json": json})
        return httpx.Response(
            _FakeClient.status, text="ok" if self.status == 200 else "invalid_token"
        )


@pytest.fixture(autouse=True)
def fake_slack(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeClient.sent = []
    _FakeClient.status = 200
    monkeypatch.setattr(tools_endpoints.httpx, "AsyncClient", _FakeClient)


def test_sends_one_message_to_slack(client: TestClient) -> None:
    response = client.post(
        "/api/v1/approval-workflows/slack-test", json={"webhook_url": URL}
    )
    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True
    assert [m["url"] for m in _FakeClient.sent] == [URL]
    assert "Review button" in _FakeClient.sent[0]["json"]["text"]


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.slack.com/services/T/B/X",
        "https://hooks.slack.com.example.com/services/T/B/X",
        "https://example.com/services/T/B/X",
        "https://user@hooks.slack.com/services/T/B/X",
        "https://hooks.slack.com:8443/services/T/B/X",
        "https://hooks.slack.com:invalid/services/T/B/X",
        "https://hooks.slack.com/other",
        "https://127.0.0.1/services/T/B/X",
    ],
)
def test_only_slack_webhook_urls_are_called(client: TestClient, url: str) -> None:
    response = client.post(
        "/api/v1/approval-workflows/slack-test", json={"webhook_url": url}
    )
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert "https://hooks.slack.com/services/" in response.json()["message"]
    assert _FakeClient.sent == []


def test_reports_what_slack_said(client: TestClient) -> None:
    _FakeClient.status = 403
    response = client.post(
        "/api/v1/approval-workflows/slack-test", json={"webhook_url": URL}
    )
    body = response.json()
    assert body["ok"] is False
    assert "403" in body["message"]
    assert "invalid_token" in body["message"]


def test_saved_webhook_test_keeps_address_on_server(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """The form can test an existing workflow using only its public ID."""
    from preloop.models.crud import crud_account, crud_approval_workflow

    account = crud_account.get(db_session, id=test_user.account_id)
    account.primary_user_id = test_user.id
    workflow = crud_approval_workflow.create(
        db_session,
        obj_in={
            "name": "Test notices",
            "approval_type": "slack",
            "channel_configs": {"slack": {"url": URL}},
        },
        account_id=str(test_user.account_id),
    )
    response = client.post(
        "/api/v1/approval-workflows/slack-test", json={"workflow_id": str(workflow.id)}
    )
    assert response.status_code == 200 and response.json()["ok"]
    assert URL not in response.text
    assert [m["url"] for m in _FakeClient.sent] == [URL]
    missing = client.post(
        "/api/v1/approval-workflows/slack-test", json={"workflow_id": str(uuid4())}
    )
    assert missing.status_code == 404 and len(_FakeClient.sent) == 1
