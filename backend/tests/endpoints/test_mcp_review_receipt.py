"""update_pull_request records a receipt only for a delivered review (EE #202)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.api.endpoints import mcp
from preloop.models.crud import (
    crud_flow,
    crud_flow_execution,
    crud_review_publication_receipt,
)
from preloop.models.models import Organization, Project, Tracker
from preloop.models.models.user import User
from preloop.models.schemas.flow import FlowCreate
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.sync.exceptions import ReviewedCommitMovedError

HEAD = "e" * 40


def _execution(db_session: Session, user, name: str = "Receipt Reviewer") -> str:
    flow = crud_flow.create(
        db=db_session,
        flow_in=FlowCreate(
            name=name,
            prompt_template="Review",
            trigger_event_source="github",
            trigger_event_types=["pull_request_opened"],
            agent_type="codex",
            agent_config={},
            account_id=user.account_id,
        ),
        account_id=user.account_id,
    )
    execution = crud_flow_execution.create(
        db_session, FlowExecutionCreate(flow_id=flow.id, status="RUNNING")
    )
    # The endpoint closes its session before provider I/O.
    db_session.commit()
    return str(execution.id)


def _project(db_session: Session, user, tracker_type: str = "github") -> None:
    tracker = Tracker(
        name=f"{tracker_type}-tracker",
        account_id=user.account_id,
        tracker_type=tracker_type,
        api_key="test_key",
        url=f"https://{tracker_type}.example.com",
    )
    db_session.add(tracker)
    db_session.commit()
    org = Organization(name="org", identifier="org", tracker_id=tracker.id)
    db_session.add(org)
    db_session.commit()
    db_session.add(
        Project(
            name="example-org/example-repo",
            identifier="example-org/example-repo",
            slug="example-org/example-repo",
            organization_id=org.id,
        )
    )
    db_session.commit()


async def _call(db_session, user, tracker, execution_id, *, context_id=None, **kw):
    user._auth_api_key = SimpleNamespace(
        context_data={"flow_execution_id": execution_id} if execution_id else {}
    )
    context = SimpleNamespace(flow_execution_id=context_id)
    with (
        patch("preloop.api.endpoints.mcp.get_http_request") as req,
        patch(
            "preloop.api.endpoints.mcp._get_authenticated_user",
            new_callable=AsyncMock,
            return_value=(db_session, user),
        ),
        patch(
            "preloop.api.endpoints.mcp.get_tracker_client",
            new_callable=AsyncMock,
            return_value=tracker,
        ),
        patch(
            "preloop.services.dynamic_fastmcp_http.get_current_user_context",
            return_value=context,
        ),
    ):
        req.return_value.headers = {"authorization": "Bearer t"}
        return await mcp.update_pull_request(
            pull_request="example-org/example-repo#7", **kw
        )


def _github_tracker(**review):
    tracker = MagicMock()
    tracker.tracker_type = "github"
    tracker.submit_pull_request_review = AsyncMock(
        return_value={"id": 555, "html_url": "https://x", "commit_id": HEAD, **review}
    )
    tracker.add_pull_request_reaction = AsyncMock(return_value={})
    return tracker


def _receipts(db_session, user, execution_id):
    return crud_review_publication_receipt.list_for_execution(
        db_session, account_id=user.account_id, execution_id=execution_id
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["approve", "comment", "request_changes"])
async def test_github_review_records_bound_receipt(db_session, test_user, action):
    _project(db_session, test_user)
    execution_id = _execution(db_session, test_user)
    await _call(
        db_session,
        test_user,
        _github_tracker(),
        execution_id,
        review_action=action,
        review_body="Findings",
    )
    [receipt] = _receipts(db_session, test_user, execution_id)
    assert receipt.provider == "github"
    assert receipt.repository == "example-org/example-repo"
    assert receipt.pull_request == "7"
    assert receipt.head_sha == HEAD
    assert receipt.review_action == action
    assert receipt.provider_review_id == "555"
    assert (
        crud_review_publication_receipt.list_for_execution(
            db_session, account_id=uuid4(), execution_id=execution_id
        )
        == []
    )
    assert (
        crud_review_publication_receipt.list_for_execution(
            db_session, account_id=test_user.account_id, execution_id=uuid4()
        )
        == []
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("title", [None, "null"])
async def test_reaction_only_records_nothing(
    db_session: Session, test_user: object, title: str | None
) -> None:
    _project(db_session, test_user)
    execution_id = _execution(db_session, test_user)
    tracker = _github_tracker()
    tracker.add_issue_reaction = AsyncMock(return_value={})
    with patch.object(mcp, "_record_review_receipt") as record:
        result = await _call(
            db_session,
            test_user,
            tracker,
            execution_id,
            title=title,
            add_reaction="eyes",
        )
    assert result.status == "updated"
    tracker.add_issue_reaction.assert_awaited_once_with(
        issue_number="7", reaction="eyes"
    )
    tracker.update_pull_request.assert_not_called()
    record.assert_not_called()
    assert _receipts(db_session, test_user, execution_id) == []


@pytest.mark.asyncio
async def test_provider_failure_records_nothing(db_session, test_user):
    _project(db_session, test_user)
    execution_id = _execution(db_session, test_user)
    tracker = _github_tracker()
    tracker.submit_pull_request_review = AsyncMock(
        side_effect=RuntimeError("401 Bad credentials")
    )
    with pytest.raises(HTTPException):
        await _call(
            db_session,
            test_user,
            tracker,
            execution_id,
            review_action="approve",
            review_body="LGTM",
        )
    assert _receipts(db_session, test_user, execution_id) == []


@pytest.mark.asyncio
async def test_no_execution_credential_records_nothing(db_session, test_user):
    _project(db_session, test_user)
    execution_id = _execution(db_session, test_user)
    await _call(
        db_session,
        test_user,
        _github_tracker(),
        None,
        review_action="approve",
        review_body="LGTM",
    )
    assert _receipts(db_session, test_user, execution_id) == []


@pytest.mark.asyncio
async def test_conflicting_credential_and_context_record_nothing(db_session, test_user):
    _project(db_session, test_user)
    execution_id = _execution(db_session, test_user)
    await _call(
        db_session,
        test_user,
        _github_tracker(),
        execution_id,
        context_id=str(uuid4()),
        review_action="approve",
        review_body="LGTM",
    )
    assert _receipts(db_session, test_user, execution_id) == []


@pytest.mark.asyncio
async def test_execution_of_another_account_records_nothing(db_session, test_user):
    _project(db_session, test_user)
    await _call(
        db_session,
        test_user,
        _github_tracker(),
        str(uuid4()),
        review_action="approve",
        review_body="LGTM",
    )
    assert crud_review_publication_receipt.get_multi(db_session) == []


@pytest.mark.asyncio
async def test_receipt_write_failure_is_logged_not_raised(
    db_session, test_user, caplog
):
    _project(db_session, test_user)
    execution_id = _execution(db_session, test_user)
    with patch.object(
        crud_review_publication_receipt,
        "record",
        side_effect=RuntimeError("database unavailable"),
    ):
        response = await _call(
            db_session,
            test_user,
            _github_tracker(),
            execution_id,
            review_action="approve",
            review_body="LGTM",
        )
    assert response.status == "updated"
    assert "Could not record the review publication receipt" in caplog.text


@pytest.mark.asyncio
async def test_gitlab_approval_records_receipt_without_head(db_session, test_user):
    _project(db_session, test_user, tracker_type="gitlab")
    execution_id = _execution(db_session, test_user)
    tracker = MagicMock()
    tracker.tracker_type = "gitlab"
    tracker.approve_merge_request = AsyncMock(return_value={"id": 9})
    tracker.create_mr_note = AsyncMock(return_value={"id": "n1"})
    await _call(
        db_session,
        test_user,
        tracker,
        execution_id,
        review_action="approve",
        review_body="LGTM",
    )
    [receipt] = _receipts(db_session, test_user, execution_id)
    assert receipt.provider == "gitlab"
    assert receipt.head_sha is None
    assert receipt.provider_review_id == "9"


@pytest.mark.asyncio
@pytest.mark.parametrize("with_finding", [False, True])
async def test_gitlab_summary_with_optional_finding(
    db_session: Session, test_user: User, with_finding: bool
) -> None:
    """Only the finding should require resolution, even with a same-IID issue."""
    from preloop.sync.trackers.gitlab import GitLabTracker

    _project(db_session, test_user, tracker_type="gitlab")
    execution = _execution(db_session, test_user)
    tracker = GitLabTracker("t", "k", {"project_id": "42"}, initialize_client=False)
    tracker.gl = MagicMock()
    project = tracker.gl.projects.get.return_value
    mr = project.mergerequests.get.return_value
    mr.notes.create.return_value.id = 31
    body = "The input validation handles missing keys."
    result = await _call(
        db_session,
        test_user,
        tracker,
        execution,
        review_action="comment",
        review_body=body,
        review_comments=[
            {"path": "example.py", "line": 7, "body": "Check empty inputs."}
        ]
        if with_finding
        else None,
    )
    project.issues.get.assert_not_called()
    project.mergerequests.get.assert_called_with("7")
    mr.notes.create.assert_called_once_with({"body": body})
    if with_finding:
        mr.discussions.create.assert_called_once_with(
            {"body": "**example.py:7**\n\nCheck empty inputs."}
        )
    else:
        mr.discussions.create.assert_not_called()
    mr.approve.assert_not_called()
    assert result.pull_request_id == "31"
    [receipt] = _receipts(db_session, test_user, execution)
    assert receipt.provider_review_id == "31"
    assert receipt.review_action == "comment"


@pytest.mark.asyncio
async def test_gitlab_notice_failure_after_approval(
    db_session: Session, test_user: User
) -> None:
    """A lost note response must not replay the vote or publish a receipt."""
    from preloop.sync.trackers.gitlab import GitLabTracker

    _project(db_session, test_user, tracker_type="gitlab")
    execution = _execution(db_session, test_user)
    tracker = GitLabTracker("t", "k", {"project_id": "42"}, initialize_client=False)
    tracker.gl = MagicMock()
    tracker.approve_merge_request = AsyncMock(return_value={"id": 9})
    mr = tracker.gl.projects.get.return_value.mergerequests.get.return_value
    mr.notes.create.side_effect = TimeoutError("response lost")
    with pytest.raises(HTTPException) as error:
        await _call(
            db_session,
            test_user,
            tracker,
            execution,
            review_action="approve",
            review_body="Looks good.",
        )
    assert error.value.status_code == 502
    assert "Do not replay" in error.value.detail
    assert "response lost" not in error.value.detail
    tracker.approve_merge_request.assert_awaited_once_with("7")
    mr.notes.create.assert_called_once_with({"body": "Looks good."})
    mr.discussions.create.assert_not_called()
    assert not _receipts(db_session, test_user, execution)


@pytest.mark.asyncio
async def test_real_github_tracker_shape_binds_the_head(db_session, test_user):
    """The tracker's own return value, not a mock dict, carries commit_id."""
    from preloop.sync.trackers.github import GitHubTracker

    _project(db_session, test_user)
    execution_id = _execution(db_session, test_user)
    tracker = GitHubTracker(
        str(uuid4()), "k", {"owner": "example-org", "repo": "example-repo"}
    )
    tracker._request = AsyncMock(
        return_value={
            "id": 77,
            "head": {"sha": HEAD},
            "state": "APPROVED",
            "user": {"login": "bot"},
            "commit_id": HEAD,
        }
    )
    await _call(
        db_session,
        test_user,
        tracker,
        execution_id,
        review_action="approve",
        review_body="LGTM",
    )
    [receipt] = _receipts(db_session, test_user, execution_id)
    assert receipt.head_sha == HEAD
    assert receipt.provider_review_id == "77"


