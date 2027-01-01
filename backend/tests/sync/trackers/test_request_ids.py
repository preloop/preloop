"""Ids reach a tracker only when they can name one object."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from preloop.schemas.tracker_models import IssueUpdate
from preloop.sync.exceptions import InvalidTrackerIdError, TrackerResponseError
from preloop.sync.trackers.azure_devops import AzureDevOpsTracker
from preloop.sync.trackers.bitbucket import BitbucketTracker
from preloop.sync.trackers.github import GitHubTracker
from preloop.sync.trackers.gitlab import GitLabTracker
from preloop.sync.trackers.jira import JiraTracker
from preloop.sync.trackers.utils import (
    check_request_path,
    require_number,
    require_reference_number,
    require_token,
)

NOT_NUMBERS = [
    "../../../other/repo/issues/comments/5",
    "..",
    "5/../6",
    "5?x=1",
    "5#a",
    "%2e%2e",
    "5%2f6",
    "-5",
    "0",
    "٣",
    "5\n6",
    "",
]


@pytest.fixture
def sent() -> list[str]:
    """Addresses of the requests that left the client."""
    return []


@pytest.fixture
def github(sent: list[str], monkeypatch: pytest.MonkeyPatch) -> GitHubTracker:
    """A GitHub client whose requests are recorded and answered with 404."""
    tracker = GitHubTracker("t", "token", {"owner": "acme", "repo": "shop"})

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(f"{request.method} {request.url.raw_path.decode()}")
        return httpx.Response(404, json={"message": "Not Found"}, request=request)

    client = httpx.AsyncClient
    monkeypatch.setattr(
        "preloop.sync.trackers.github.httpx.AsyncClient",
        lambda *args, **kwargs: client(transport=httpx.MockTransport(answer)),
    )
    monkeypatch.setattr("preloop.sync.trackers.utils.asyncio.sleep", AsyncMock())
    return tracker


GITHUB_CALLS: dict[str, Callable[[GitHubTracker, str], Awaitable[Any]]] = {
    "update_review_comment": lambda t, i: t.update_review_comment(i, "text"),
    "update_issue_comment": lambda t, i: t.update_issue_comment(i, "text"),
    "reply comment": lambda t, i: t.reply_to_review_comment("7", i, "text"),
    "reply pull request": lambda t, i: t.reply_to_review_comment(i, "7", "text"),
    "review comments": lambda t, i: t.get_review_comments("7", i),
    "engagement": lambda t, i: t.get_pull_request_engagement(i),
    "get_issue": lambda t, i: t.get_issue(i),
    "get_comments": lambda t, i: t.get_comments(i),
    "add reaction": lambda t, i: t.add_issue_reaction(i, "eyes"),
    "remove reaction": lambda t, i: t.remove_issue_reaction(i, "eyes"),
    "delete reaction": lambda t, i: t.delete_issue_reaction_by_id("7", i),  # type: ignore[arg-type]
    "commit status": lambda t, i: t.create_commit_status(
        i or "..", "success", "check", "text"
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value", ["../../../other/repo/issues/comments/5", "..", "5#a"]
)
@pytest.mark.parametrize("call", GITHUB_CALLS)
async def test_github_sends_nothing_for_an_invalid_id(
    github: GitHubTracker, sent: list[str], call: str, value: str
) -> None:
    with pytest.raises(InvalidTrackerIdError):
        await GITHUB_CALLS[call](github, value)
    assert sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["5?x=1", "..", "a/..", "acme/shop#.."])
async def test_github_references_end_in_a_number(
    github: GitHubTracker, sent: list[str], value: str
) -> None:
    for call in (
        lambda: github.add_comment(value, "text"),
        lambda: github.update_issue(value, IssueUpdate(title="x")),
        lambda: github.submit_pull_request_review(value, "text", "COMMENT"),
        lambda: github.get_pull_request_comments(value),
    ):
        with pytest.raises(InvalidTrackerIdError):
            await call()
    assert sent == []


@pytest.mark.asyncio
async def test_github_keeps_sending_valid_ids(
    github: GitHubTracker, sent: list[str]
) -> None:
    for call in (
        lambda: github.update_issue_comment("51", "text"),
        lambda: github.add_comment("acme/shop#12", "text"),
    ):
        with pytest.raises(TrackerResponseError):
            await call()
    assert set(sent) == {
        "PATCH /repos/acme/shop/issues/comments/51",
        "POST /repos/acme/shop/issues/12/comments",
    }


@pytest.mark.asyncio
async def test_github_branch_names_are_escaped(
    github: GitHubTracker, sent: list[str]
) -> None:
    assert await github.branch_exists("fix/#12") is False
    assert sent == ["GET /repos/acme/shop/git/ref/heads/fix/%2312"]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["repos/acme/shop/../other", "repos/a%2f..%2fb"])
async def test_github_refuses_a_folding_path(
    github: GitHubTracker, sent: list[str], endpoint: str
) -> None:
    for call in (
        lambda: github._make_request(endpoint),
        lambda: github._request("GET", endpoint),
        lambda: github._make_request_delete(endpoint),
        lambda: github.conditional_get(endpoint, None),
    ):
        with pytest.raises(InvalidTrackerIdError):
            await call()
    assert sent == []


@pytest.mark.asyncio
async def test_jira_issue_id_stays_one_segment() -> None:
    with patch("preloop.sync.trackers.jira.JIRA"):
        jira = JiraTracker(
            "t", "token", {"url": "https://jira.example.com", "username": "u"}
        )
    answer = httpx.Response(404, text="missing")
    with patch.object(jira, "_send_basic", AsyncMock(return_value=answer)) as send:
        for call in (
            lambda: jira.get_issue("SHOP-1/../SHOP-2"),
            lambda: jira.add_comment("..", "text"),
            lambda: jira.update_issue("..", IssueUpdate(title="x")),
        ):
            with pytest.raises(InvalidTrackerIdError):
                await call()
        send.assert_not_awaited()
        with pytest.raises(TrackerResponseError):
            await jira.add_comment("SHOP-1?expand=x", "text")
        assert send.await_args.args[1] == "issue/SHOP-1%3Fexpand%3Dx/comment"


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["..", "5/../6", "5?x"])
async def test_gitlab_sends_nothing_for_an_invalid_id(value: str) -> None:
    with patch("preloop.sync.trackers.gitlab.gitlab.Gitlab") as client:
        gitlab = GitLabTracker(
            "t", "token", {"url": "https://gitlab.example.com", "project_id": "1"}
        )
        api = client.return_value
        for call in (
            lambda: gitlab.update_mr_note("7", value, "text"),
            lambda: gitlab.update_mr_note(value, "7", "text"),
            lambda: gitlab.resolve_mr_discussion("7", value, True),
            lambda: gitlab.reply_to_mr_discussion("7", value, "text"),
        ):
            with pytest.raises(InvalidTrackerIdError):
                await call()
        api.projects.get.assert_not_called()


@pytest.mark.asyncio
async def test_gitlab_refuses_dots_in_any_lookup() -> None:
    method = MagicMock()
    with patch("preloop.sync.trackers.gitlab.gitlab.Gitlab"):
        gitlab = GitLabTracker(
            "t", "token", {"url": "https://gitlab.example.com", "project_id": "1"}
        )
    with pytest.raises(InvalidTrackerIdError):
        await gitlab._make_request(method, "..")
    method.assert_not_called()


@pytest.mark.asyncio
async def test_other_clients_refuse_a_folding_path() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise AssertionError(request.url)

    transport = httpx.MockTransport(fail)
    for kind in (BitbucketTracker, AzureDevOpsTracker):
        tracker = SimpleNamespace(_transport=transport, managed=False)
        with pytest.raises(InvalidTrackerIdError):
            await kind._request(tracker, "GET", "a/b/../c")  # type: ignore[arg-type]


@pytest.mark.parametrize("value", NOT_NUMBERS)
def test_numbers(value: str) -> None:
    with pytest.raises(InvalidTrackerIdError) as caught:
        require_number(value, "comment")
    assert caught.value.status_code == 400
    assert require_number(" 12 ", "comment") == "12"
    assert require_number(12, "comment") == "12"


def test_references_and_tokens() -> None:
    for value in ("12", 12, "#12", "acme/shop#12", "https://x.example/issues/12"):
        assert require_reference_number(value, "issue") == "12"
    assert require_token("6a9c1750b37d", "discussion") == "6a9c1750b37d"
    for value in ("..", "a/b", "a b", ""):
        with pytest.raises(InvalidTrackerIdError):
            require_token(value, "discussion")


def test_ordinary_paths_pass() -> None:
    for path in (
        "repos/acme/shop/contents/a..b/.github?ref=x..y",
        "https://api.github.com/repositories/1/issues?page=2",
        "repos/acme/shop/git/ref/heads/fix/%2312",
    ):
        check_request_path(path)
