"""add_comment resolves GitLab issue URLs in either form to the exact issue."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.api.endpoints import mcp
from preloop.models import models
from preloop.sync.trackers.gitlab import GitLabTracker

HOST = "https://gitlab.example.com"


def _issue(db: Session, user: models.User, key: str) -> models.Issue:
    """Persist a GitLab issue with its tracker, organization and project."""
    tracker = models.Tracker(
        name=f"gitlab-{key}",
        account_id=user.account_id,
        tracker_type="gitlab",
        api_key="test_key",
        url=HOST,
    )
    db.add(tracker)
    db.commit()
    org = models.Organization(name=key, identifier=key, tracker_id=tracker.id)
    db.add(org)
    db.add(
        models.TrackerScopeRule(
            tracker_id=tracker.id,
            scope_type="ORGANIZATION",
            rule_type="INCLUDE",
            identifier=org.identifier,
        )
    )
    db.commit()
    project_path = key.split("#")[0]
    project = models.Project(
        name=project_path,
        identifier=project_path,
        slug=project_path,
        organization_id=org.id,
    )
    db.add(project)
    db.commit()
    issue = models.Issue(
        title="Login fails",
        description="Steps",
        project_id=project.id,
        tracker_id=tracker.id,
        external_id=f"ext-{key}",
        key=key,
    )
    db.add(issue)
    db.commit()
    return issue


def _client() -> GitLabTracker:
    """Give each resource its own notes endpoint for the same IID."""
    client = GitLabTracker(
        "test", "test", {"project_id": "42"}, initialize_client=False
    )
    client.gl = MagicMock()
    project = client.gl.projects.get.return_value
    project.web_url = f"{HOST}/acme/team/api"
    for manager in (project.issues, project.mergerequests):
        note = manager.get.return_value.notes.create.return_value
        note.id = 1
        note.body = "Looks good"
        note.created_at = note.updated_at = "2026-01-01T00:00:00Z"
        note.author = {"id": 1, "name": "Jane Doe"}
    return client


async def _comment(
    db: Session, user: models.User, target: str, tracker: GitLabTracker, **kwargs: Any
) -> Any:
    """Run the endpoint with a project-scoped GitLab client."""
    with (
        patch("preloop.api.endpoints.mcp.get_http_request") as request,
        patch(
            "preloop.api.endpoints.mcp.get_user_from_token_if_valid",
            new_callable=AsyncMock,
            return_value=user,
        ),
        patch("preloop.api.endpoints.mcp.get_db", return_value=iter([db])),
        patch(
            "preloop.api.endpoints.mcp.get_tracker_client",
            new_callable=AsyncMock,
            return_value=tracker,
        ),
    ):
        request.return_value.headers = {"authorization": "Bearer testtoken"}
        return await mcp.add_comment(target=target, comment="Looks good", **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "mr"),
    [
        (f"{HOST}/acme/team/api/-/issues/12", False),
        (f"{HOST}/acme/team/api/-/issues/12?next=/merge_requests/12", False),
        (f"{HOST}/acme/team/api/-/work_items/12?view=1#note_3", False),
        ("acme/team/api#12", False),
        ("#12", False),
        ("acme/team/api!12", True),
        ("!12", True),
        (f"{HOST}/acme/team/api/-/merge_requests/12/diffs#note_2", True),
    ],
)
@pytest.mark.parametrize("missing", [False, True])
async def test_gitlab_comment_isolation(
    db_session: Session, test_user: models.User, target: str, mr: bool, missing: bool
) -> None:
    """Only the named resource may be read or written, even on failure."""
    _issue(db_session, test_user, "acme/team/api#12")
    client = _client()
    project = client.gl.projects.get.return_value
    selected = project.mergerequests if mr else project.issues
    other = project.issues if mr else project.mergerequests
    if missing:
        selected.get.side_effect = LookupError("unavailable")
        with pytest.raises(HTTPException):
            await _comment(db_session, test_user, target, client)
        selected.get.return_value.notes.create.assert_not_called()
    else:
        response = await _comment(db_session, test_user, target, client)
        assert response.status == "created"
        selected.get.return_value.notes.create.assert_called_once_with(
            {"body": "Looks good"}
        )
    selected.get.assert_called_once_with("12")
    other.get.assert_not_called()


@pytest.mark.asyncio
async def test_missing_gitlab_hash_never_falls_through(
    db_session: Session, test_user: models.User
) -> None:
    """A missing issue cannot authorize an MR write."""
    _issue(db_session, test_user, "acme/team/api#12")
    client = _client()
    with patch.object(
        mcp,
        "_find_or_sync_issue",
        side_effect=mcp.IssueMissingOnTrackerError("missing"),
    ):
        with pytest.raises(HTTPException) as exc:
            await _comment(db_session, test_user, "acme/team/api#13", client)
    assert exc.value.status_code == 404
    client.gl.projects.get.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("word", ["issues", "work_items"])
async def test_url_for_unsynced_project_never_reaches_a_suffix_match(
    db_session: Session, test_user: models.User, word: str
) -> None:
    _issue(db_session, test_user, "acme/team/api#12")
    with pytest.raises(HTTPException) as err:
        await _comment(db_session, test_user, f"{HOST}/team/api/-/{word}/12", _client())
    assert err.value.status_code == 404
    assert "project is not synced in this account" in err.value.detail


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "kwargs"),
    [
        ("acme/team/api#12", {"in_reply_to": "discussion"}),
        ("acme/team/api#12", {"path": "example.py", "line": 1}),
        (f"{HOST}/acme/team/api/-/issues/12", {"in_reply_to": "discussion"}),
        ("https://other.example.com/acme/team/api/-/issues/12", {}),
        ("https://other.example.com/acme/team/api/-/merge_requests/12", {}),
    ],
)
async def test_invalid_gitlab_comment_context(
    db_session: Session, test_user: models.User, target: str, kwargs: dict[str, Any]
) -> None:
    """Reject conflicting review arguments and mismatched hosts before I/O."""
    _issue(db_session, test_user, "acme/team/api#12")
    client = _client()
    with pytest.raises(HTTPException) as exc:
        await _comment(db_session, test_user, target, client, **kwargs)
    assert exc.value.status_code in {400, 404}
    client.gl.projects.get.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("mr", [True, False])
async def test_uncertain_note_creation_never_retries(
    db_session: Session, test_user: models.User, mr: bool
) -> None:
    """A lost response might follow a successful write."""
    _issue(db_session, test_user, "acme/team/api#12")
    client = _client()
    project = client.gl.projects.get.return_value
    selected = project.mergerequests if mr else project.issues
    other = project.issues if mr else project.mergerequests
    create = selected.get.return_value.notes.create
    create.side_effect = TimeoutError("response lost")
    target = "acme/team/api!12" if mr else "acme/team/api#12"
    with pytest.raises(HTTPException) as exc:
        await _comment(db_session, test_user, target, client)
    assert exc.value.status_code == 502
    create.assert_called_once()
    other.get.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["issues", "%2D/issues", "%2D/work_items"])
@pytest.mark.parametrize("same_host", [True, False])
async def test_gitlab_issue_url_host_after_parsing(
    db_session: Session, test_user: models.User, route: str, same_host: bool
) -> None:
    """Legacy and encoded URL forms must match the configured GitLab host."""
    _issue(db_session, test_user, "group/project#12")
    client = _client()
    host = HOST if same_host else "https://other.example.com"
    target = f"{host}/group/project/{route}/12"
    if same_host:
        await _comment(db_session, test_user, target, client)
        project = client.gl.projects.get.return_value
        project.issues.get.assert_called_once_with("12")
        project.mergerequests.get.assert_not_called()
    else:
        with pytest.raises(HTTPException) as exc:
            await _comment(db_session, test_user, target, client)
        assert exc.value.status_code == 404
        client.gl.projects.get.assert_not_called()
