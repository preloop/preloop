"""Reviewer summaries must follow the actual approval."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from preloop.utils.platform_review_marker import review_marker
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
    monkeypatch.setattr(
        crud_review_publication_receipt, "find_for_target", Mock(return_value=None)
    )
    return flow


@pytest.mark.asyncio
async def test_custom_review_instructions_are_not_reinterpreted(
    reviewer: SimpleNamespace,
) -> None:
    reviewer.prompt_customized = True
    await mcp._check_approval_summary(Mock(), Mock(), SUMMARY, "org/repo", 2, Mock())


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
@pytest.mark.asyncio
async def test_summary_requires_matching_approval(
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
        await mcp._check_approval_summary(db, user, SUMMARY, "Org/Repo", 2, Mock())
    else:
        with pytest.raises(HTTPException, match="No confirmed GitHub approval"):
            await mcp._check_approval_summary(db, user, SUMMARY, "Org/Repo", 2, Mock())
    lookup.assert_called_once_with(db, account_id="account", execution_id="run")


@pytest.mark.asyncio
async def test_ordinary_comment_needs_no_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookup = Mock()
    monkeypatch.setattr(mcp, "_review_receipt_execution_id", lookup)
    await mcp._check_approval_summary(Mock(), Mock(), "Approved", "org/repo", 2, Mock())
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
                    "id": 123,
                    "commit_id": HEAD,
                    "user": {"login": "reviewer[bot]"},
                    "state": "APPROVED",
                }
            ],
            {},
            [{"id": "123", "author": "reviewer[bot]", "state": "APPROVED"}],
        ),
        # An incomplete review Preloop posted is not a review of this head.
        (
            [
                {
                    "id": 124,
                    "commit_id": HEAD,
                    "user": {"login": "reviewer[bot]", "type": "Bot"},
                    "state": "COMMENTED",
                    "body": review_marker("e1", HEAD, "f" * 32, incomplete=True),
                }
            ],
            {},
            [],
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
@pytest.mark.parametrize("provider", ["github", "gitlab"])
async def test_missing_approval_blocks_summary_writes(
    monkeypatch: pytest.MonkeyPatch,
    edit: bool,
    provider: str,
    reviewer: SimpleNamespace,
) -> None:
    db = Mock()
    user = SimpleNamespace(account_id="account")
    request = SimpleNamespace(headers={"authorization": "Bearer test"})
    tracker = Mock(tracker_type=provider)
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
    if provider == "gitlab":
        target = "https://gitlab.example.com/org/repo/-/merge_requests/2"
        project = Mock(slug="org/repo")
        project.organization.tracker.url = "https://gitlab.example.com"
        monkeypatch.setattr(mcp, "_find_pr_project", Mock(return_value=project))
    with pytest.raises(HTTPException, match="No confirmed Git(Hub|Lab) approval"):
        if edit:
            await mcp.update_comment(
                target, "123", body=SUMMARY, comment_type="issue_comment"
            )
        else:
            await mcp.add_comment(target, SUMMARY)
    assert not tracker.method_calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "standing",
        "dismissed",
        "superseded",
        "other_flow",
        "moved",
        "unknown",
        "wrong_id",
    ],
)
async def test_retry_edits_summary_only_for_standing_approval(
    monkeypatch: pytest.MonkeyPatch, reviewer: SimpleNamespace, case: str
) -> None:
    from preloop.sync.trackers.github import GitHubTracker

    db = Mock()
    user = SimpleNamespace(account_id="account")
    tracker = Mock(spec=GitHubTracker)
    tracker.tracker_type = "github"
    tracker.connection_details = {"owner": "org", "repo": "repo"}
    tracker.approval_still_stands = GitHubTracker.approval_still_stands.__get__(tracker)
    tracker.get_pull_request = AsyncMock(
        return_value={"head_sha": "b" * 40 if case == "moved" else HEAD}
    )
    rows = [
        {
            "id": "100" if case == "wrong_id" else "99",
            "state": "DISMISSED" if case == "dismissed" else "APPROVED",
            "author": "reviewer[bot]",
        }
    ]
    if case == "superseded":
        rows.append(
            {"id": "101", "author": "reviewer[bot]", "state": "CHANGES_REQUESTED"}
        )
    tracker._head_reviews = AsyncMock(return_value=None if case == "unknown" else rows)
    tracker.update_issue_comment = AsyncMock(
        return_value={"html_url": "https://github.com/org/repo/pull/2#issuecomment-123"}
    )
    monkeypatch.setattr(mcp, "get_http_request", Mock())
    monkeypatch.setattr(
        mcp, "_get_authenticated_user", AsyncMock(return_value=(db, user))
    )
    monkeypatch.setattr(mcp.crud_project, "get_by_slug_or_identifier", Mock())
    monkeypatch.setattr(mcp, "get_tracker_client", AsyncMock(return_value=tracker))
    monkeypatch.setattr(
        crud_review_publication_receipt, "list_for_execution", Mock(return_value=[])
    )
    prior = SimpleNamespace(
        execution_id="older",
        provider="github",
        review_action="approve",
        provider_review_id="99",
    )
    lookup = Mock(return_value=prior)
    monkeypatch.setattr(crud_review_publication_receipt, "find_for_target", lookup)
    if case == "other_flow":
        lookup.return_value = None
    edit = mcp.update_comment(
        "https://github.com/org/repo/pull/2",
        "123",
        body=SUMMARY,
        comment_type="issue_comment",
    )
    if case == "standing":
        await edit
        tracker.update_issue_comment.assert_awaited_once_with(
            comment_id="123", body=SUMMARY
        )
    else:
        with pytest.raises(HTTPException, match="No confirmed GitHub approval"):
            await edit
        tracker.update_issue_comment.assert_not_awaited()
    lookup.assert_called_once_with(
        db,
        account_id="account",
        repository="org/repo",
        pull_request="2",
        head_sha=HEAD,
        github_approval_flow_id="flow",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "actions", [[], ["comment"], ["approve", "comment"], ["approve"]]
)
async def test_gitlab_summary_requires_latest_matching_approval(
    monkeypatch: pytest.MonkeyPatch, reviewer: SimpleNamespace, actions: list[str]
) -> None:
    """A missing or comment-only review cannot back an Approved summary."""
    rows = [
        SimpleNamespace(
            provider="gitlab",
            repository="org/repo",
            pull_request="2",
            review_action=action,
        )
        for action in actions
    ]
    rows.append(
        SimpleNamespace(
            provider="gitlab",
            repository="org/repo",
            pull_request="3",
            review_action="approve",
        )
    )
    monkeypatch.setattr(
        crud_review_publication_receipt, "list_for_execution", Mock(return_value=rows)
    )
    tracker = SimpleNamespace(tracker_type="gitlab")
    if actions == ["approve"]:
        await mcp._check_approval_summary(
            Mock(), Mock(), SUMMARY, "Org/Repo", 2, tracker
        )
    else:
        with pytest.raises(HTTPException, match="No confirmed GitLab approval"):
            await mcp._check_approval_summary(
                Mock(), Mock(), SUMMARY, "Org/Repo", 2, tracker
            )
    await mcp._check_approval_summary(
        Mock(),
        Mock(),
        SUMMARY.replace("✅ Approved", "💬 Comment only"),
        "org/repo",
        2,
        tracker,
    )


@pytest.mark.asyncio
async def test_gitlab_summary_without_verified_run() -> None:
    """An unbound marked summary cannot claim a GitLab approval."""
    with pytest.raises(HTTPException, match="No verified run"):
        await mcp._check_approval_summary(
            Mock(),
            SimpleNamespace(),
            SUMMARY,
            "org/repo",
            2,
            SimpleNamespace(tracker_type="gitlab"),
        )