@pytest.mark.asyncio
async def test_downgraded_github_verdict_is_reported_and_recorded_as_comment(
    db_session, test_user
):
    """A verdict GitHub refused must not be claimed or receipted."""
    _project(db_session, test_user)
    execution_id = _execution(db_session, test_user)

    response = await _call(
        db_session,
        test_user,
        _github_tracker(
            downgraded_from="REQUEST_CHANGES",
            warning="The review was submitted as a comment",
        ),
        execution_id,
        review_action="request_changes",
        review_body="Findings",
    )

    assert "review (comment)" in response.message
    assert "submitted as a comment" in response.message
    (receipt,) = _receipts(db_session, test_user, execution_id)
    assert receipt.review_action == "comment"


def test_prior_receipt_lookup_needs_the_same_head(db_session, test_user):
    """A headless receipt cannot prove this head was already reviewed."""
    first = _execution(db_session, test_user)
    second = _execution(db_session, test_user)
    common = dict(
        account_id=test_user.account_id,
        provider="gitlab",
        repository="example-org/example-repo",
        pull_request="7",
        review_action="approve",
    )
    crud_review_publication_receipt.record(
        db_session, execution_id=first, head_sha=None, **common
    )
    lookup = dict(
        account_id=test_user.account_id,
        repository="example-org/example-repo",
        pull_request="7",
        head_sha=HEAD,
    )
    assert crud_review_publication_receipt.find_for_target(db_session, **lookup) is None
    crud_review_publication_receipt.record(
        db_session, execution_id=second, head_sha=HEAD.upper(), **common
    )
    found = crud_review_publication_receipt.find_for_target(db_session, **lookup)
    assert found is not None and str(found.execution_id) == second


