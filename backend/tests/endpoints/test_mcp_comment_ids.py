"""Comment tools refuse an id that cannot name one comment."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import HTTPException

from preloop.api.endpoints import mcp
from preloop.models.models.user import User
from preloop.sync.trackers.github import GitHubTracker

OTHER = "../../../other/repo/issues/comments/5"
PULL = "https://github.com/acme/shop/pull/7"


@pytest.fixture
def sent(
    db_session: Any, test_user: User, monkeypatch: pytest.MonkeyPatch
) -> Iterator[list[str]]:
    """Requests sent by the real GitHub client behind the comment tools."""
    requests: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(f"{request.method} {request.url.path}")
        comment = {
            "id": 51,
            "body": "text",
            "user": {"login": "sam"},
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
        }
        return httpx.Response(200, json=comment, request=request)

    client = httpx.AsyncClient
    monkeypatch.setattr(
        "httpx.AsyncClient",
        lambda *args, **kwargs: client(transport=httpx.MockTransport(answer)),
    )
    tracker = GitHubTracker("t", "token", {"owner": "acme", "repo": "shop"})
    project = SimpleNamespace(
        id="p", organization_id="o", identifier="acme/shop", slug="acme/shop"
    )
    crud = MagicMock()
    crud.get_by_slug_or_identifier.return_value = project
    crud.list_by_repository_path.return_value = []
    with (
        patch.object(mcp, "get_http_request") as request,
        patch.object(mcp, "get_db", side_effect=lambda: iter([MagicMock()])),
        patch.object(
            mcp,
            "_get_authenticated_user",
            AsyncMock(return_value=(MagicMock(), test_user)),
        ),
        patch.object(
            mcp, "get_user_from_token_if_valid", AsyncMock(return_value=test_user)
        ),
        patch.object(mcp, "get_tracker_client", AsyncMock(return_value=tracker)),
        patch.object(mcp, "crud_project", crud),
        patch.object(mcp, "_check_approval_summary", AsyncMock()),
        patch.object(mcp, "_azure_work_item_target", return_value=False),
    ):
        request.return_value.headers = {"authorization": "Bearer test"}
        yield requests


@pytest.mark.asyncio
@pytest.mark.parametrize("resolved", [None, True])
async def test_update_comment_refuses_an_invalid_comment_id(
    sent: list[str], resolved: bool | None
) -> None:
    with pytest.raises(HTTPException) as caught:
        await mcp.update_comment(PULL, OTHER, body="text", resolved=resolved)
    assert caught.value.status_code == 400
    assert caught.value.detail == "The comment id must be a number."
    assert sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [PULL, "acme/shop#7"])
async def test_reply_refuses_an_invalid_comment_id(
    sent: list[str], target: str
) -> None:
    with pytest.raises(HTTPException) as caught:
        await mcp.add_comment(target, "text", in_reply_to=OTHER)
    assert caught.value.status_code == 400
    assert sent == []


@pytest.mark.asyncio
async def test_a_target_needs_a_pull_request_number(sent: list[str]) -> None:
    target = "acme/shop#../../../other/repo/issues/5"
    for call in (
        lambda: mcp.add_comment(target, "text"),
        lambda: mcp.update_comment(target, "51", body="text"),
    ):
        with pytest.raises(HTTPException) as caught:
            await call()
        assert caught.value.status_code == 400
    assert sent == []


@pytest.mark.asyncio
async def test_valid_ids_are_sent(sent: list[str]) -> None:
    updated = await mcp.update_comment(PULL, " 51 ", body="text")
    replied = await mcp.add_comment(PULL, "text", in_reply_to="51")
    assert (updated.comment_id, replied.comment_id) == ("51", "51")
    assert sent == [
        "PATCH /repos/acme/shop/pulls/comments/51",
        "POST /repos/acme/shop/pulls/7/comments/51/replies",
    ]


@pytest.mark.asyncio
async def test_a_node_id_still_resolves_a_thread(sent: list[str]) -> None:
    with patch.object(GitHubTracker, "resolve_review_thread", AsyncMock()) as resolve:
        await mcp.update_comment(PULL, "PRRT_kwDO", resolved=True)
    resolve.assert_awaited_once_with(thread_id="PRRT_kwDO", resolved=True)
