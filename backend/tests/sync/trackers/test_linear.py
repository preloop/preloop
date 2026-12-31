"""Linear contract tests using synthetic GraphQL pages."""

import hashlib
import hmac
import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException, Request
from preloop.api.endpoints import webhooks
from preloop.models import models
from preloop.schemas.tracker_models import IssueFilter
from preloop.sync import tasks
from preloop.sync.exceptions import TrackerConnectionError, TrackerRateLimitError
from preloop.sync.scanner import core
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


@pytest.mark.asyncio
async def test_incremental_webhook_scan() -> None:
    """Bypass recent polling without forcing a full refresh or embeddings."""
    now = datetime.now(timezone.utc)
    org = SimpleNamespace(last_polling_update=now, last_webhook_update=now)
    tracker = SimpleNamespace(id=uuid4(), tracker_type="linear", is_deleted=False)
    with (
        patch.object(tasks, "get_db_session", return_value=iter([MagicMock()])),
        patch.object(tasks, "crud_tracker") as crud,
        patch.object(core, "TrackerClient") as scanner,
        patch.object(core, "_process_organization", return_value={}) as process,
    ):
        crud.get.return_value = tracker
        scanner.return_value.scan_organizations = AsyncMock(return_value=[org])
        await tasks.poll_tracker(str(tracker.id), bypass_cooldown=True)
        process.assert_awaited_once()
        assert process.await_args.args[2:] == (org, None, False)


@pytest.mark.asyncio
async def test_scan_checkpoint() -> None:
    """Advance the watermark only after a complete incremental scan."""
    old = "2026-01-01T00:00:00+00:00"
    meta = {"linear_since": old, core.KEY_PREFIXES_RECORDED_KEY: True}
    project = models.Project(identifier="t:p", name="Example", meta_data=meta)
    org = models.Organization(identifier="t")
    client = LinearTracker("tracker", "test", {})
    scanner = core.TrackerClient(models.Tracker(tracker_type="linear"), client=client)
    with (
        patch.object(core.crud_project, "update") as update,
        patch.object(
            client,
            "_query",
            side_effect=[
                {"issues": page([], "second")},
                TrackerConnectionError("failed"),
                {"issues": page([])},
            ],
        ) as query,
    ):
        with pytest.raises(TrackerConnectionError):
            await scanner.scan_issues(MagicMock(), org, project)
        update.assert_not_called()
        await scanner.scan_issues(MagicMock(), org, project)
        assert query.await_args.kwargs["filter"]["updatedAt"] == {"gte": old}
        update.assert_called_once()
        saved = update.call_args.kwargs["obj_in"]["meta_data"]
        assert datetime.fromisoformat(saved["linear_since"]) > datetime.fromisoformat(
            old
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case,code",
    [
        ("missing", 404),
        ("other", 404),
        ("deleted", 404),
        ("unsigned", 403),
        ("invalid", 403),
        ("inactive", 200),
        ("valid", 200),
    ],
)
async def test_delivery_scope(case: str, code: int) -> None:
    """Only queue authenticated events for an active Linear tracker."""
    tracker_id = uuid4()
    tracker = SimpleNamespace(
        id=tracker_id,
        tracker_type="jira" if case == "other" else "linear",
        is_deleted=case == "deleted",
        is_active=case != "inactive",
        resolved_webhook_secret="fake",
    )
    raw = json.dumps({"webhookTimestamp": int(time.time() * 1000)}).encode()
    digest = hmac.new(b"fake", raw, hashlib.sha256).hexdigest().encode()
    headers = (
        []
        if case == "unsigned"
        else [(b"linear-signature", b"x" if case == "invalid" else digest)]
    )
    request = Request(
        {"type": "http", "headers": headers},
        receive=AsyncMock(return_value={"type": "http.request", "body": raw}),
    )
    bus = AsyncMock()
    with (
        patch.object(
            webhooks.crud_tracker,
            "get",
            return_value=None if case == "missing" else tracker,
        ),
        patch("preloop.models.crud.linear_refresh.enqueue") as enqueue,
    ):
        try:
            result = await webhooks.receive_webhook(
                "linear", str(tracker_id), request, MagicMock(), bus
            )
        except HTTPException as error:
            assert error.status_code == code
        else:
            assert code == 200
            assert result["status"] == ("queued" if case == "valid" else "ignored")
    bus.publish_task.assert_not_awaited()
    if case == "valid":
        enqueue.assert_called_once()
        assert enqueue.call_args.args[1:] == (tracker_id, None)
    else:
        enqueue.assert_not_called()