@pytest.mark.asyncio
@pytest.mark.parametrize(("posted", "expected"), [("c-42", "c-42"), ("7", None)])
async def test_bitbucket_receipt_records_the_summary_comment_id(
    db_session, test_user, posted, expected
):
    from preloop.schemas.mcp import UpdatePullRequestResponse

    _project(db_session, test_user, tracker_type="bitbucket")
    execution_id = _execution(db_session, test_user)
    tracker = MagicMock()
    tracker.tracker_type = "bitbucket"
    with patch(
        "preloop.api.endpoints.mcp.mcp_bitbucket.update_pull_request",
        new_callable=AsyncMock,
        return_value=UpdatePullRequestResponse(
            pull_request_id=posted, status="updated", message="ok", url="https://x"
        ),
    ):
        await _call(
            db_session,
            test_user,
            tracker,
            execution_id,
            review_action="approve",
            review_body="LGTM",
        )
    [receipt] = _receipts(db_session, test_user, execution_id)
    assert receipt.provider == "bitbucket"
    assert receipt.provider_review_id == expected


def _gitlab_project() -> SimpleNamespace:
    # GitLab projects store the numeric id as ``identifier`` and the
    # ``path_with_namespace`` as ``slug``.
    return SimpleNamespace(identifier="4242", slug="example-group/example-project")


