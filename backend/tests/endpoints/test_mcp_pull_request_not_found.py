"""A provider 404 on a pull request is a refusal to the caller, not an incident."""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from preloop.api.endpoints import mcp
from preloop.sync.exceptions import TrackerResponseError
from preloop.sync.trackers.github import GitHubTracker
from preloop.sync.trackers.gitlab import GitLabTracker


def _tracker() -> GitHubTracker:
    return GitHubTracker("example", "test-token", {"owner": "o", "repo": "r"})


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["get_pull_request", "update_pull_request"])
@pytest.mark.parametrize(
    ("status", "level"), [(404, logging.WARNING), (500, logging.ERROR)]
)
async def test_github_pull_request_failure_keeps_status(
    caplog: pytest.LogCaptureFixture, method: str, status: int, level: int
) -> None:
    tracker = _tracker()
    failure = TrackerResponseError("GitHub API error", status_code=status)
    with patch.object(tracker, "_request", side_effect=failure):
        with pytest.raises(TrackerResponseError) as raised:
            await getattr(tracker, method)("42")

    assert raised.value.status_code == status
    [record] = [row for row in caplog.records if "pull request 42" in row.message]
    assert record.levelno == level


def test_only_a_provider_404_is_a_refusal() -> None:
    missing = TrackerResponseError("Not Found", status_code=404)
    refusal = mcp._tracker_not_found(missing, "update pull request", "o/r#42")

    assert refusal is not None
    assert refusal.status_code == 404
    assert "o/r#42" in refusal.detail and "access" in refusal.detail
    for other in (
        TrackerResponseError("boom", status_code=500),
        TrackerResponseError("404 in a message only"),
        RuntimeError("boom"),
    ):
        assert mcp._tracker_not_found(other, "update pull request", "o/r#42") is None


@pytest.mark.asyncio
async def test_other_providers_answer_404_too() -> None:
    async def missing() -> None:
        raise TrackerResponseError("Not Found", status_code=404)

    with pytest.raises(HTTPException) as raised:
        await mcp._run_bitbucket("update pull request 42", missing(), repository="w/r")

    assert raised.value.status_code == 404
    assert "pull request 42 in w/r on Bitbucket" in raised.value.detail

    # Comments and creation keep their provider error.
    with pytest.raises(HTTPException) as raised:
        await mcp._run_bitbucket("add comment to 42", missing())

    assert raised.value.status_code == 502


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["get_merge_request", "update_merge_request"])
async def test_gitlab_merge_request_failure_keeps_status(method: str) -> None:
    tracker = GitLabTracker.__new__(GitLabTracker)
    tracker.connection_details = {"project_id": "1"}
    tracker.gl = MagicMock()
    failure = TrackerResponseError("GitLab API error", status_code=404)
    with patch.object(tracker, "_make_request", side_effect=failure):
        with pytest.raises(TrackerResponseError) as raised:
            await getattr(tracker, method)("42")

    assert raised.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments", [{"title": "New title"}, {"state": "closed"}, None]
)
async def test_tool_answers_not_found_without_an_error_log(
    caplog: pytest.LogCaptureFixture, arguments: dict[str, str] | None
) -> None:
    tracker = _tracker()
    tracker.tracker_type = "github"
    failure = TrackerResponseError("GitHub API error: 404", status_code=404)
    target = {
        "pr_number": "42",
        "project_path": "o/r",
        "owner": "o",
        "repo": "r",
        "platform": "github",
    }
    with (
        patch.object(mcp, "get_db", return_value=iter([MagicMock()])),
        patch.object(mcp, "get_http_request"),
        patch.object(
            mcp,
            "_get_authenticated_user",
            AsyncMock(return_value=(MagicMock(), MagicMock())),
        ),
        patch.object(mcp, "run_db_off_loop", AsyncMock(return_value=(None, target))),
        patch.object(mcp, "_pull_request_client", AsyncMock(return_value=tracker)),
        patch.object(mcp, "_flow_run_trigger_project_id", return_value=None),
        patch.object(mcp, "_review_receipt_execution_id", return_value=None),
        patch.object(tracker, "_request", side_effect=failure),
    ):
        with pytest.raises(HTTPException) as raised:
            if arguments is None:
                await mcp.get_pull_request("o/r#42")
            else:
                await mcp.update_pull_request("o/r#42", **arguments)

    assert raised.value.status_code == 404
    assert "o/r#42" in raised.value.detail
    assert [row for row in caplog.records if row.levelno >= logging.ERROR] == []