@pytest.mark.asyncio
async def test_filtered_search() -> None:
    """Apply every supplied filter before sorting and slicing results."""
    client = LinearTracker("tracker", "test", {})
    instant = "2026-01-02T00:00:00+00:00"
    base = dict(
        id="i",
        identifier="APP-1",
        title="Example",
        url="https://linear.app/example/issue/APP-1",
        createdAt=instant,
        updatedAt=instant,
        completedAt=None,
        canceledAt=None,
        state=dict(id="s", name="Active", type="started"),
        labels=[{"name": "Bug"}],
        team={"id": "t"},
        assignee=dict(id="a", name="Owner"),
        creator=dict(id="b", name="Author"),
    )
    before = "2026-01-01T00:00:00+00:00"
    after = "2026-01-05T00:00:00+00:00"
    rows = [base, dict(base, identifier="APP-2", createdAt="2026-01-03T00:00:00Z")]
    rows.extend(
        dict(base, **change)
        for change in [
            dict(title="Other"),
            dict(labels=[]),
            dict(completedAt=instant),
            dict(assignee=None),
            dict(creator=None),
            dict(createdAt=before),
            dict(createdAt=after),
            dict(updatedAt=before),
            dict(updatedAt=after),
        ]
    )
    filters = IssueFilter(
        query="example",
        status=["open"],
        labels=["bug"],
        assigned_to="a",
        reported_by="Author",
        created_after=datetime.fromisoformat(before),
        created_before=datetime.fromisoformat(after),
        updated_after=datetime.fromisoformat(before),
        updated_before=datetime.fromisoformat(after),
        sort_by="created",
        sort_direction="desc",
    )
    with patch.object(client, "get_issues", return_value=rows):
        issues, total = await client.search_issues("t:none", filters, limit=1)
    assert total == 2
    assert [issue.key for issue in issues] == ["APP-2"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "team,expected", [("A", ["A"]), ("other", ["A", "B"]), (None, ["A", "B"])]
)
async def test_webhook_team_scope(team: str | None, expected: list[str]) -> None:
    """Narrow only when discovery confirms the team is in the selected scope."""
    tracker = models.Tracker(id=uuid4(), tracker_type="linear", is_deleted=False)
    organizations = [models.Organization(identifier=name) for name in ("A", "B")]
    with (
        patch.object(
            core.TrackerClient, "scan_organizations", return_value=organizations
        ),
        patch.object(core, "_process_organization", return_value={}) as process,
        patch.object(models.Tracker, "resolved_api_key", "example"),
    ):
        await core.scan_tracker(
            MagicMock(), tracker, bypass_cooldown=True, linear_team_id=team
        )
        assert [call.args[2].identifier for call in process.await_args_list] == expected


@pytest.mark.asyncio
async def test_nested_label_cursor_repeats_in_reverse() -> None:
    """A cursor can overlap the first page and omit the remaining labels."""
    client = LinearTracker("tracker", "example", {})
    labels = [{"name": f"label-{index}"} for index in range(12)]
    row = {
        "id": "one",
        "labels": page(labels[:10], "bad"),
        "attachments": page([], "files"),
    }

    async def query(query: str, **variables: Any) -> dict[str, Any]:
        """Simulate Linear returning the wrong page after a label cursor."""
        if "attachments" in query:
            assert variables["after"] == "files"
            return {"issue": {"attachments": page([{"url": "https://example.com"}])}}
        if variables.get("after"):
            return {"issue": {"labels": page(labels[8::-1])}}
        assert "labels(first:250)" in query
        return {"issue": {"labels": page([*labels, labels[0]])}}

    with patch.object(client, "_query", side_effect=query):
        expanded = await client._expand(row)
    assert expanded["labels"] == labels
    assert len(expanded["attachments"]) == 1


@pytest.mark.asyncio
async def test_incomplete_label_refetch_fails_scan() -> None:
    """Do not reconcile a project after even the largest label page truncates."""
    client = LinearTracker("tracker", "example", {})
    with patch.object(
        client, "_query", return_value={"issue": {"labels": page([], "more")}}
    ):
        with pytest.raises(TrackerConnectionError):
            await client._expand({"id": "one", "labels": page([], "more")})