@pytest.mark.parametrize(
    ("project_path", "owner", "repo", "expected"),
    [
        # A numeric GitLab project id resolves to the project's path.
        ("4242", None, None, "example-group/example-project"),
        (" 4242 ", None, None, "example-group/example-project"),
        # A path the agent passed is kept as given.
        (
            "example-group/example-project",
            "example-group",
            "example-project",
            "example-group/example-project",
        ),
        (
            "example-group/sub/project",
            "example-group/sub",
            "project",
            "example-group/sub/project",
        ),
        # Nothing parsed: the resolved project's path.
        (None, None, None, "example-group/example-project"),
    ],
)
def test_receipt_repository_resolves_numeric_gitlab_ids(
    project_path, owner, repo, expected
):
    assert (
        mcp._review_receipt_repository(project_path, owner, repo, _gitlab_project())
        == expected
    )


def test_receipt_repository_keeps_numeric_id_without_resolved_path():
    # No path to resolve to: record what was given, so the gate fails closed
    # rather than inventing a target.
    project = SimpleNamespace(identifier="4242", slug=None)
    assert mcp._review_receipt_repository("4242", None, None, project) == "4242"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        "Preliminary review placeholder — full review follows.",
        "Review in progress — detailed summary follows.",
        "Starting review",
        "Review in progress…",
        "Review started.",
        "👀 Preloop review started.",
        "👀",
        "👀️",
    ],
)
async def test_progress_review_cannot_publish_or_edit_pr(body: str) -> None:
    tracker = _github_tracker()
    target = {
        "pr_number": "7",
        "owner": "example-org",
        "repo": "example-repo",
        "project_path": "example-org/example-repo",
        "platform": "github",
    }
    with (
        patch.object(mcp, "_flow_run_trigger_project_id", return_value=None),
        patch.object(
            mcp, "_resolve_pull_request_target", return_value=(MagicMock(), target)
        ),
        patch.object(mcp, "_pull_request_client", return_value=tracker),
        patch.object(mcp, "_review_receipt_execution_id", return_value="run"),
        patch.object(mcp, "_record_review_receipt") as record,
        pytest.raises(HTTPException) as error,
    ):
        await _call(
            MagicMock(),
            MagicMock(),
            tracker,
            "run",
            review_action="comment",
            review_body=body,
            review_comments=[],
            title="Existing",
            state="open",
        )
    assert error.value.status_code == 400
    assert "get_pull_request" in error.value.detail
    tracker.submit_pull_request_review.assert_not_called()
    tracker.update_pull_request.assert_not_called()
    record.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("title", [None, "null", " NULL ", "Existing"])
