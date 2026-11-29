"""HTTP shape of the Overview band endpoints."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_pulse_returns_one_bucket_per_bar(client: TestClient) -> None:
    response = client.get("/api/v1/overview/pulse", params={"window": "1d"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["window"] == "1d"
    assert body["bucket_seconds"] == 3600
    assert len(body["buckets"]) == 24
    assert body["markers"] == []
    assert "pulse;dur=" in response.headers["server-timing"]


def test_pulse_rejects_unknown_window(client: TestClient) -> None:
    response = client.get("/api/v1/overview/pulse", params={"window": "3h"})
    assert response.status_code == 422


def test_work_delivered_lists_builtin_kinds(client: TestClient) -> None:
    response = client.get("/api/v1/overview/work-delivered", params={"window": "7d"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["buckets"]) == 28
    assert [t["kind"] for t in body["totals"]] == [
        "artifact",
        "issue",
        "pull_request_merged",
        "pull_request_opened",
    ]
    assert {r["source"] for r in body["rules"]} == {
        "tool_call",
        "forge",
        "tracker",
        "session_artifact",
    }
    assert body["items"] == []
