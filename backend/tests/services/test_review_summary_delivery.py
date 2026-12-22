"""GitHub reviewer summaries must follow the actual approval."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from preloop.api.endpoints import mcp
from preloop.models.crud import (
    crud_flow,
    crud_flow_execution,
    crud_review_publication_receipt,
)

HEAD = "a" * 40
SUMMARY = f"<!-- preloop-review:reviewed-sha:{HEAD} -->\n**Review Status**: ✅ Approved"


@pytest.fixture
def reviewer(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    flow = SimpleNamespace(
        prompt_template="<!-- preloop-review:flow-id:pr-reviewer -->",
        git_clone_config={"review_publication": {"required": True}},
    )
    execution = SimpleNamespace(
        flow_id="flow", trigger_event_details={"source": "github"}
    )
    monkeypatch.setattr(
        crud_flow_execution, "get_without_workspace", Mock(return_value=execution)
    )
    monkeypatch.setattr(crud_flow, "get", Mock(return_value=flow))
    monkeypatch.setattr(mcp, "_review_receipt_execution_id", lambda *_: "run")
    return flow


def test_custom_review_instructions_are_not_reinterpreted(
    reviewer: SimpleNamespace,
) -> None:
    reviewer.prompt_customized = True
    mcp._check_github_approval_summary(Mock(), Mock(), SUMMARY, "org/repo", 2)


@pytest.mark.parametrize(
    "change",
    [
        None,
        {},
        {"repository": "other/repo"},
        {"pull_request": "3"},
        {"review_action": "comment"},
        {"head_sha": "b" * 40},
    ],
)
def test_summary_requires_matching_approval(
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, str] | None,
    reviewer: SimpleNamespace,
) -> None:
    db = Mock()
    user = SimpleNamespace(account_id="account")
    monkeypatch.setattr(mcp, "_review_receipt_execution_id", lambda *_: "run")
    receipt = dict(
        provider="github",
        repository="org/repo",
        pull_request="2",
        head_sha=HEAD,
        review_action="approve",
    )
    rows = [] if change is None else [SimpleNamespace(**(receipt | change))]
    lookup = Mock(return_value=rows)
    monkeypatch.setattr(crud_review_publication_receipt, "list_for_execution", lookup)
    if change == {}:
        mcp._check_github_approval_summary(db, user, SUMMARY, "Org/Repo", 2)
    else:
        with pytest.raises(HTTPException, match="No confirmed GitHub approval"):
            mcp._check_github_approval_summary(db, user, SUMMARY, "Org/Repo", 2)
    lookup.assert_called_once_with(db, account_id="account", execution_id="run")


def test_ordinary_comment_needs_no_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    lookup = Mock()
    monkeypatch.setattr(mcp, "_review_receipt_execution_id", lookup)
    mcp._check_github_approval_summary(Mock(), Mock(), "Approved", "org/repo", 2)
    lookup.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rows", "headers", "expected"),
    [
        ([], {}, []),
        ([{"commit_id": "older"}], {}, []),
        (
            [
                {
                    "commit_id": HEAD,
                    "user": {"login": "reviewer[bot]"},
                    "state": "APPROVED",
                }
            ],
            {},
            [{"author": "reviewer[bot]", "state": "APPROVED"}],
        ),
        ([], {"Link": '<page2>; rel="next"'}, None),
        ([{}], {}, None),
    ],
)
async def test_formal_review_evidence(
    rows: list[dict], headers: dict[str, str], expected: list[dict] | None
) -> None:
    from preloop.sync.trackers.github import GitHubTracker

    tracker = Mock(spec=GitHubTracker)
    tracker._request_with_headers = AsyncMock(return_value=(rows, headers))
    assert (
        await GitHubTracker._head_reviews(tracker, "/repos/org/repo/pulls/2", HEAD)
        == expected
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("edit", [False, True])
async def test_missing_approval_blocks_summary_writes(
    monkeypatch: pytest.MonkeyPatch, edit: bool, reviewer: SimpleNamespace
) -> None:
    db = Mock()
    user = SimpleNamespace(account_id="account")
    request = SimpleNamespace(headers={"authorization": "Bearer test"})
    tracker = Mock(tracker_type="github")
    monkeypatch.setattr(mcp, "get_http_request", lambda: request)
    monkeypatch.setattr(mcp, "_get_tool_db", lambda: db)
    monkeypatch.setattr(
        mcp, "_get_authenticated_user", AsyncMock(return_value=(db, user))
    )
    monkeypatch.setattr(
        mcp, "get_user_from_token_if_valid", AsyncMock(return_value=user)
    )
    monkeypatch.setattr(mcp, "_guard_delivery_report_write", Mock())
    monkeypatch.setattr(mcp.crud_project, "get_by_slug_or_identifier", Mock())
    monkeypatch.setattr(mcp, "get_tracker_client", AsyncMock(return_value=tracker))
    monkeypatch.setattr(mcp, "_review_receipt_execution_id", lambda *_: "run")
    monkeypatch.setattr(
        crud_review_publication_receipt, "list_for_execution", Mock(return_value=[])
    )
    target = "https://github.com/org/repo/pull/2"
    with pytest.raises(HTTPException, match="No confirmed GitHub approval"):
        if edit:
            await mcp.update_comment(
                target, "123", body=SUMMARY, comment_type="issue_comment"
            )
        else:
            await mcp.add_comment(target, SUMMARY)
    assert not tracker.method_calls