async def test_reviewer_title_noop_is_not_a_published_review(title: str | None) -> None:
    tracker = _github_tracker()
    tracker.update_pull_request = AsyncMock(
        return_value={"id": 7, "metadata_unchanged": True}
    )
    target = {
        "pr_number": "7",
        "owner": "example-org",
        "repo": "example-repo",
        "project_path": "example-org/example-repo",
        "platform": "github",
    }
    with (
        patch.object(mcp, "_flow_run_trigger_project_id", return_value=None),
        patch.object(
            mcp, "_resolve_pull_request_target", return_value=(MagicMock(), target)
        ),
        patch.object(mcp, "_pull_request_client", return_value=tracker),
        patch.object(mcp, "_review_receipt_execution_id", return_value="run"),
        patch.object(mcp, "_record_review_receipt") as record,
    ):
        result = await _call(MagicMock(), MagicMock(), tracker, "run", title=title)
    if title != "Existing":
        tracker.update_pull_request.assert_not_awaited()
    assert result.status == "unchanged"
    assert "Do not repeat" in result.message and "review_action" in result.message
    record.assert_not_called()


@pytest.mark.asyncio
async def test_reviewer_title_placeholder_preserves_real_review(
    db_session: Session, test_user: object
) -> None:
    _project(db_session, test_user)
    execution_id = _execution(db_session, test_user)
    tracker = _github_tracker()
    result = await _call(
        db_session,
        test_user,
        tracker,
        execution_id,
        title="null",
        review_action="comment",
        review_body="Review started. Found a missing bounds check.",
    )
    assert result.status == "updated"
    tracker.update_pull_request.assert_not_called()
    tracker.submit_pull_request_review.assert_awaited_once()
    assert len(_receipts(db_session, test_user, execution_id)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["bitbucket", "azure_devops", "gitlab", "github"])
async def test_flow_echo_or_body_without_action_is_unchanged(provider: str) -> None:
    tracker = MagicMock(tracker_type=provider)
    tracker.pull_request_url.return_value = "https://example.com/pr/7"
    tracker.get_pull_request = AsyncMock(
        return_value={
            "title": "Current",
            "description": "Same",
            "state": "OPEN",
            "status": "active",
        }
    )
    tracker.update_merge_request = AsyncMock(return_value={"metadata_unchanged": True})
    tracker.update_pull_request = AsyncMock(return_value={"metadata_unchanged": True})
    target = {
        "pr_number": "7",
        "owner": "example-org",
        "repo": "example-repo",
        "project_path": "example-org/example-repo",
        "platform": provider,
    }
    with (
        patch.object(mcp, "_flow_run_trigger_project_id", return_value=None),
        patch.object(
            mcp, "_resolve_pull_request_target", return_value=(MagicMock(), target)
        ),
        patch.object(mcp, "_pull_request_client", return_value=tracker),
        patch.object(mcp, "_review_receipt_execution_id", return_value="run"),
        patch.object(mcp, "_record_review_receipt") as record,
    ):
        for fields in (
            {"title": "Current", "description": "Same", "state": "open"},
            {"review_body": "Findings"},
        ):
            result = await _call(MagicMock(), MagicMock(), tracker, "run", **fields)
            assert result.status == "unchanged" and "review_action" in result.message
        if provider in ("bitbucket", "azure_devops"):
            tracker.update_pull_request.assert_not_awaited()
            result = await _call(
                MagicMock(),
                MagicMock(),
                tracker,
                "run",
                title="Changed",
                description="Same",
            )
            assert result.status == "updated"
            tracker.update_pull_request.assert_awaited_once_with(
                7, repo_full_name=None, title="Changed", description=None
            )
            with pytest.raises(HTTPException) as error:
                await _call(MagicMock(), MagicMock(), tracker, "run", state="closed")
            assert error.value.status_code == 400
        record.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["approve", "request_changes"])
async def test_gitlab_approval_rejection_has_no_receipt(
    db_session: Session, test_user: object, action: str
) -> None:
    """A refused approval must stop the rest of the review and keep details private."""
    from preloop.sync.exceptions import TrackerAuthenticationError

    _project(db_session, test_user, tracker_type="gitlab")
    execution_id = _execution(db_session, test_user)
    tracker = MagicMock(tracker_type="gitlab")
    denied = AsyncMock(
        side_effect=TrackerAuthenticationError("private-provider-detail")
    )
    tracker.approve_merge_request = tracker.unapprove_merge_request = denied
    tracker.create_mr_discussion = AsyncMock()
    tracker.create_mr_note = AsyncMock()
    with pytest.raises(HTTPException) as caught:
        await _call(
            db_session,
            test_user,
            tracker,
            execution_id,
            review_action=action,
            review_body="Review",
        )
    assert caught.value.status_code == 403
    assert "GitLab" in caught.value.detail
    assert "private-provider-detail" not in caught.value.detail
    denied.assert_awaited_once()
    tracker.create_mr_note.assert_not_awaited()
    tracker.create_mr_discussion.assert_not_awaited()
    assert _receipts(db_session, test_user, execution_id) == []


