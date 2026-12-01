"""Send test message on a Slack approval workflow."""

from __future__ import annotations

from typing import Any, List

import httpx
import pytest
from fastapi.testclient import TestClient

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
