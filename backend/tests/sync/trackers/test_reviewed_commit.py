"""An approval names the commit that was reviewed."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from preloop.sync.exceptions import (
    InvalidTrackerIdError,
    ReviewedCommitMovedError,
    TrackerResponseError,
)
from preloop.sync.trackers.github import GitHubTracker
from preloop.sync.trackers.gitlab import GitLabTracker

OLD = "a" * 40
NEW = "b" * 40


class Hub:
    """A pull request on GitHub, and the reviews posted to it."""

    def __init__(self, *refusals: str) -> None:
        self.refusals = list(refusals)
        self.posted: list[dict[str, Any]] = []
        self.client = GitHubTracker("t", "token", {"owner": "acme", "repo": "shop"})
        self.client._request = self.answer  # type: ignore[method-assign]

    async def answer(
        self, method: str, endpoint: str, data: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if method == "GET":
            assert endpoint == "/repos/acme/shop/pulls/7"
            return {"head": {"sha": NEW}}
        assert data is not None
        self.posted.append(dict(data))
        if self.refusals:
            raise TrackerResponseError(self.refusals.pop(0), status_code=422)
        return {
            "id": 1,
            "state": "APPROVED",
            "user": {"login": "sam"},
            "commit_id": data.get("commit_id"),
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("reviewed", [None, NEW, NEW[:7].upper()])
async def test_github_approval_names_the_head(reviewed: str | None) -> None:
    hub = Hub()
    result = await hub.client.submit_pull_request_review(
        "7", "ok", "APPROVE", reviewed_commit=reviewed
    )
    assert hub.posted == [{"body": "ok", "event": "APPROVE", "commit_id": NEW}]
    assert result["commit_id"] == NEW


@pytest.mark.asyncio
async def test_github_does_not_approve_newer_commits() -> None:
    hub = Hub()
    with patch("preloop.sync.trackers.utils.asyncio.sleep", AsyncMock()) as sleep:
        with pytest.raises(ReviewedCommitMovedError) as caught:
            await hub.client.submit_pull_request_review(
                "7", "ok", "APPROVE", reviewed_commit=OLD
            )
        with pytest.raises(InvalidTrackerIdError):
            await hub.client.submit_pull_request_review(
                "7", "ok", "APPROVE", reviewed_commit="main"
            )
    sleep.assert_not_awaited()
    assert (caught.value.head_sha, caught.value.status_code) == (NEW, 409)
    assert hub.posted == []


@pytest.mark.asyncio
async def test_github_keeps_the_commit_when_comments_are_dropped() -> None:
    hub = Hub("422 line could not be resolved")
    await hub.client.submit_pull_request_review(
        "7", "ok", "APPROVE", comments=[{"path": "a", "line": 1, "body": "x"}]
    )
    assert hub.posted[-1] == {"body": "ok", "event": "APPROVE", "commit_id": NEW}


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["COMMENT", "REQUEST_CHANGES"])
async def test_other_reviews_are_sent_as_before(event: Any) -> None:
    hub = Hub()
    await hub.client.submit_pull_request_review("7", "text", event, reviewed_commit=OLD)
    assert hub.posted == [{"body": "text", "event": event}]


@pytest.mark.asyncio
async def test_gitlab_approval_is_bound_when_a_commit_is_given() -> None:
    votes: list[dict[str, Any]] = []
    request = SimpleNamespace(
        id=1, iid=7, sha=NEW, approve=lambda **kwargs: votes.append(kwargs)
    )
    project = SimpleNamespace(mergerequests=SimpleNamespace(get=lambda iid: request))
    with patch("preloop.sync.trackers.gitlab.gitlab.Gitlab"):
        tracker = GitLabTracker(
            "t", "token", {"url": "https://gitlab.example.com", "project_id": "1"}
        )
    tracker.gl.projects.get = lambda project_id: project
    with patch.object(tracker, "_independent_reviewer", return_value=True):
        await tracker.approve_merge_request("7")
        await tracker.approve_merge_request("7", reviewed_commit=NEW[:8])
        with pytest.raises(ReviewedCommitMovedError):
            await tracker.approve_merge_request("7", reviewed_commit=OLD)
    assert votes == [{}, {"sha": NEW}]