def test_prior_approval_ignores_newer_reviews_from_other_flows(
    db_session: Session, test_user: SimpleNamespace
) -> None:
    first = _execution(db_session, test_user)
    other = _execution(db_session, test_user, "Other reviewer")
    flow_id = crud_flow_execution.get_without_workspace(
        db_session, id=first, account_id=test_user.account_id
    ).flow_id
    target = dict(
        account_id=test_user.account_id,
        repository="org/repo",
        pull_request="7",
        head_sha=HEAD,
    )
    for execution_id, action, review_id in (
        (first, "approve", "77"),
        (other, "approve", "78"),
        (first, "comment", "79"),
    ):
        crud_review_publication_receipt.record(
            db_session,
            **target,
            execution_id=execution_id,
            provider="github",
            review_action=action,
            provider_review_id=review_id,
        )
    prior = crud_review_publication_receipt.find_for_target(
        db_session, **target, github_approval_flow_id=flow_id
    )
    assert prior is not None and prior.provider_review_id == "77"
    assert (
        crud_review_publication_receipt.find_for_target(
            db_session, **target, github_approval_flow_id=uuid4()
        )
        is None
    )


@pytest.mark.asyncio
async def test_bitbucket_retry_after_denied_approval(
    db_session: Session, test_user: User
) -> None:
    """Retry only the denied verdict and record only the successful approval."""
    import json

    import httpx

    from tests.endpoints.test_mcp_bitbucket import FakeBitbucket, client_for

    _project(db_session, test_user, tracker_type="bitbucket")
    execution_id = _execution(db_session, test_user)
    approve = ("POST", "/approve")
    fake = FakeBitbucket({approve: httpx.Response(403, json={"error": {}})})
    original = {"review_action": "approve", "review_body": "Looks good."}
    with pytest.raises(HTTPException) as denied:
        await _call(db_session, test_user, client_for(fake), execution_id, **original)
    assert denied.value.status_code == 502
    assert "403" in denied.value.detail
    assert not _receipts(db_session, test_user, execution_id)

    # Without recovery instructions a caller would repeat the full request.
    detail, _, retry = denied.value.detail.partition("Retry fields: ")
    fake.overrides.clear()
    result = await _call(
        db_session,
        test_user,
        client_for(fake),
        execution_id,
        **(json.loads(retry) if retry else original),
    )
    assert fake.calls() == [("POST", "/comments"), approve, approve]
    assert "summary comment 101" in detail
    assert "approve was not confirmed" in detail
    assert result.status == "updated"
    [receipt] = _receipts(db_session, test_user, execution_id)
    assert receipt.review_action == "approve"
    assert receipt.provider_review_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("actor", "author"),
    [(11, 11), (11, "11"), (None, 12), (11, None), (True, 12), (11, 0), (11, "bad")],
)
async def test_gitlab_requires_independent_actor_before_any_write(
    db_session: Session, test_user: object, actor: object, author: object
) -> None:
    """A denied approval leaves findings for a separately authorized comment."""
    from preloop.sync.trackers.gitlab import GitLabTracker

    _project(db_session, test_user, tracker_type="gitlab")
    execution = _execution(db_session, test_user)
    with patch("preloop.sync.trackers.gitlab.gitlab.Gitlab") as constructor:
        tracker = GitLabTracker("tracker", "test", {"project_id": "project"})
    client = constructor.return_value
    client.user = SimpleNamespace(id=actor, username="reviewer")
    mr = client.projects.get.return_value.mergerequests.get.return_value
    mr.author = {"id": author, "username": "different"}
    mr.web_url = "https://gitlab.example.com/example/repo/-/merge_requests/7"
    mr.discussions.create.return_value = SimpleNamespace(id="d1", notes=[])
    finding = {"path": "example.py", "line": 7, "body": "Check empty inputs."}
    with pytest.raises(mcp.GitLabApprovalDenied) as refusal:
        await _call(
            db_session,
            test_user,
            tracker,
            execution,
            review_action="approve",
            review_body="Approved. Ready to merge.",
            review_comments=[finding],
            labels=["reviewed"],
            add_reaction="eyes",
        )
    assert "review_action='comment'" in refusal.value.detail
    mr.approve.assert_not_called()
    mr.notes.create.assert_not_called()
    mr.discussions.create.assert_not_called()
    mr.save.assert_not_called()
    mr.awardemojis.create.assert_not_called()
    assert not _receipts(db_session, test_user, execution)

    result = await _call(
        db_session,
        test_user,
        tracker,
        execution,
        review_action="comment",
        review_comments=[finding],
    )
    assert "review (comment)" in result.message
    mr.discussions.create.assert_called_once_with(
        {"body": "**example.py:7**\n\nCheck empty inputs."}
    )
    [receipt] = _receipts(db_session, test_user, execution)
    assert receipt.review_action == "comment"
    mr.approve.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["invalid", "vote", "discussion"])
