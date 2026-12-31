"""Linear contract tests using synthetic GraphQL pages."""

import hashlib
import hmac
import json
import time
from datetime import datetime
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from preloop.models import models
from preloop.sync.exceptions import TrackerConnectionError, TrackerRateLimitError
from preloop.sync.trackers.factory import create_tracker_client
from preloop.sync.trackers.linear import LinearTracker, verify_delivery


def page(nodes: list[Any], cursor: str | None = None) -> dict[str, Any]:
    """Build a Relay connection."""
    return dict(nodes=nodes, pageInfo=dict(hasNextPage=bool(cursor), endCursor=cursor))


@pytest.mark.asyncio
async def test_scoped_incremental_scan() -> None:
    """Page issues and nested attachments without sending a key to another host."""
    client = await create_tracker_client(
        "linear", "tracker", "test", {"url": "https://example.com"}
    )
    assert isinstance(client, LinearTracker)
    instant = "2026-01-01T00:00:00+00:00"
    node = dict(
        id="i",
        identifier="APP-1",
        title="Example",
        url="https://linear.app/example/issue/APP-1",
        createdAt=instant,
        updatedAt=instant,
        startedAt=None,
        completedAt=None,
        canceledAt=instant,
        team=dict(id="t", name="Platform"),
        assignee=None,
        state=dict(id="s", type="canceled", name="Canceled"),
        labels=page([dict(name="bug")]),
        attachments=page([], "second"),
    )
    replies = [
        dict(issues=page([node], "more")),
        dict(issues=page([])),
        dict(issue=dict(attachments=page([dict(url="https://example.com/r/pull/42")]))),
    ]
    requests = []

    async def post(self: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
        assert url == "https://api.linear.app/graphql"
        assert kwargs["headers"]["Authorization"] == "test"
        requests.append(kwargs["json"]["variables"])
        return httpx.Response(200, json=dict(data=replies.pop(0)))

    with patch.object(httpx.AsyncClient, "post", post):
        rows = await client.get_issues("t", "t:p", datetime.fromisoformat(instant))
    assert requests[0]["filter"] == dict(
        team={"id": {"eq": "t"}},
        project={"id": {"eq": "p"}},
        updatedAt={"gte": instant},
    )
    assert requests[1]["after"] == "more"
    data = client.transform_issue(rows[0], models.Project())
    assert data["closed_at"] == datetime.fromisoformat(instant)
    assert data["meta_data"]["linear"]["attachments"][0]["url"].endswith("/42")
    assert data["meta_data"]["labels"] == ["bug"]
    with pytest.raises(PermissionError):
        await client.add_comment("i", "example")


@pytest.mark.asyncio
async def test_partial_pages_and_throttle() -> None:
    """Never advance a scan on partial data or an exhausted quota."""
    client = LinearTracker("tracker", "test", {})
    with patch.object(
        httpx.AsyncClient,
        "post",
        return_value=httpx.Response(200, json={"data": {}, "errors": [{}]}),
    ):
        with pytest.raises(TrackerConnectionError):
            await client.get_organizations()
    with patch.object(
        httpx.AsyncClient,
        "post",
        return_value=httpx.Response(
            400,
            json={"errors": [{"extensions": {"code": "RATELIMITED"}}]},
            headers={"Retry-After": "120"},
        ),
    ):
        with pytest.raises(TrackerRateLimitError) as caught:
            await client.get_organizations()
        assert caught.value.retry_after == 120


def test_signed_timestamp() -> None:
    """Reject tampering, foreign secrets and stale deliveries."""
    for age in (0, 65):
        raw = json.dumps({"webhookTimestamp": int((time.time() - age) * 1000)}).encode()
        digest = hmac.new(b"fake", raw, hashlib.sha256).hexdigest()
        assert verify_delivery(raw, digest, "fake") is (age == 0)
        assert not verify_delivery(raw + b" ", digest, "fake")
        assert not verify_delivery(raw, digest, "different")


@pytest.mark.asyncio
async def test_bound_client_cannot_read_other_projects() -> None:
    """An issue ID alone must not bypass the selected project."""
    client = LinearTracker("tracker", "test", {"linear_project": "t:p"})
    with patch.object(
        client,
        "_query",
        return_value={"issue": {"team": {"id": "t"}, "project": {"id": "other"}}},
    ):
        with pytest.raises(PermissionError):
            await client.get_issue("foreign")
        with pytest.raises(PermissionError):
            await client.get_comments("foreign")
        with pytest.raises(PermissionError):
            await client.get_issues("t", "t:other")