async def test_gitlab_no_replay_after_review_failure(
    db_session: Session, test_user: object, failure: str
) -> None:
    """Reject malformed findings up front and never replay uncertain writes."""
    from preloop.sync.exceptions import TrackerResponseError

    _project(db_session, test_user, tracker_type="gitlab")
    execution = _execution(db_session, test_user)
    tracker = MagicMock(tracker_type="gitlab")
    tracker.approve_merge_request = AsyncMock(return_value={"id": 9})
    tracker.create_mr_discussion = AsyncMock()
    if failure == "vote":
        tracker.approve_merge_request.side_effect = TrackerResponseError("private")
    if failure == "discussion":
        tracker.create_mr_discussion.side_effect = TrackerResponseError("private")
    with pytest.raises(HTTPException) as error:
        await _call(
            db_session,
            test_user,
            tracker,
            execution,
            review_action="approve",
            review_comments=[{}]
            if failure == "invalid"
            else [{"path": "example.py", "line": 7, "body": "Check empty inputs."}],
        )
    if failure == "invalid":
        assert error.value.status_code == 400
        tracker.approve_merge_request.assert_not_awaited()
    else:
        assert error.value.status_code == 502
        assert "Do not replay" in error.value.detail
        assert "private" not in error.value.detail
        tracker.approve_merge_request.assert_awaited_once()
    assert tracker.create_mr_discussion.await_count == int(failure == "discussion")
    assert not _receipts(db_session, test_user, execution)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("discussion", [True, False])
async def test_gitlab_publication_denied_after_vote(
    db_session: Session, test_user: object, status: int, discussion: bool
) -> None:
    """Distinguish a rejected discussion from an uncertain write after a vote."""
    import gitlab

    from preloop.sync.trackers.gitlab import GitLabTracker

    _project(db_session, test_user, tracker_type="gitlab")
    execution = _execution(db_session, test_user)
    with patch("preloop.sync.trackers.gitlab.gitlab.Gitlab") as constructor:
        tracker = GitLabTracker("tracker", "test", {"project_id": "project"})
    client = constructor.return_value
    client.user.id = 11
    mr = client.projects.get.return_value.mergerequests.get.return_value
    mr.author = {"id": 12}
    post = mr.discussions.create if discussion else mr.notes.create
    post.side_effect = gitlab.exceptions.GitlabHttpError(
        "private", response_code=status
    )
    with pytest.raises(mcp.GitLabApprovalDenied) as error:
        await _call(
            db_session,
            test_user,
            tracker,
            execution,
            review_action="approve",
            review_body=None if discussion else "Review",
            review_comments=[{"path": "example.py", "line": 7, "body": "Check inputs."}]
            if discussion
            else None,
        )
    assert error.value.status_code == 403
    assert "denied" in error.value.detail
    assert "not confirmed" not in error.value.detail
    assert "private" not in error.value.detail
    mr.approve.assert_called_once()
    post.assert_called_once()
    assert not _receipts(db_session, test_user, execution)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "notice"),
    [
        ("comment", "**Preloop code review complete.** See the summary comment below."),
        ("approve", "**Preloop review complete.** All issues have been addressed."),
        (
            "comment",
            "**💬 Preloop has suggestions for this PR.** See the summary comment.",
        ),
        (
            "request_changes",
            "**Preloop has reviewed this PR.** See the pinned summary comment below.",
        ),
        ("comment", "Review in progress…"),
        ("comment", "Review complete."),
        ("comment", f"<!-- preloop-review:reviewed-sha:{HEAD} -->\nReview complete."),
    ],
)
async def test_gitlab_premature_notice_cannot_publish(
    db_session: Session, test_user: User, action: str, notice: str
) -> None:
    """An old preset must not announce an undelivered summary or cast a vote."""
    _project(db_session, test_user, tracker_type="gitlab")
    execution = _execution(db_session, test_user)
    tracker = AsyncMock(tracker_type="gitlab")
    tracker.approve_merge_request.return_value = {"id": 7}
    tracker.create_mr_note.return_value = {"id": 11}
    with pytest.raises(HTTPException) as error:
        await _call(
            db_session,
            test_user,
            tracker,
            execution,
            review_action=action,
            review_body=notice,
        )
    assert error.value.status_code == 400
    tracker.approve_merge_request.assert_not_awaited()
    tracker.unapprove_merge_request.assert_not_awaited()
    tracker.create_mr_note.assert_not_awaited()
    tracker.create_mr_discussion.assert_not_awaited()
    assert not _receipts(db_session, test_user, execution)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["comment", "request_changes"])
async def test_gitlab_findings_only_receipt(
    db_session: Session, test_user: User, action: str
) -> None:
    """Keep the first discussion ID for review setup and cost attribution."""
    _project(db_session, test_user, tracker_type="gitlab")
    execution = _execution(db_session, test_user)
    tracker = AsyncMock(tracker_type="gitlab")
    tracker.unapprove_merge_request.return_value = {"id": 7}
    tracker.create_mr_discussion.side_effect = [{"id": "d1"}, {"id": "d2"}]
    await _call(
        db_session,
        test_user,
        tracker,
        execution,
        review_action=action,
        review_comments=[
            {"path": "example.py", "line": line, "body": "Check empty inputs."}
            for line in (7, 12)
        ],
    )
    assert tracker.create_mr_discussion.await_count == 2
    tracker.create_mr_note.assert_not_awaited()
    tracker.approve_merge_request.assert_not_awaited()
    [receipt] = _receipts(db_session, test_user, execution)
    assert receipt.provider_review_id == "d1"
    assert receipt.review_action == action


def _started_by(db_session: Session, execution_id: str, number: int, sha: str) -> None:
    """Give the run a GitHub pull request trigger."""
    execution = crud_flow_execution.get(db_session, id=execution_id)
    execution.trigger_event_details = {
        "source": "github",
        "payload": {
            "pull_request": {
                "html_url": f"https://github.com/Example-Org/example-repo/pull/{number}",
                "head": {"sha": sha},
            }
        },
    }
    db_session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("number", "given", "sent"),
    [
        (7, None, "a" * 40),
        (7, "null", "a" * 40),
        (7, HEAD, HEAD),
        (8, None, None),
    ],
)
async def test_a_run_approves_the_commit_it_was_started_for(
    db_session: Session,
    test_user: User,
    number: int,
    given: str | None,
    sent: str | None,
) -> None:
    _project(db_session, test_user)
    execution_id = _execution(db_session, test_user)
    _started_by(db_session, execution_id, number, "a" * 40)
    tracker = _github_tracker()
    result = await _call(
        db_session,
        test_user,
        tracker,
        execution_id,
        review_action="approve",
        review_body="LGTM",
        reviewed_commit=given,
    )
    sent_kwargs = tracker.submit_pull_request_review.await_args.kwargs
    assert sent_kwargs.get("reviewed_commit") == sent
    assert f"covers commit {HEAD}" in result.message
    assert ("Pass reviewed_commit" in result.message) is (sent is None)


@pytest.mark.asyncio
async def test_a_moved_head_is_explained(db_session: Session, test_user: User) -> None:
    _project(db_session, test_user)
    execution_id = _execution(db_session, test_user)
    tracker = _github_tracker()
    tracker.submit_pull_request_review.side_effect = ReviewedCommitMovedError(
        "a" * 40, HEAD
    )
    with pytest.raises(HTTPException) as caught:
        await _call(
            db_session,
            test_user,
            tracker,
            execution_id,
            review_action="approve",
            reviewed_commit="a" * 40,
        )
    assert caught.value.status_code == 409
    assert HEAD in caught.value.detail
    assert "Nothing was approved or posted" in caught.value.detail
    assert _receipts(db_session, test_user, execution_id) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "commit"), [("github", "main"), ("bitbucket", HEAD)]
)
async def test_an_unusable_commit_is_refused(
    db_session: Session, test_user: User, provider: str, commit: str
) -> None:
    _project(db_session, test_user, provider)
    tracker = _github_tracker()
    tracker.tracker_type = provider
    with pytest.raises(HTTPException) as caught:
        await _call(
            db_session,
            test_user,
            tracker,
            None,
            review_action="approve",
            reviewed_commit=commit,
        )
    assert caught.value.status_code == 400
    tracker.submit_pull_request_review.assert_not_awaited()
